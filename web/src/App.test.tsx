import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "./App";

const tenantA = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const tenantB = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const fakeToken = "test-only-token";
const siteA = {
  id: "11111111-1111-4111-8111-111111111111",
  name: "North Depot",
  power_limit_w: 60_000,
  maintenance_start: "02:00:00",
  maintenance_end: "03:00:00",
  offline_alert_after_s: 45,
};
const siteB = {
  id: "22222222-2222-4222-8222-222222222222",
  name: "Canal Yard",
  power_limit_w: 40_000,
  maintenance_start: null,
  maintenance_end: null,
  offline_alert_after_s: null,
};
const chargerA = {
  id: "33333333-3333-4333-8333-333333333333", site_id: siteA.id, name: "Charger One", power_limit_w: 40_000,
  connectors: [{ id: 1, power_limit_w: 20_000 }, { id: 2, power_limit_w: 20_000 }],
};
const chargerB = {
  id: "44444444-4444-4444-8444-444444444444", site_id: siteB.id, name: "Charger Two", power_limit_w: 30_000,
  connectors: [{ id: 1, power_limit_w: 30_000 }],
};
const tariff = {
  id: "55555555-5555-4555-8555-555555555555", name: "Standard tariff", currency: "USD",
  energy_minor_per_kwh: 32, session_fee_minor: 75, version: 2,
};
const activeSession = {
  id: "77777777-7777-4777-8777-777777777777", site_id: siteA.id, charger_id: chargerA.id, connector_id: 1,
  state: "active", weight: 1, started_at: "2026-04-20T10:00:00Z", stopped_at: null,
  tariff_id: tariff.id, tariff_version: tariff.version, currency: tariff.currency,
  energy_minor_per_kwh: tariff.energy_minor_per_kwh, session_fee_minor: tariff.session_fee_minor,
};
const emptyUsage = { period_start: null, period_end: null, starts: 0, completed_sessions: 0 };

function page(items: unknown[], next_cursor: string | null = null) {
  return Response.json({ items, next_cursor });
}

function emptyRead({ path }: { path: string }) {
  return path === "billing/usage" ? Response.json(emptyUsage) : page([]);
}

