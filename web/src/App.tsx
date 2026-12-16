import { useEffect, useRef, useState } from "react";
import type { FormEvent, Ref } from "react";

import { DashboardHttpError, loadDashboard, parseTenantId } from "./dashboard";
import type { DashboardData } from "./dashboard";
import { BillingPanels, SessionsPanels } from "./WorkflowPanels";

const navigation = ["Overview", "Sites", "Chargers", "Sessions", "Billing", "Scaling & MapReduce"] as const;
const previewSiteCount = 8;
const numbers = new Intl.NumberFormat(undefined, { maximumFractionDigits: 3 });

type View = (typeof navigation)[number];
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

function LoadPanel({ sites }: { sites: SiteLoad[] | null }) {
  const chartSites = sites?.slice(0, previewSiteCount).flatMap(({ site, powerW }, index) =>
    powerW === null ? [] : [{ site, powerW, index }],
  ) ?? [];
  const peakMagnitude = Math.max(1, ...chartSites.map(({ powerW }) => Math.abs(powerW)));

  return (
    <article className="panel load-panel">
      <div className="panel-heading">
        <div>
          <p className="eyebrow">Reported site demand</p>
          <h2>Load envelope</h2>
        </div>
        {sites?.length ? (
          <div className="load-total">
            {chartSites.length > 0 ? (
              <strong>{formatPower(sites.reduce((sum, site) => sum + (site.powerW ?? 0), 0))}</strong>
            ) : null}
            <span>{formatPower(sites.reduce((sum, { site }) => sum + site.power_limit_w, 0))} configured</span>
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
            {chartSites.map(({ site, powerW, index }) => (
              <div className="bar-slot" key={site.id} title={`${site.name}: ${formatPower(powerW)}`}>
                <div className="bar-well">
                  <span style={{ height: `${Math.abs(powerW) / peakMagnitude * 100}%` }} />
                </div>
                <small>{index + 1}</small>
              </div>
            ))}
          </div>
          <p className="sr-only" id="load-chart-values">
            {chartSites.map(({ site, powerW }) => `${site.name}: ${formatPower(powerW)}.`).join(" ")}
          </p>
          <p className="chart-scale">Site numbers match the list below. Bar height shows power magnitude.</p>
          <p className="data-note">Sums include only the latest available connector samples, which may be from different times.</p>
        </>
      ) : (
        <p className="panel-note">{sites === null ? "Load a tenant snapshot to see reported power." : "No matching site telemetry is available."}</p>
      )}
    </article>
  );
}

function SitesPanel({ sites, onOpen, headingRef }: {
  sites: SiteLoad[] | null;
  onOpen?: () => void;
  headingRef?: Ref<HTMLHeadingElement>;
}) {
  const shown = onOpen ? sites?.slice(0, previewSiteCount) : sites;

  return (
    <section className="panel sites-panel">
      <div className="panel-heading">
        <div>
          <p className="eyebrow">Configured limits and reported power</p>
          <h2 ref={headingRef} tabIndex={headingRef ? -1 : undefined}>{onOpen ? "Site load and limits" : "Sites"}</h2>
        </div>
        {onOpen ? <button className="text-button" disabled={!sites?.length} onClick={onOpen} type="button">Open all sites</button> : null}
      </div>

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
                  <div aria-hidden="true" className="capacity-track">
                    <span style={{ width: `${Math.min(100, Math.max(0, share))}%` }} />
                  </div>
                ) : <span className="track-note">No load ratio available</span>}
                <div className="site-stat">
                  <strong>{powerW === null ? "No reading" : `${formatPower(powerW)} reported`}</strong>
                  <span>{formatPower(site.power_limit_w)} configured{share === null ? "" : ` / ${numbers.format(share)}% of limit`}</span>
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

