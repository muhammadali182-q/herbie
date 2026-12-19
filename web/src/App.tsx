import { useEffect, useRef, useState } from "react";
import type { FormEvent, Ref } from "react";

import {
  createTariff,
  DashboardHttpError,
  extractAlerts,
  fetchPlatformHealth,
  fetchTenantExport,
  finalizePlatformInvoice,
  finalizeSessionCharge,
  formatCurrency,
  loadDashboard,
  parseTenantId,
  saveCharger,
  saveSite,
  startChargingSession,
  stopChargingSession,
} from "./dashboard";
import type { ConnectorAlert, DashboardData, PlatformHealth } from "./dashboard";
import { DriverPanel } from "./DriverPanel";
import { SelectField } from "./SelectField";
import { BillingPanels, SessionsPanels } from "./WorkflowPanels";

type Portal = "operator" | "driver" | "ops";
const operatorNav = ["Overview", "Sites", "Chargers", "Sessions", "Billing"] as const;
const driverNav = ["Charge", "Receipts"] as const;
const opsNav = ["Health & Metrics", "Scaling & MapReduce"] as const;
const portalMeta: Record<Portal, { label: string; subtitle: string; eyebrow: string; title: string }> = {
  operator: {
    label: "Operator Portal",
    subtitle: "Fleet control",
    eyebrow: "Operator workspace / Tenant dashboard",
    title: "Charging operations",
  },
  driver: {
    label: "Driver Kiosk",
    subtitle: "EV charging",
    eyebrow: "EV Driver / Charging kiosk",
    title: "Charge your vehicle",
  },
  ops: {
    label: "Platform Ops",
    subtitle: "Cloud operations",
    eyebrow: "Platform operations / Cloud monitoring",
    title: "System status",
  },
};

function initialPortal(): Portal {
  const param = new URLSearchParams(window.location.search).get("portal");
  if (param === "driver" || param === "ops") return param;
  return "operator";
}

const scalingDashboardUrl: string =
  (import.meta.env.VITE_SCALING_DASHBOARD_URL as string | undefined) || "http://127.0.0.1:8050";
const previewSiteCount = 8;
const numbers = new Intl.NumberFormat(undefined, { maximumFractionDigits: 3 });

type OperatorView = (typeof operatorNav)[number];
type DriverView = (typeof driverNav)[number];
type OpsView = (typeof opsNav)[number];
type SnapshotState =
  | { status: "idle" | "loading" }
  | { status: "error"; message: string; field?: "tenant" | "token" }
  | { status: "ready"; data: DashboardData };

type SiteLoad = {
  site: DashboardData["sites"][number];
  powerW: number | null;
  connectors: number;
  withReadings: number;
};

function formatPower(watts: number) {
  return `${numbers.format(watts / 1000)} kW`;
}

function summarizeSites(data: DashboardData) {
  const sites = new Map<string, SiteLoad>(data.sites.map((site) => [
    site.id, { site, powerW: null, connectors: 0, withReadings: 0 },
  ]));
  for (const charger of data.chargers) {
    const site = sites.get(charger.site_id);
    if (!site) continue;
    site.connectors += charger.connectors.length;

    const readings = data.latest.get(charger.id);
    if (!readings) continue;
    site.withReadings += readings.size;
    for (const { payload } of readings.values()) {
      site.powerW = (site.powerW ?? 0) + payload.power_w;
    }
  }

  return [...sites.values()].sort((a, b) => {
    const first = a.powerW === null ? -1 : Math.abs(a.powerW);
    const second = b.powerW === null ? -1 : Math.abs(b.powerW);
    return second - first || a.site.name.localeCompare(b.site.name);
  });
}