function mockApi(answer: (request: { tenantId: string; path: string; cursor: string | null }) => Response | Promise<Response>) {
  const fetchMock = vi.fn<typeof fetch>((input) => {
    if (typeof input !== "string" || !input.startsWith("/api/v1/")) throw new Error("Expected a same-origin API path.");
    const url = new URL(input, "http://localhost");
    const match = /^\/api\/v1\/tenants\/([^/]+)\/(.+)$/.exec(url.pathname);
    if (!match) throw new Error("Expected a tenant-scoped API path.");
    const [, tenantId, path] = match;
    return Promise.resolve(answer({ tenantId, path, cursor: url.searchParams.get("cursor") }));
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function submit(tenantId: string, token = fakeToken) {
  fireEvent.change(screen.getByLabelText("Tenant UUID"), { target: { value: tenantId } });
  fireEvent.change(screen.getByLabelText("Bearer token"), { target: { value: token } });
  fireEvent.click(screen.getByRole("button", { name: "Load snapshot" }));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("tenant operator console", () => {
  it("does not request data before submission and disables unavailable navigation", () => {
    const fetchMock = mockApi(emptyRead);
    render(<App />);

    expect(screen.getByRole("heading", { name: "Charging operations" })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("No snapshot loaded.");
    expect(screen.queryByRole("img", { name: "Latest reported power by site" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Bearer token")).toHaveAttribute("type", "password");

    const nav = within(screen.getByRole("navigation", { name: "Primary navigation" }));
    expect(nav.getByRole("button", { name: "Overview" })).toHaveAttribute("aria-current", "page");
    for (const name of ["Sites", "Chargers", "Sessions", "Billing"]) {
      expect(nav.getByRole("button", { name })).toBeDisabled();
    }
    expect(screen.getByRole("button", { name: "Open all sites" })).toBeDisabled();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("shows paginated inventory and workflows with only scoped readings for registered connectors", async () => {
    const cursor = "opaque+/=&cursor";
    const firstReading = {
      tenant_id: tenantA,
      charger_id: chargerA.id,
      connector_id: 1,
      occurred_at: "2026-04-20T10:00:00Z",
      payload: { status: "charging", power_w: 12_000, cumulative_energy_wh: 300 },
    };
    const newer = "2026-04-20T11:00:00Z";
    const foreignPayload = { status: "other-tenant-status", power_w: 999_000, cumulative_energy_wh: 1234 };
    const stoppedSession = {
      ...activeSession, id: "88888888-8888-4888-8888-888888888888", state: "stopped",
      started_at: "2026-04-19T10:00:00Z", stopped_at: "2026-04-19T11:00:00Z",
    };
    const earlierSession = {
      ...stoppedSession, id: "99999999-9999-4999-8999-999999999999", site_id: siteB.id, charger_id: chargerB.id,
      started_at: "2026-03-19T10:00:00Z", stopped_at: "2026-03-19T11:00:00Z",
    };
    const target = {
      site_id: siteA.id, charger_id: chargerA.id, connector_id: 1,
      target_w: 13_500, applied_w: 11_000, version: 4, applied_version: 3,
    };
    const charge = {
      session_id: stoppedSession.id, tariff_id: tariff.id, tariff_version: tariff.version, currency: "USD",
      energy_wh: 1_250, energy_minor_per_kwh: 32, energy_minor: 40, session_fee_minor: 75, total_minor: 115,
      charged_at: "2026-04-19T12:00:00Z",
    };
    const invoice = {
      id: "bbbb1111-bbbb-4111-8111-bbbb1111bbbb",
      period_start: "2026-03-01T00:00:00Z", period_end: "2026-05-01T00:00:00Z", starts: 3, completed_sessions: 2,
      currency: "USD", rate_minor_per_completed_session: 5, total_minor: 10, created_at: "2026-05-02T00:00:00Z",
    };
    const pages: Record<string, [unknown[], unknown[]]> = {
      sites: [[siteA], [siteB]],
      chargers: [[chargerA], [chargerB]],
      tariffs: [[tariff], [{ ...tariff, id: "66666666-6666-4666-8666-666666666666", name: "Night tariff" }]],
      "chargers/latest": [[], [
        firstReading,
        { ...firstReading, charger_id: chargerB.id, payload: { ...firstReading.payload, power_w: 18_000 } },
        { ...firstReading, tenant_id: tenantB, occurred_at: newer, payload: foreignPayload },
        { ...firstReading, connector_id: 64, occurred_at: newer, payload: foreignPayload },
        { ...firstReading, charger_id: "unknown", occurred_at: newer, payload: foreignPayload },
        { ...firstReading, occurred_at: "2026-04-20T09:00:00Z", payload: { ...firstReading.payload, power_w: 7_000 } },
      ]],
      sessions: [[activeSession], [stoppedSession, earlierSession]],
      allocations: [[target], [
        { ...target, connector_id: 2, target_w: 0, applied_w: 0, version: 0, applied_version: 0 },
        { ...target, site_id: siteB.id, charger_id: chargerB.id, target_w: 0, applied_w: 0, version: 2, applied_version: 2 },
      ]],
      "billing/charges": [[charge], [{
        ...charge, session_id: earlierSession.id, energy_wh: 500, energy_minor: 16, total_minor: 91,
        charged_at: "2026-03-19T12:00:00Z",
      }]],
      "billing/invoices": [[{
        ...invoice, id: "aaaa1111-aaaa-4111-8111-aaaa1111aaaa", period_start: "2026-02-01T00:00:00Z",
        period_end: invoice.period_start, starts: 0, completed_sessions: 0, total_minor: 0, created_at: "2026-03-02T00:00:00Z",
      }], [invoice]],
    };
    const fetchMock = mockApi(({ tenantId, path, cursor: received }) => {
      if (tenantId === tenantA && path === "billing/usage" && received === null) {
        return Response.json({ ...emptyUsage, starts: 3, completed_sessions: 2 });
      }
      if (tenantId !== tenantA || !(path in pages) || (received !== null && received !== cursor)) {
        throw new Error("Unexpected tenant, collection, or cursor.");
      }
      return received === null ? page(pages[path][0], cursor) : page(pages[path][1]);
    });
    render(<App />);
    submit(tenantA.toUpperCase());

    const chart = await screen.findByRole("img", { name: "Latest reported power by site" });
    expect(chart).toHaveAccessibleDescription("Canal Yard: 18 kW. North Depot: 12 kW.");
    expect(screen.getByText("30 kW")).toBeInTheDocument();
    expect(screen.getByText("1 of 2 connectors with readings")).toBeInTheDocument();
    expect(screen.getByLabelText("Bearer token")).toHaveValue("");
    expect(fetchMock).toHaveBeenCalledTimes(2 * Object.keys(pages).length + 1);
    for (const [, options] of fetchMock.mock.calls) {
      expect(new Headers(options?.headers).get("Authorization")).toBe(`Bearer ${fakeToken}`);
      expect(options?.method ?? "GET").toBe("GET");
    }

    const nav = within(screen.getByRole("navigation", { name: "Primary navigation" }));
    fireEvent.click(screen.getByRole("button", { name: "Open all sites" }));
    expect(nav.getByRole("button", { name: "Sites" })).toHaveAttribute("aria-current", "page");
    expect(nav.getByRole("button", { name: "Overview" })).not.toHaveAttribute("aria-current");
    expect(screen.getByRole("heading", { name: "Sites" })).toHaveFocus();
    expect(screen.getByText("Maintenance: 02:00:00 to 03:00:00")).toBeInTheDocument();
    expect(screen.getByText("Offline alert after 45 s")).toBeInTheDocument();

    fireEvent.click(nav.getByRole("button", { name: "Chargers" }));
    expect(screen.getByText("Charger Two")).toBeInTheDocument();
    expect(screen.getByText("charging / 12 kW / 300 Wh meter reading")).toBeInTheDocument();
    expect(screen.getByText("No latest reading")).toBeInTheDocument();
    expect(screen.queryByText(/other-tenant-status/)).not.toBeInTheDocument();

    fireEvent.click(nav.getByRole("button", { name: "Sessions" }));
    expect(screen.getByRole("heading", { name: "Sessions" })).toHaveFocus();
    const active = within(screen.getByRole("region", { name: "Active sessions" }));
    expect(active.getByText(`Session ${activeSession.id}`)).toBeInTheDocument();
    expect(active.getByText("Charger One / Connector 1")).toBeInTheDocument();
    const stopped = within(screen.getByRole("region", { name: "Stopped sessions" }));
    expect(stopped.getByText(`Session ${stoppedSession.id}`)).toBeInTheDocument();
    expect(stopped.getByText(`Session ${earlierSession.id}`)).toBeInTheDocument();
    expect(stopped.getAllByText(/ UTC$/).map((time) => time.getAttribute("datetime"))).toContain(stoppedSession.stopped_at);

    const allocations = within(screen.getByRole("region", { name: "Power allocations" }));
    const integers = new Intl.NumberFormat();
    expect(allocations.getByText(`${integers.format(target.target_w)} W`)).toBeInTheDocument();
    expect(allocations.getByText(`${integers.format(target.applied_w)} W`)).toBeInTheDocument();
    expect(allocations.getByText("Pending charger ACK")).toBeInTheDocument();
    expect(allocations.getByText("No target issued")).toBeInTheDocument();
    expect(allocations.getByText("Not confirmed yet")).toBeInTheDocument();
    expect(allocations.getAllByText("0 W")).toHaveLength(2);
    expect(allocations.getByText("Confirmed by charger")).toBeInTheDocument();

    fireEvent.click(nav.getByRole("button", { name: "Billing" }));
    expect(screen.getByRole("heading", { name: "Billing" })).toHaveFocus();
    const usage = within(screen.getByRole("region", { name: "Billing" }));
    expect(usage.getByText("All recorded session events")).toBeInTheDocument();
    expect(usage.getByText("3")).toBeInTheDocument();
    expect(usage.getByText("2")).toBeInTheDocument();
    const charges = within(screen.getByRole("region", { name: "Finalized session charges" }));
    expect(charges.getByText(`${integers.format(charge.energy_wh)} Wh`)).toBeInTheDocument();
    expect(charges.getByText("$1.15")).toBeInTheDocument();
    expect(charges.getByText("$0.91")).toBeInTheDocument();
    const invoices = within(screen.getByRole("region", { name: "Platform invoices" }));
    expect(invoices.getByText(`Invoice ${invoice.id}`)).toBeInTheDocument();
    expect(invoices.getAllByText(/ UTC$/).map((time) => time.getAttribute("datetime"))).toContain(invoice.period_end);
    expect(invoices.getByText("$0.10")).toBeInTheDocument();
    expect(invoices.getByText("$0.00")).toBeInTheDocument();
    expect(screen.getByText("Night tariff")).toBeInTheDocument();
    expect(screen.getAllByText("$0.32 / kWh · $0.75 / session")).toHaveLength(2);
  });

  it("ignores an older tenant's session page that arrives after the new tenant has loaded", async () => {
    const newSession = {
      ...activeSession, id: "aaaaaaaa-7777-4777-8777-777777777777", site_id: siteB.id, charger_id: chargerB.id,
    };
    let respondToOld!: (response: Response) => void;
    const oldResponse = new Promise<Response>((resolve) => { respondToOld = resolve; });
    const fetchMock = mockApi(({ tenantId, path }) => {
      if (path === "sites") return page([tenantId === tenantA ? siteA : siteB]);
      if (path === "chargers") return page([tenantId === tenantA ? chargerA : chargerB]);
      if (path === "tariffs") return page([tariff]);
      if (path === "sessions") return tenantId === tenantA ? oldResponse : page([newSession]);
      return emptyRead({ path });
    });
    render(<App />);
    submit(tenantA);
    const oldSignal = fetchMock.mock.calls.find(([input]) => typeof input === "string" && input.endsWith("/sessions"))?.[1]?.signal;
    expect(screen.getByRole("status")).toHaveTextContent("Loading tenant snapshot...");
    expect(screen.queryByText(siteA.name)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sessions" })).toBeDisabled();

    submit(tenantB, "test-only-new-token");
    expect(oldSignal?.aborted).toBe(true);
    expect(await screen.findByText(siteB.name)).toBeInTheDocument();
    expect(screen.getByText("No matching site telemetry is available.")).toBeInTheDocument();
    expect(screen.queryByRole("img", { name: "Latest reported power by site" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Sessions" }));
    expect(screen.getByText(`Session ${newSession.id}`)).toBeInTheDocument();

    const latePage = page([activeSession]);
    const readLatePage = vi.spyOn(latePage, "json");
    await act(async () => {
      respondToOld(latePage);
      await oldResponse;
      const body = readLatePage.mock.results[0];
      if (body?.type === "return") await body.value;
    });
    expect(readLatePage).toHaveBeenCalledOnce();
    expect(screen.getByText(`Session ${newSession.id}`)).toBeInTheDocument();
    expect(screen.queryByText(`Session ${activeSession.id}`)).not.toBeInTheDocument();
    expect(screen.queryByText(siteA.name)).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(`Loaded snapshot for tenant ${tenantB}.`);
  });

  it.each([
    { status: 401, message: "Authentication failed (401)" },
    { status: 403, message: "Access denied (403)" },
  ])("reports HTTP $status without displaying previous or partially authorized data", async ({ status, message }) => {
    const fetchMock = mockApi(({ tenantId, path, cursor }) => {
      if (path === "sites") return page([tenantId === tenantA ? siteA : siteB]);
      if (tenantId === tenantA && path === "sessions") return page([activeSession]);
      if (tenantId === tenantB && path === "billing/invoices") {
        return cursor === null ? page([], "invoice-page") : new Response(null, { status });
      }
      return emptyRead({ path });
    });
    render(<App />);
    submit(tenantA);
    expect(await screen.findByText(siteA.name)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Sessions" }));
    expect(screen.getByText(`Session ${activeSession.id}`)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Tenant UUID"), { target: { value: tenantB } });
    expect(screen.queryByText(siteA.name)).not.toBeInTheDocument();
    expect(screen.queryByText(`Session ${activeSession.id}`)).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(9);

    submit(tenantB);
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(screen.queryByText(siteA.name)).not.toBeInTheDocument();
    expect(screen.queryByText(siteB.name)).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("No snapshot loaded.");
    expect(screen.getByRole("button", { name: "Sites" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Sessions" })).toBeDisabled();
  });

  it("stops on a repeating cursor instead of showing partial inventory", async () => {
    const fetchMock = mockApi(({ path }) => {
      if (path === "sites") return page([siteA]);
      if (path === "sessions") return page([activeSession], "same-cursor");
      return emptyRead({ path });
    });
    render(<App />);
    submit(tenantA);

    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load a tenant snapshot.");
    expect(screen.queryByText(siteA.name)).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(10);
  });

  it("shows empty workflow states for a loaded tenant", async () => {
    mockApi(emptyRead);
    render(<App />);
    submit(tenantA);
    await screen.findByText(`Loaded snapshot for tenant ${tenantA}.`);

    fireEvent.click(screen.getByRole("button", { name: "Sessions" }));
    expect(screen.getByText("No active sessions for this tenant.")).toBeInTheDocument();
    expect(screen.getByText("No stopped sessions for this tenant.")).toBeInTheDocument();
    expect(screen.getByText("No connector allocations are available for this tenant.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Billing" }));
    expect(screen.getByText("No session events have been recorded for this period.")).toBeInTheDocument();
    expect(screen.getByText("No session charges have been finalized for this tenant.")).toBeInTheDocument();
    expect(screen.getByText("No platform invoices have been finalized for this tenant.")).toBeInTheDocument();
  });

  it("rejects a missing usage result instead of presenting it as zero", async () => {
    mockApi(({ path }) => path === "billing/usage" ? Response.json(null) : emptyRead({ path }));
    render(<App />);
    submit(tenantA);

    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load a tenant snapshot.");
    expect(screen.getByRole("button", { name: "Billing" })).toBeDisabled();
    expect(screen.queryByText("No session events have been recorded for this period.")).not.toBeInTheDocument();
  });

  it("refreshes using the in-memory token and surfaces faulted connector alerts", async () => {
    const faultReading = {
      tenant_id: tenantA,
      charger_id: chargerA.id,
      connector_id: 1,
      occurred_at: "2026-04-20T10:00:00Z",
      payload: { status: "faulted", power_w: 0, cumulative_energy_wh: 120 },
    };
    const fetchMock = mockApi(({ path }) => {
      if (path === "sites") return page([siteA]);
      if (path === "chargers") return page([chargerA]);
      if (path === "chargers/latest") return page([faultReading]);
      return emptyRead({ path });
    });
    render(<App />);
    submit(tenantA);
    expect(await screen.findByText("Active alerts (2)")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(9);

    fireEvent.click(screen.getByRole("button", { name: "Refresh snapshot" }));
    await act(async () => {
      await Promise.resolve();
    });
    expect(fetchMock).toHaveBeenCalledTimes(18);

    fireEvent.click(screen.getByRole("button", { name: "Clear workspace" }));
    expect(screen.queryByRole("button", { name: "Refresh snapshot" })).not.toBeInTheDocument();
  });

  it("submits new site creation through the tenant-scoped API", async () => {
    const fetchMock = vi.fn<typeof fetch>((input, init) => {
      if (typeof input !== "string") throw new Error("Expected string URL");
      const url = new URL(input, "http://localhost");
      const match = /^\/api\/v1\/tenants\/([^/]+)\/(.+)$/.exec(url.pathname);
      if (!match) throw new Error(`Unexpected path: ${url.pathname}`);
      const [, , path] = match;
      if (init?.method === "POST" && path === "sites") {
        return Promise.resolve(Response.json({ id: siteB.id, name: "East Hub", power_limit_w: 25000 }));
      }
      if (path === "sites") return Promise.resolve(page([siteA]));
      return Promise.resolve(emptyRead({ path }));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    submit(tenantA);
    await screen.findByText(`Loaded snapshot for tenant ${tenantA}.`);

    fireEvent.click(screen.getByRole("button", { name: "Sites" }));
    fireEvent.change(screen.getByLabelText("Site name"), { target: { value: "East Hub" } });
    fireEvent.change(screen.getByLabelText("Power limit (W)"), { target: { value: "25000" } });
    fireEvent.click(screen.getByRole("button", { name: "Add site" }));

    expect(await screen.findByText("Save site completed.")).toBeInTheDocument();
    const postCall = fetchMock.mock.calls.find(([, init]) => init?.method === "POST");
    expect(postCall?.[0]).toBe(`/api/v1/tenants/${tenantA}/sites`);
  });

  it("supports starting and stopping sessions from the Driver portal", async () => {
    const fetchMock = vi.fn<typeof fetch>((input, init) => {
      if (typeof input !== "string") throw new Error("Expected string URL");
      const url = new URL(input, "http://localhost");
      const match = /^\/api\/v1\/tenants\/([^/]+)\/(.+)$/.exec(url.pathname);
      if (!match) throw new Error(`Unexpected path: ${url.pathname}`);
      const [, , path] = match;
      if (init?.method === "POST" && path === "sessions") {
        return Promise.resolve(Response.json(activeSession, { status: 201 }));
      }
      if (init?.method === "POST" && path === `sessions/${activeSession.id}/stop`) {
        return Promise.resolve(Response.json({ ...activeSession, state: "stopped", stopped_at: "2026-04-20T11:00:00Z" }));
      }
      if (path === "sites") return Promise.resolve(page([siteA]));
      if (path === "chargers") return Promise.resolve(page([chargerA]));
      if (path === "tariffs") return Promise.resolve(page([tariff]));
      if (path === "sessions") return Promise.resolve(page([activeSession]));
      return Promise.resolve(emptyRead({ path }));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    submit(tenantA);
    await screen.findByText(`Loaded snapshot for tenant ${tenantA}.`);

    fireEvent.click(screen.getByRole("button", { name: "Switch portal" }));
    expect(screen.getByRole("link", { name: "Open Driver Kiosk in new tab" })).toHaveAttribute("href", "/?portal=driver");
    fireEvent.click(screen.getByRole("menuitem", { name: "Driver Kiosk" }));
    expect(screen.getByRole("heading", { name: "Driver" })).toBeInTheDocument();

    // Connector 1 has an active session and must be marked disabled (In use); Connector 2 is available.
    fireEvent.click(screen.getByRole("button", { name: "Available charger" }));
    const busyOption = screen.getByRole("option", { name: /Charger One #1 \(In use\)/ });
    expect(busyOption).toBeDisabled();
    const freeOption = screen.getByRole("option", { name: /Charger One #2 \(Available\)/ });
    expect(freeOption).not.toBeDisabled();
    fireEvent.click(freeOption);

    fireEvent.click(screen.getByRole("button", { name: "Start charging" }));
    expect(await screen.findByText("Start charging completed.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Stop charging" }));
    expect(await screen.findByText("Stop charging completed.")).toBeInTheDocument();

    const startCall = fetchMock.mock.calls.find(([url, init]) => url === `/api/v1/tenants/${tenantA}/sessions` && init?.method === "POST");
    const headers = startCall?.[1]?.headers as Record<string, string> | undefined;
    expect(headers?.["Idempotency-Key"]).toBeTruthy();
  });

  it("switches to Platform Ops portal, probes health and metrics, and shows Scaling & MapReduce", async () => {
    const fetchMock = vi.fn<typeof fetch>((input) => {
      if (input === "/health/live") return Promise.resolve(Response.json({ status: "ok", service: "api", version: "0.1.0", environment: "local" }));
      if (input === "/health/ready") return Promise.resolve(Response.json({ status: "ready", service: "api", version: "0.1.0", environment: "local" }));
      if (input === "/api/v1/meta") return Promise.resolve(Response.json({ name: "H.E.R.B.I.E.", version: "0.1.0", protocol: "simplified-mqtt-v1", phase: "foundation" }));
      if (input === "/api/v1/metrics") {
        return Promise.resolve(Response.json({
          total_requests: 42, status_2xx: 40, status_4xx: 2, status_429: 1, status_5xx: 0,
          latency_p50_ms: 4.5, latency_p95_ms: 18.2, latency_p99_ms: 25.0,
        }));
      }
      throw new Error("Unexpected path");
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Switch portal" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Platform Ops" }));
    expect(fetchMock).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Check platform health" }));
    expect(await screen.findByText("simplified-mqtt-v1")).toBeInTheDocument();
    expect(screen.getByText("ready")).toBeInTheDocument();
    expect(screen.getByText("42")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Scaling & MapReduce" }));
    expect(screen.getByTitle("Scaling and MapReduce results")).toHaveAttribute("src", "http://127.0.0.1:8050");
  });

  it("downloads tenant JSON export when clicking Export JSON", async () => {
    const createObjectUrl = vi.fn(() => "blob:tenant-export");
    const revokeObjectUrl = vi.fn();
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: createObjectUrl, revokeObjectURL: revokeObjectUrl }));

    const fetchMock = vi.fn<typeof fetch>((input) => {
      if (typeof input !== "string") throw new Error("Expected string URL");
      const url = new URL(input, "http://localhost");
      const match = /^\/api\/v1\/tenants\/([^/]+)\/(.+)$/.exec(url.pathname);
      if (!match) throw new Error(`Unexpected path: ${url.pathname}`);
      const [, , path] = match;
      if (path === "export") {
        return Promise.resolve(Response.json({ tenant_id: tenantA, sites: [siteA] }));
      }
      return Promise.resolve(emptyRead({ path }));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    submit(tenantA);
    await screen.findByText(`Loaded snapshot for tenant ${tenantA}.`);

    fireEvent.click(screen.getByRole("button", { name: "Export JSON" }));
    expect(await screen.findByText("Export JSON completed.")).toBeInTheDocument();
    expect(createObjectUrl).toHaveBeenCalledOnce();
    expect(revokeObjectUrl).toHaveBeenCalledWith("blob:tenant-export");
  });

  it("closes the portal switcher menu on Escape key", () => {
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Switch portal" }));
    expect(screen.getByRole("menu")).toBeInTheDocument();

    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  });
});