function ChargersPanel({ data, headingRef }: { data: DashboardData; headingRef: Ref<HTMLHeadingElement> }) {
  const siteNames = new Map(data.sites.map(({ id, name }) => [id, name]));

  return (
    <section className="panel sites-panel">
      <div className="panel-heading">
        <div>
          <p className="eyebrow">Inventory and latest connector samples</p>
          <h2 ref={headingRef} tabIndex={-1}>Chargers</h2>
        </div>
      </div>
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

function TariffsPanel({ tariffs, preview = false }: {
  tariffs: DashboardData["tariffs"] | null;
  preview?: boolean;
}) {
  const shown = preview ? tariffs?.slice(0, 4) : tariffs;

  return (
    <article className="panel">
      <div className="panel-heading">
        <div>
          <p className="eyebrow">Billing configuration</p>
          <h2>Tariffs</h2>
        </div>
      </div>
      {shown?.length ? (
        <div className="tariff-list">
          {shown.map((tariff) => (
            <div key={tariff.id}>
              <span aria-hidden="true" className="tariff-code">{tariff.currency}</span>
              <p>
                <strong>{tariff.name}</strong>
                <small>{tariff.currency} minor units: {numbers.format(tariff.energy_minor_per_kwh)} / kWh, {numbers.format(tariff.session_fee_minor)} / session</small>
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
  const [tenantInput, setTenantInput] = useState("");
  const [state, setState] = useState<SnapshotState>({ status: "idle" });
  const [view, setView] = useState<View>("Overview");
  const tokenInput = useRef<HTMLInputElement>(null);
  const activeRequest = useRef<AbortController | null>(null);
  const detailHeading = useRef<HTMLHeadingElement>(null);

  useEffect(() => () => {
    activeRequest.current?.abort();
    activeRequest.current = null;
  }, []);
  useEffect(() => {
    if (view !== "Overview") detailHeading.current?.focus();
  }, [view]);

  const tenantId = parseTenantId(tenantInput);
  const data = state.status === "ready" && state.data.tenantId === tenantId ? state.data : null;
  const sites = data ? summarizeSites(data) : null;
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
    setState({ status: "idle" });
    setView("Overview");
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

    const request = new AbortController();
    activeRequest.current = request;
    setState({ status: "loading" });
    void loadDashboard(tenantId, token, request.signal).then((snapshot) => {
      if (activeRequest.current !== request) return;
      activeRequest.current = null;
      setState({ status: "ready", data: snapshot });
    }, (error: unknown) => {
      if (activeRequest.current !== request) return;
      activeRequest.current = null;
      request.abort();

      let message = "Could not load a tenant snapshot. Check the API connection and try again.";
      if (error instanceof DashboardHttpError) {
        if (error.status === 401) message = "Authentication failed (401). Paste a valid, unexpired bearer token and try again.";
        else if (error.status === 403) message = "Access denied (403). The token is not authorized for this tenant.";
        else message = `Could not load a tenant snapshot (HTTP ${error.status}).`;
      }
      setState({ status: "error", message });
    });
  }

  return (
    <div className="console-shell">
      <aside className="sidebar">
        <div className="brand-block">
          <span className="brand-mark" aria-hidden="true">
            H
          </span>
          <div>
            <strong>H.E.R.B.I.E.</strong>
            <span>Network control</span>
          </div>
        </div>

        <nav aria-label="Primary navigation">
          {navigation.map((item, index) => (
            <button
              aria-current={item === view ? "page" : undefined}
              className={item === view ? "nav-item active" : "nav-item"}
              disabled={item !== "Overview" && item !== "Scaling & MapReduce" && !data}
              key={item}
              onClick={() => setView(item)}
              type="button"
            >
              <span aria-hidden="true">{String(index + 1).padStart(2, "0")}</span>
              {item}
            </button>
          ))}
        </nav>

        <div className="sidebar-foot">
          <span className={data ? "pulse-dot snapshot-loaded" : "pulse-dot"} aria-hidden="true" />
          <div>
            <strong>{data ? "Tenant snapshot loaded" : "No tenant snapshot"}</strong>
            <span>API workspace</span>
          </div>
        </div>
      </aside>

      <main>
        <header className="topbar">
          <div>
            <p className="eyebrow">Operator workspace / Tenant dashboard</p>
            <h1>Charging operations</h1>
          </div>
          <div className="topbar-actions">
            <span className="snapshot-badge">{data ? "API snapshot" : "Tenant access"}</span>
            <a
              className="outline-button"
              href="https://github.com/muhammadali182-q/herbie/blob/main/docs/product/traceability.md"
            >
              View evidence
            </a>
          </div>
        </header>

        <form aria-labelledby="tenant-access" autoComplete="off" className="panel access-panel" onSubmit={handleSubmit} style={view === "Scaling & MapReduce" ? { display: "none" } : undefined}>
          <h2 id="tenant-access">Load a tenant snapshot</h2>
          <p className="panel-note" id="token-hint">Paste a short-lived bearer token. It is cleared from the form when sent and is not saved.</p>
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
              <button className="outline-button" type="submit">Load snapshot</button>
              <button className="text-button" onClick={() => {
                clearSnapshot();
                setTenantInput("");
                if (tokenInput.current) tokenInput.current.value = "";
              }} type="button">Clear workspace</button>
            </div>
          </div>
          <p className="access-feedback" role="status">
            {state.status === "loading" ? "Loading tenant snapshot..." : data ? `Loaded snapshot for tenant ${data.tenantId}.` : "No snapshot loaded."}
          </p>
          {state.status === "error" ? <p className="access-error" role="alert">{state.message}</p> : null}
        </form>

        {view === "Scaling & MapReduce" ? (
          <iframe
            src="http://127.0.0.1:8050"
            style={{ width: "100%", height: "80vh", border: 0 }}
            title="Scaling and MapReduce results"
          />
        ) : view === "Overview" ? (
          <>
            <section className="grid-summary" aria-label="Tenant fleet summary">
              {metrics.map(({ label, value, detail }) => (
                <article className="metric-card" key={label}>
                  <span>{label}</span>
                  <div><strong>{value === undefined ? "-" : numbers.format(value)}</strong></div>
                  <p>{detail}</p>
                </article>
              ))}
            </section>
            <div className="operations-grid">
              <LoadPanel sites={sites} />
              <TariffsPanel preview tariffs={data?.tariffs ?? null} />
            </div>
            <SitesPanel sites={sites} onOpen={() => setView("Sites")} />
          </>
        ) : view === "Sites" ? (
          <SitesPanel headingRef={detailHeading} sites={sites} />
        ) : view === "Chargers" && data ? (
          <ChargersPanel data={data} headingRef={detailHeading} />
        ) : view === "Sessions" && data ? (
          <SessionsPanels data={data} headingRef={detailHeading} />
        ) : view === "Billing" && data ? (
          <div className="workflow-stack">
            <BillingPanels data={data} headingRef={detailHeading} />
            <TariffsPanel tariffs={data.tariffs} />
          </div>
        ) : null}

        <footer>
          <span>H.E.R.B.I.E. / SE 315 Cloud Computing</span>
          <span>Read-only tenant snapshot. Load another snapshot to refresh.</span>
        </footer>
      </main>
    </div>
  );
}

export default App;