function NavIcon({ name }: { name: string }) {
  const props = { width: 17, height: 17, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", strokeWidth: 1.8, strokeLinecap: "round" as const, strokeLinejoin: "round" as const, "aria-hidden": true as const };
  switch (name) {
    case "Overview":
      return <svg {...props}><rect x="3" y="3" width="7" height="7" rx="1.5" /><rect x="14" y="3" width="7" height="7" rx="1.5" /><rect x="3" y="14" width="7" height="7" rx="1.5" /><rect x="14" y="14" width="7" height="7" rx="1.5" /></svg>;
    case "Sites":
      return <svg {...props}><path d="M12 21s-6-5.3-6-10a6 6 0 1 1 12 0c0 4.7-6 10-6 10Z" /><circle cx="12" cy="11" r="2.2" /></svg>;
    case "Chargers":
      return <svg {...props}><path d="M13 2 4 14h7l-1 8 9-12h-7l1-8Z" /></svg>;
    case "Sessions":
      return <svg {...props}><path d="M3 12h4l3-7 4 14 3-7h4" /></svg>;
    case "Billing":
    case "Receipts":
      return <svg {...props}><rect x="2" y="5" width="20" height="14" rx="2" /><path d="M2 10h20" /></svg>;
    case "Charge":
      return <svg {...props}><path d="M13 2 4 14h7l-1 8 9-12h-7l1-8Z" /></svg>;
    case "Health & Metrics":
      return <svg {...props}><circle cx="12" cy="12" r="9" /><path d="M8 12h2l1.5-3 2 6 1.5-3H16" /></svg>;
    default:
      return <svg {...props}><path d="M4 19V9" /><path d="M10 19V5" /><path d="M16 19v-7" /><path d="M21 19H3" /></svg>;
  }
}

function LoadPanel({ sites }: { sites: SiteLoad[] | null }) {
  const chartSites = sites?.slice(0, previewSiteCount).flatMap(({ site, powerW }, index) =>
    powerW === null ? [] : [{ site, powerW, index }],
  ) ?? [];

  return (
    <article className="panel load-panel">
      <div className="panel-heading">
        <h2>Site power usage</h2>
        {sites?.length ? (
          <div className="load-total">
            {chartSites.length > 0 ? (
              <strong>{formatPower(sites.reduce((sum, site) => sum + (site.powerW ?? 0), 0))}</strong>
            ) : null}
            <span>of {formatPower(sites.reduce((sum, { site }) => sum + site.power_limit_w, 0))} total cap</span>
          </div>
        ) : null}
      </div>

      {chartSites.length > 0 ? (
        <>
          <div
            aria-describedby="load-chart-values"
            aria-label="Latest reported power by site"
            className="bar-chart"
            role="img"
            style={{ gridTemplateColumns: `repeat(${chartSites.length}, minmax(0, 1fr))` }}
          >
            {chartSites.map(({ site, powerW }) => {
              const pct = site.power_limit_w > 0 ? Math.min(100, Math.round((Math.abs(powerW) / site.power_limit_w) * 100)) : 0;
              return (
                <div className="bar-slot" key={site.id} title={`${site.name}: ${formatPower(powerW)} of ${formatPower(site.power_limit_w)}`}>
                  <div className="bar-well">
                    <span style={{ height: `${pct}%` }} />
                  </div>
                  <strong>{formatPower(powerW)}</strong>
                  <small>{site.name}</small>
                </div>
              );
            })}
          </div>
          <p className="sr-only" id="load-chart-values">
            {chartSites.map(({ site, powerW }) => `${site.name}: ${formatPower(powerW)}.`).join(" ")}
          </p>
          <p className="chart-scale">Bar height shows reported load as a share of each site&apos;s configured power cap.</p>
          <p className="data-note">Sums include only the latest available connector samples, which may be from different times.</p>
        </>
      ) : (
        <p className="panel-note">{sites === null ? "Load a tenant snapshot to see reported power." : "No matching site telemetry is available."}</p>
      )}
    </article>
  );
}

function AlertsStrip({ alerts }: { alerts: ConnectorAlert[] }) {
  if (!alerts.length) return null;
  return (
    <section aria-label="Active fleet alerts" className="panel alert-strip">
      <div className="panel-heading">
        <h2>Active alerts ({alerts.length})</h2>
      </div>
      <ul className="alert-list" role="list">
        {alerts.map((alert) => (
          <li key={`${alert.kind}:${alert.chargerId}:${alert.connectorId}`}>
            <span className={`alert-pill alert-${alert.kind}`}>{alert.kind}</span>
            <strong>{alert.chargerName} / Connector {alert.connectorId}</strong>
            <span>{alert.siteName} — {alert.detail}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function SitesPanel({ sites, onOpen, headingRef, busy = false, onSaveSite }: {
  sites: SiteLoad[] | null;
  onOpen?: () => void;
  headingRef?: Ref<HTMLHeadingElement>;
  busy?: boolean;
  onSaveSite?: (payload: {
    name: string;
    power_limit_w: number;
    maintenance_start: string | null;
    maintenance_end: string | null;
    offline_alert_after_s: number | null;
  }) => Promise<void>;
}) {
  const shown = onOpen ? sites?.slice(0, previewSiteCount) : sites;
  const [name, setName] = useState("");
  const [powerLimitW, setPowerLimitW] = useState("20000");
  const [offlineAfterS, setOfflineAfterS] = useState("60");
  const [maintenanceStart, setMaintenanceStart] = useState("");
  const [maintenanceEnd, setMaintenanceEnd] = useState("");

  function handleAddSite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!onSaveSite || !name.trim()) return;
    const limit = Number.parseInt(powerLimitW, 10);
    if (!Number.isFinite(limit) || limit < 1) return;
    const offline = offlineAfterS.trim() ? Number.parseInt(offlineAfterS, 10) : null;
    void onSaveSite({
      name: name.trim(),
      power_limit_w: limit,
      maintenance_start: maintenanceStart ? new Date(maintenanceStart).toISOString() : null,
      maintenance_end: maintenanceEnd ? new Date(maintenanceEnd).toISOString() : null,
      offline_alert_after_s: offline && offline > 0 ? offline : null,
    }).then(() => {
      setName("");
      setMaintenanceStart("");
      setMaintenanceEnd("");
    });
  }

  return (
    <section className="panel sites-panel">
      <div className="panel-heading">
        <h2 ref={headingRef} tabIndex={headingRef ? -1 : undefined}>{onOpen ? "Site load and limits" : "Sites"}</h2>
        {onOpen ? <button className="text-button" disabled={!sites?.length} onClick={onOpen} type="button">Open all sites</button> : null}
      </div>

      {!onOpen && onSaveSite ? (
        <form className="action-form" onSubmit={handleAddSite}>
          <div className="action-grid action-grid-sites">
            <label>
              Site name
              <input onChange={(event) => setName(event.currentTarget.value)} placeholder="East Hub" required value={name} />
            </label>
            <label>
              Power limit (W)
              <input min={1} onChange={(event) => setPowerLimitW(event.currentTarget.value)} required type="number" value={powerLimitW} />
            </label>
            <label>
              Offline alert (s)
              <input min={1} onChange={(event) => setOfflineAfterS(event.currentTarget.value)} type="number" value={offlineAfterS} />
            </label>
            <label>
              Maintenance start
              <input onChange={(event) => setMaintenanceStart(event.currentTarget.value)} type="datetime-local" value={maintenanceStart} />
            </label>
            <label>
              Maintenance end
              <input onChange={(event) => setMaintenanceEnd(event.currentTarget.value)} type="datetime-local" value={maintenanceEnd} />
            </label>
            <div className="action-submit">
              <button className="primary-button" disabled={busy} type="submit">Add site</button>
            </div>
          </div>
        </form>
      ) : null}

      {shown?.length ? (
        <div className="site-list">
          {shown.map(({ site, powerW, connectors, withReadings }, index) => {
            const share = powerW !== null && site.power_limit_w > 0 ? powerW / site.power_limit_w * 100 : null;
            return (
              <article key={site.id}>
                <div className="site-name">
                  <strong>{onOpen ? <small aria-hidden="true" className="site-index">{index + 1}</small> : null}{site.name}</strong>
                  <span>{numbers.format(withReadings)} of {numbers.format(connectors)} connectors with readings</span>
                  {!onOpen ? (
                    <>
                      <span>{site.maintenance_start !== null || site.maintenance_end !== null
                        ? `Maintenance: ${site.maintenance_start ?? "not set"} to ${site.maintenance_end ?? "not set"}`
                        : "Maintenance window not set"}</span>
                      <span>{site.offline_alert_after_s === null ? "Offline alert threshold not set" : `Offline alert after ${numbers.format(site.offline_alert_after_s)} s`}</span>
                    </>
                  ) : null}
                </div>
                {share !== null ? (
                  <div className="capacity-row">
                    <div aria-hidden="true" className="capacity-track">
                      <span style={{ width: `${Math.min(100, Math.max(0, share))}%` }} />
                    </div>
                    <span className="capacity-pct">{numbers.format(Math.round(share))}%</span>
                  </div>
                ) : <span className="track-note">No load ratio available</span>}
                <div className="site-stat">
                  <strong>{powerW === null ? "No reading" : `${formatPower(powerW)}`}</strong>
                  <span>of {formatPower(site.power_limit_w)} limit</span>
                </div>
              </article>
            );
          })}
        </div>
      ) : <p className="panel-note">{sites === null ? "Site inventory is not loaded." : "No sites are registered for this tenant."}</p>}
      {!onOpen ? <p className="panel-note">Limits are configured values. See Sessions for current connector allocations.</p> : null}
    </section>
  );
}

function ChargersPanel({ data, headingRef, busy = false, onSaveCharger }: {
  data: DashboardData;
  headingRef: Ref<HTMLHeadingElement>;
  busy?: boolean;
  onSaveCharger?: (payload: { site_id: string; name: string; power_limit_w: number; connector_limit_w: number }) => Promise<void>;
}) {
  const siteNames = new Map(data.sites.map(({ id, name }) => [id, name]));
  const [siteId, setSiteId] = useState(data.sites[0]?.id ?? "");
  const [name, setName] = useState("");
  const [powerLimitW, setPowerLimitW] = useState("7200");
  const effectiveSiteId = data.sites.some((site) => site.id === siteId) ? siteId : (data.sites[0]?.id ?? "");

  function handleAddCharger(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!onSaveCharger || !effectiveSiteId || !name.trim()) return;
    const limit = Number.parseInt(powerLimitW, 10);
    if (!Number.isFinite(limit) || limit < 1) return;
    void onSaveCharger({
      site_id: effectiveSiteId,
      name: name.trim(),
      power_limit_w: limit,
      connector_limit_w: limit,
    }).then(() => setName(""));
  }

  return (
    <section className="panel sites-panel">
      <div className="panel-heading">
        <h2 ref={headingRef} tabIndex={-1}>Chargers</h2>
      </div>
      {onSaveCharger && data.sites.length > 0 ? (
        <form className="action-form" onSubmit={handleAddCharger}>
          <div className="action-grid">
            <label>
              Site
              <SelectField
                ariaLabel="Site"
                onChange={setSiteId}
                options={data.sites.map((site) => ({ value: site.id, label: site.name }))}
                value={effectiveSiteId}
              />
            </label>
            <label>
              Charger name
              <input onChange={(event) => setName(event.currentTarget.value)} placeholder="Bay 4" required value={name} />
            </label>
            <label>
              Power limit (W)
              <input min={1} onChange={(event) => setPowerLimitW(event.currentTarget.value)} required type="number" value={powerLimitW} />
            </label>
            <div className="action-submit">
              <button className="primary-button" disabled={busy} type="submit">Register charger</button>
            </div>
          </div>
        </form>
      ) : null}
      {data.chargers.length ? (
        <div className="site-list">
          {data.chargers.map((charger) => (
            <article key={charger.id}>
              <div className="site-name">
                <strong>{charger.name}</strong>
                <span>{siteNames.get(charger.site_id) ?? "Site not in inventory"}</span>
                <span>{formatPower(charger.power_limit_w)} charger limit</span>
              </div>
              {charger.connectors.length ? (
                <ul className="connector-list">
                  {charger.connectors.map((connector) => {
                    const reading = data.latest.get(charger.id)?.get(connector.id);
                    return (
                      <li key={connector.id}>
                        <strong>Connector {connector.id}</strong>
                        <span>{formatPower(connector.power_limit_w)} connector limit</span>
                        {reading ? (
                          <>
                            <span>{reading.payload.status} / {formatPower(reading.payload.power_w)} / {numbers.format(reading.payload.cumulative_energy_wh)} Wh meter reading</span>
                            <time dateTime={reading.occurred_at}>Sample: {reading.occurred_at}</time>
                          </>
                        ) : <span>No latest reading</span>}
                      </li>
                    );
                  })}
                </ul>
              ) : <p className="track-note">No registered connectors</p>}
            </article>
          ))}
        </div>
      ) : <p className="panel-note">No chargers are registered for this tenant.</p>}
    </section>
  );
}

function TariffsPanel({ tariffs, preview = false, busy = false, onCreateTariff }: {
  tariffs: DashboardData["tariffs"] | null;
  preview?: boolean;
  busy?: boolean;
  onCreateTariff?: (payload: { name: string; currency: string; energy_minor_per_kwh: number; session_fee_minor: number }) => Promise<void>;
}) {
  const shown = preview ? tariffs?.slice(0, 4) : tariffs;
  const [name, setName] = useState("");
  const [currency, setCurrency] = useState("USD");
  const [energyMinor, setEnergyMinor] = useState("37");
  const [sessionFeeMinor, setSessionFeeMinor] = useState("50");

  function handleAddTariff(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!onCreateTariff || !name.trim()) return;
    const energy = Number.parseInt(energyMinor, 10);
    const fee = Number.parseInt(sessionFeeMinor, 10);
    if (!Number.isFinite(energy) || energy < 0 || !Number.isFinite(fee) || fee < 0) return;
    void onCreateTariff({
      name: name.trim(),
      currency: currency.trim().toUpperCase(),
      energy_minor_per_kwh: energy,
      session_fee_minor: fee,
    }).then(() => setName(""));
  }

  return (
    <article className="panel">
      <div className="panel-heading">
        <h2>Tariffs</h2>
      </div>
      {!preview && onCreateTariff ? (
        <form className="action-form" onSubmit={handleAddTariff}>
          <div className="action-grid">
            <label>
              Tariff name
              <input onChange={(event) => setName(event.currentTarget.value)} placeholder="Evening Peak" required value={name} />
            </label>
            <label>
              Currency
              <input maxLength={3} onChange={(event) => setCurrency(event.currentTarget.value)} pattern="[A-Za-z]{3}" required value={currency} />
            </label>
            <label>
              Energy (minor/kWh)
              <input min={0} onChange={(event) => setEnergyMinor(event.currentTarget.value)} required type="number" value={energyMinor} />
            </label>
            <label>
              Session fee (minor)
              <input min={0} onChange={(event) => setSessionFeeMinor(event.currentTarget.value)} required type="number" value={sessionFeeMinor} />
            </label>
            <div className="action-submit">
              <button className="primary-button" disabled={busy} type="submit">Add tariff</button>
            </div>
          </div>
        </form>
      ) : null}
      {shown?.length ? (
        <div className="tariff-list">
          {shown.map((tariff) => (
            <div key={tariff.id}>
              <span aria-hidden="true" className="tariff-code">{tariff.currency}</span>
              <p>
                <strong>{tariff.name}</strong>
                <small>{formatCurrency(tariff.energy_minor_per_kwh, tariff.currency)} / kWh · {formatCurrency(tariff.session_fee_minor, tariff.currency)} / session</small>
              </p>
              <span className="tariff-version">v{tariff.version}</span>
            </div>
          ))}
        </div>
      ) : <p className="panel-note">{tariffs === null ? "Tariff inventory is not loaded." : "No tariffs are configured for this tenant."}</p>}
      {preview && tariffs && tariffs.length > 4 ? <p className="data-note">Open Billing to see all {numbers.format(tariffs.length)} tariffs.</p> : null}
    </article>
  );
}

function App() {
  const [portal, setPortal] = useState<Portal>(initialPortal);
  const [menuOpen, setMenuOpen] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [tenantInput, setTenantInput] = useState("");
  const [state, setState] = useState<SnapshotState>({ status: "idle" });
  const [view, setView] = useState<OperatorView>("Overview");
  const [driverView, setDriverView] = useState<DriverView>("Charge");
  const [opsView, setOpsView] = useState<OpsView>("Health & Metrics");
  const [actionBusy, setActionBusy] = useState(false);
  const [actionMessage, setActionMessage] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [lastLoadedAt, setLastLoadedAt] = useState<string | null>(null);
  const [platformHealth, setPlatformHealth] = useState<PlatformHealth | null>(null);
  const [healthLoading, setHealthLoading] = useState(false);
  const [frameHeight, setFrameHeight] = useState(1450);
  const tokenInput = useRef<HTMLInputElement>(null);
  const sessionToken = useRef<string | null>(null);
  const activeRequest = useRef<AbortController | null>(null);
  const detailHeading = useRef<HTMLHeadingElement>(null);
  const portalMenuRef = useRef<HTMLDivElement>(null);

  useEffect(() => () => {
    activeRequest.current?.abort();
    activeRequest.current = null;
    sessionToken.current = null;
  }, []);
  useEffect(() => {
    if (portal === "operator" && view !== "Overview") detailHeading.current?.focus();
  }, [portal, view]);
  useEffect(() => {
    if (!menuOpen) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") setMenuOpen(false);
    }
    function onMouseDown(event: MouseEvent) {
      if (portalMenuRef.current && !portalMenuRef.current.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    }
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("mousedown", onMouseDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("mousedown", onMouseDown);
    };
  }, [menuOpen]);
  useEffect(() => {
    function onMessage(event: MessageEvent<unknown>) {
      if (
        typeof event.data === "object" &&
        event.data !== null &&
        "type" in event.data &&
        event.data.type === "herbie-frame-height" &&
        "height" in event.data &&
        typeof event.data.height === "number" &&
        event.data.height > 200
      ) {
        setFrameHeight(event.data.height + 24);
      }
    }
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, []);

  function selectPortal(next: Portal) {
    setPortal(next);
    setMenuOpen(false);
    const url = new URL(window.location.href);
    url.searchParams.set("portal", next);
    window.history.replaceState(null, "", url.toString());
  }

  const tenantId = parseTenantId(tenantInput);
  const data = state.status === "ready" && state.data.tenantId === tenantId ? state.data : null;
  const sites = data ? summarizeSites(data) : null;
  const alerts = data ? extractAlerts(data) : [];
  const metrics = [
    { label: "Registered sites", value: data?.sites.length, detail: "Tenant site inventory" },
    { label: "Registered chargers", value: data?.chargers.length, detail: "Tenant charger inventory" },
    {
      label: "Connectors with readings",
      value: data ? [...data.latest.values()].reduce((sum, readings) => sum + readings.size, 0) : undefined,
      detail: data ? `of ${numbers.format(data.chargers.reduce((sum, charger) => sum + charger.connectors.length, 0))} registered connectors` : "Latest samples not loaded",
    },
    { label: "Configured tariffs", value: data?.tariffs.length, detail: "Tenant tariff inventory" },
  ];

  function clearSnapshot() {
    activeRequest.current?.abort();
    activeRequest.current = null;
    sessionToken.current = null;
    setActionMessage(null);
    setLastLoadedAt(null);
    setState({ status: "idle" });
    setView("Overview");
  }

  function fetchSnapshot(targetTenant: string, token: string, preserveView = false): Promise<void> {
    activeRequest.current?.abort();
    const request = new AbortController();
    activeRequest.current = request;
    if (!preserveView) setState({ status: "loading" });

    return loadDashboard(targetTenant, token, request.signal).then((snapshot) => {
      if (activeRequest.current !== request) return;
      activeRequest.current = null;
      sessionToken.current = token;
      setLastLoadedAt(new Date().toISOString().slice(11, 19));
      setState({ status: "ready", data: snapshot });
    }, (error: unknown) => {
      if (activeRequest.current !== request) return;
      activeRequest.current = null;
      request.abort();
      sessionToken.current = null;

      let message = "Could not load a tenant snapshot. Check the API connection and try again.";
      if (error instanceof DashboardHttpError) {
        if (error.status === 401) message = "Authentication failed (401). Paste a valid, unexpired bearer token and try again.";
        else if (error.status === 403) message = "Access denied (403). The token is not authorized for this tenant.";
        else if (error.status === 429) message = "Rate limit exceeded (429). Wait a moment before refreshing.";
        else message = `Could not load a tenant snapshot (HTTP ${error.status}).`;
      }
      setState({ status: "error", message });
    });
  }

  async function runOperatorAction(label: string, action: (targetTenant: string, token: string) => Promise<void>) {
    const token = sessionToken.current;
    if (!tenantId || !token) {
      setActionMessage({ kind: "err", text: "Load a tenant snapshot before running operator actions." });
      return;
    }
    setActionBusy(true);
    setActionMessage(null);
    try {
      await action(tenantId, token);
      await fetchSnapshot(tenantId, token, true);
      setActionMessage({ kind: "ok", text: `${label} completed.` });
    } catch (error: unknown) {
      let text = `${label} failed.`;
      if (error instanceof DashboardHttpError) {
        if (error.status === 403) text = `${label} denied (403). Tenant administrator role required.`;
        else if (error.status === 429) text = `${label} throttled (429). Please wait and try again.`;
        else if (error.detail) text = `${label} failed (${error.status}): ${error.detail}`;
        else text = `${label} failed (HTTP ${error.status}).`;
      }
      setActionMessage({ kind: "err", text });
    } finally {
      setActionBusy(false);
    }
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    clearSnapshot();

    if (!tenantId) {
      setState({ status: "error", field: "tenant", message: "Enter a valid tenant UUID." });
      return;
    }

    const input = tokenInput.current;
    const token = input?.value.trim();
    if (!input || !token) {
      setState({ status: "error", field: "token", message: "Paste a bearer token to load this tenant." });
      return;
    }
    input.value = "";
    void fetchSnapshot(tenantId, token);
  }

  const operatorTitles: Record<OperatorView, string> = {
    Overview: "Charging operations",
    Sites: "Site directory",
    Chargers: "Charger inventory",
    Sessions: "Sessions & power",
    Billing: "Billing & tariffs",
  };
  const pageTitle = portal === "operator"
    ? operatorTitles[view]
    : portal === "driver"
      ? (driverView === "Charge" ? "Charge your vehicle" : "Driver billing & receipts")
      : opsView;

  return (
    <div className={sidebarCollapsed ? "console-shell sidebar-collapsed" : "console-shell"}>
      <aside className="sidebar">
        <div className="brand-block">
          {!sidebarCollapsed ? (
            <div className="brand-copy">
              <strong>H.E.R.B.I.E</strong>
              <span>{portalMeta[portal].subtitle}</span>
            </div>
          ) : null}
          <button
            aria-label={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
            className="sidebar-toggle"
            onClick={() => setSidebarCollapsed((c) => !c)}
            title={sidebarCollapsed ? "Expand sidebar" : "Collapse sidebar"}
            type="button"
          >
            {sidebarCollapsed ? "\u203A" : "\u2039"}
          </button>
        </div>

        <nav aria-label="Primary navigation">
          {portal === "operator" ? operatorNav.map((item) => (
            <button
              aria-current={item === view ? "page" : undefined}
              className={item === view ? "nav-item active" : "nav-item"}
              disabled={item !== "Overview" && !data}
              key={item}
              onClick={() => setView(item)}
              title={item}
              type="button"
            >
              <NavIcon name={item} />
              <span className="nav-label">{item}</span>
            </button>
          )) : portal === "driver" ? driverNav.map((item) => (
            <button
              aria-current={item === driverView ? "page" : undefined}
              className={item === driverView ? "nav-item active" : "nav-item"}
              disabled={item !== "Charge" && !data}
              key={item}
              onClick={() => setDriverView(item)}
              title={item}
              type="button"
            >
              <NavIcon name={item} />
              <span className="nav-label">{item}</span>
            </button>
          )) : opsNav.map((item) => (
            <button
              aria-current={item === opsView ? "page" : undefined}
              className={item === opsView ? "nav-item active" : "nav-item"}
              key={item}
              onClick={() => setOpsView(item)}
              title={item}
              type="button"
            >
              <NavIcon name={item} />
              <span className="nav-label">{item}</span>
            </button>
          ))}
        </nav>

        <div className="sidebar-foot">
          <span className={data ? "pulse-dot snapshot-loaded" : "pulse-dot"} aria-hidden="true" />
          {!sidebarCollapsed ? (
            <div>
              <strong>{data ? "Connected" : portalMeta[portal].label}</strong>
              <span>{data && lastLoadedAt ? `Updated ${lastLoadedAt} UTC` : "API workspace"}</span>
            </div>
          ) : null}
        </div>
      </aside>

      <main>
        <header className="topbar">
          <div>
            <h1>{pageTitle}</h1>
          </div>
          <div className="topbar-actions">
            {data && portal !== "ops" ? (
              <>
                <button
                  className="outline-button"
                  disabled={actionBusy}
                  onClick={() => {
                    if (tenantId && sessionToken.current) void fetchSnapshot(tenantId, sessionToken.current, true);
                  }}
                  type="button"
                >
                  Refresh
                </button>
                {portal === "operator" ? (
                  <button
                    className="outline-button"
                    disabled={actionBusy}
                    onClick={() => {
                      void runOperatorAction("Export JSON", async (targetTenant, token) => {
                        const payload = await fetchTenantExport(targetTenant, token);
                        const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
                        const url = URL.createObjectURL(blob);
                        const link = document.createElement("a");
                        link.href = url;
                        link.download = `herbie-tenant-${targetTenant}.json`;
                        link.click();
                        URL.revokeObjectURL(url);
                      });
                    }}
                    type="button"
                  >
                    Export JSON
                  </button>
                ) : null}
              </>
            ) : (
              <span className="snapshot-badge">{portalMeta[portal].label}</span>
            )}
            <a
              className="outline-button"
              href="https://github.com/muhammadali182-q/herbie/blob/main/docs/product/traceability.md"
            >
              View evidence
            </a>
            <div className="portal-switcher" ref={portalMenuRef}>
              <button
                aria-expanded={menuOpen}
                aria-haspopup="menu"
                aria-label="Switch portal"
                className="outline-button portal-trigger"
                onClick={() => setMenuOpen((open) => !open)}
                type="button"
              >
                &#8943;
              </button>
              {menuOpen ? (
                <div className="portal-menu" role="menu">
                  {(["operator", "driver", "ops"] as const).map((key) => (
                    <div className="portal-menu-row" key={key}>
                      <button
                        className={portal === key ? "portal-option active" : "portal-option"}
                        onClick={() => selectPortal(key)}
                        role="menuitem"
                        type="button"
                      >
                        {portalMeta[key].label}
                      </button>
                      <a
                        aria-label={`Open ${portalMeta[key].label} in new tab`}
                        className="portal-popout"
                        href={`/?portal=${key}`}
                        rel="noopener noreferrer"
                        target="_blank"
                      >
                        &#8599;
                      </a>
                    </div>
                  ))}
                </div>
              ) : null}
            </div>
          </div>
        </header>

        <form
          aria-labelledby="tenant-access"
          autoComplete="off"
          className="panel access-panel"
          onSubmit={handleSubmit}
          style={
            portal === "ops" ||
            (data !== null && portal === "operator" && view !== "Overview") ||
            (data !== null && portal === "driver" && driverView !== "Charge")
              ? { display: "none" }
              : undefined
          }
        >
          <h2 id="tenant-access">Connect to operator</h2>
          <p className="panel-note" id="token-hint">Enter an Operator UUID and access token. Tokens stay in memory only and are never saved to disk.</p>
          <div className="access-fields">
            <label>
              Tenant UUID
              <input
                aria-invalid={state.status === "error" && state.field === "tenant" ? true : undefined}
                autoCapitalize="none"
                onChange={(event) => {
                  setTenantInput(event.currentTarget.value);
                  clearSnapshot();
                }}
                required
                spellCheck={false}
                value={tenantInput}
              />
            </label>
            <label>
              Bearer token
              <input
                aria-describedby="token-hint"
                aria-invalid={state.status === "error" && state.field === "token" ? true : undefined}
                onChange={clearSnapshot}
                ref={tokenInput}
                required
                spellCheck={false}
                type="password"
              />
            </label>
            <div className="access-actions">
              <button className="primary-button" type="submit">Load snapshot</button>
              {data ? (
                <button
                  className="outline-button"
                  disabled={actionBusy}
                  onClick={() => {
                    if (tenantId && sessionToken.current) void fetchSnapshot(tenantId, sessionToken.current, true);
                  }}
                  type="button"
                >
                  Refresh snapshot
                </button>
              ) : null}
              <button className="text-button" onClick={() => {
                clearSnapshot();
                setTenantInput("");
                if (tokenInput.current) tokenInput.current.value = "";
              }} type="button">Clear workspace</button>
            </div>
          </div>
          {state.status === "error" ? <p className="access-error" role="alert">{state.message}</p> : null}
        </form>

        <p
          className={portal === "ops" || (data !== null && portal === "operator" && view !== "Overview") ? "sr-only" : "access-feedback status-strip"}
          role="status"
        >
          {state.status === "loading" ? "Loading tenant snapshot..." : data ? `Loaded snapshot for tenant ${data.tenantId}.` : "No snapshot loaded."}
        </p>

        {actionMessage ? (
          <p className={actionMessage.kind === "err" ? "access-error action-banner" : "inline-feedback action-banner"}>{actionMessage.text}</p>
        ) : null}

        {portal === "ops" ? (
          opsView === "Health & Metrics" ? (
            <div className="workflow-stack">
              <section aria-labelledby="platform-health-heading" className="panel">
                <div className="panel-heading">
                  <h2 id="platform-health-heading" ref={detailHeading} tabIndex={-1}>Platform health</h2>
                  <button
                    className="primary-button"
                    disabled={healthLoading}
                    onClick={() => {
                      setHealthLoading(true);
                      void fetchPlatformHealth()
                        .then(setPlatformHealth)
                        .catch(() => setPlatformHealth({
                          live: "unreachable",
                          ready: "unreachable",
                          readyOk: false,
                          version: "-",
                          protocol: "-",
                          environment: "-",
                          metrics: null,
                        }))
                        .finally(() => setHealthLoading(false));
                    }}
                    type="button"
                  >
                    {healthLoading ? "Checking..." : "Check platform health"}
                  </button>
                </div>
                {platformHealth ? (
                  <div className="health-body">
                    <div className="health-meta-grid">
                      <div className="health-item">
                        <span className="health-label">Liveness</span>
                        <span className={platformHealth.live === "ok" ? "status-pill status-active" : "status-pill status-error"}>
                          {platformHealth.live}
                        </span>
                      </div>
                      <div className="health-item">
                        <span className="health-label">Readiness</span>
                        <span className={platformHealth.readyOk ? "status-pill status-active" : "status-pill status-error"}>
                          {platformHealth.ready}
                        </span>
                      </div>
                      <div className="health-item">
                        <span className="health-label">API version</span>
                        <strong className="health-value">{platformHealth.version}</strong>
                      </div>
                      <div className="health-item">
                        <span className="health-label">Protocol</span>
                        <strong className="health-value">{platformHealth.protocol}</strong>
                      </div>
                      <div className="health-item">
                        <span className="health-label">Environment</span>
                        <span className="status-pill status-stopped">{platformHealth.environment}</span>
                      </div>
                    </div>
                    {platformHealth.metrics ? (
                      <div className="health-metrics-grid">
                        <div className="health-tile">
                          <span className="health-label">Total requests</span>
                          <strong className="health-big">{numbers.format(platformHealth.metrics.total_requests)}</strong>
                        </div>
                        <div className="health-tile">
                          <span className="health-label">2xx OK</span>
                          <strong className="health-big tone-ok">{numbers.format(platformHealth.metrics.status_2xx)}</strong>
                        </div>
                        <div className="health-tile">
                          <span className="health-label">4xx Client</span>
                          <strong className={platformHealth.metrics.status_4xx > 0 ? "health-big tone-warn" : "health-big"}>
                            {numbers.format(platformHealth.metrics.status_4xx)}
                          </strong>
                        </div>
                        <div className="health-tile">
                          <span className="health-label">429 Rate limited</span>
                          <strong className={platformHealth.metrics.status_429 > 0 ? "health-big tone-warn" : "health-big"}>
                            {numbers.format(platformHealth.metrics.status_429)}
                          </strong>
                        </div>
                        <div className="health-tile">
                          <span className="health-label">5xx Server</span>
                          <strong className={platformHealth.metrics.status_5xx > 0 ? "health-big tone-err" : "health-big"}>
                            {numbers.format(platformHealth.metrics.status_5xx)}
                          </strong>
                        </div>
                        <div className="health-tile">
                          <span className="health-label">Latency p50 / p95 / p99</span>
                          <strong className={platformHealth.metrics.latency_p95_ms < 1000 ? "health-big tone-ok" : "health-big tone-err"}>
                            {platformHealth.metrics.latency_p50_ms} / {platformHealth.metrics.latency_p95_ms} / {platformHealth.metrics.latency_p99_ms} ms
                          </strong>
                        </div>
                      </div>
                    ) : null}
                  </div>
                ) : <p className="panel-note">Click Check platform health to probe /health/live, /health/ready, /api/v1/meta, and /api/v1/metrics.</p>}
              </section>
            </div>
          ) : (
            <iframe
              className="ops-frame"
              scrolling="no"
              src={scalingDashboardUrl}
              style={{ height: `${frameHeight}px` }}
              title="Scaling and MapReduce results"
            />
          )
        ) : portal === "driver" ? (
          data ? (
            <DriverPanel
              busy={actionBusy}
              data={data}
              headingRef={detailHeading}
              tab={driverView}
              onFinalizeCharge={(sessionId) =>
                runOperatorAction("Finalize receipt", (targetTenant, token) =>
                  finalizeSessionCharge(targetTenant, token, sessionId),
                )
              }
              onStartSession={(payload) =>
                runOperatorAction("Start charging", (targetTenant, token) =>
                  startChargingSession(targetTenant, token, payload),
                )
              }
              onStopSession={(sessionId) =>
                runOperatorAction("Stop charging", (targetTenant, token) =>
                  stopChargingSession(targetTenant, token, sessionId),
                )
              }
            />
          ) : (
            <section className="panel">
              <div className="panel-heading">
                <h2>Connect to an operator station</h2>
              </div>
              <p className="panel-note">Enter a tenant UUID and bearer token above to see available chargers and start a session.</p>
            </section>
          )
        ) : view === "Overview" ? (
          <div className="workflow-stack">
            <section className="grid-summary" aria-label="Tenant fleet summary">
              {metrics.map(({ label, value, detail }) => (
                <article className="metric-card" key={label}>
                  <span>{label}</span>
                  <div><strong>{value === undefined ? "-" : numbers.format(value)}</strong></div>
                  <p>{detail}</p>
                </article>
              ))}
            </section>
            <AlertsStrip alerts={alerts} />
            <div className="operations-grid">
              <LoadPanel sites={sites} />
              <TariffsPanel preview tariffs={data?.tariffs ?? null} />
            </div>
            <SitesPanel sites={sites} onOpen={() => setView("Sites")} />
          </div>
        ) : view === "Sites" ? (
          <SitesPanel
            busy={actionBusy}
            headingRef={detailHeading}
            onSaveSite={(payload) =>
              runOperatorAction("Save site", (targetTenant, token) =>
                saveSite(targetTenant, token, { id: crypto.randomUUID(), ...payload }),
              )
            }
            sites={sites}
          />
        ) : view === "Chargers" && data ? (
          <div className="workflow-stack">
            <AlertsStrip alerts={alerts} />
            <ChargersPanel
              busy={actionBusy}
              data={data}
              headingRef={detailHeading}
              onSaveCharger={(payload) =>
                runOperatorAction("Register charger", (targetTenant, token) =>
                  saveCharger(targetTenant, token, {
                    id: crypto.randomUUID(),
                    site_id: payload.site_id,
                    name: payload.name,
                    power_limit_w: payload.power_limit_w,
                    connectors: [{ id: 1, power_limit_w: payload.connector_limit_w }],
                  }),
                )
              }
            />
          </div>
        ) : view === "Sessions" && data ? (
          <SessionsPanels data={data} headingRef={detailHeading} />
        ) : view === "Billing" && data ? (
          <div className="workflow-stack">
            <BillingPanels
              busy={actionBusy}
              data={data}
              headingRef={detailHeading}
              onFinalizeCharge={(sessionId) =>
                runOperatorAction("Finalize charge", (targetTenant, token) =>
                  finalizeSessionCharge(targetTenant, token, sessionId),
                )
              }
              onFinalizeInvoice={(periodStart, periodEnd) =>
                runOperatorAction("Generate invoice", (targetTenant, token) =>
                  finalizePlatformInvoice(targetTenant, token, periodStart, periodEnd),
                )
              }
            />
            <TariffsPanel
              busy={actionBusy}
              onCreateTariff={(payload) =>
                runOperatorAction("Add tariff", (targetTenant, token) =>
                  createTariff(targetTenant, token, { id: crypto.randomUUID(), ...payload }),
                )
              }
              tariffs={data.tariffs}
            />
          </div>
        ) : null}

        <footer>
          <span>H.E.R.B.I.E / SE 315 Cloud Computing</span>
          <span>Bearer token kept in memory only; cleared on workspace reset.</span>
        </footer>
      </main>
    </div>
  );
}

export default App;
