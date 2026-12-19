import { useState } from "react";
import type { FormEvent, Ref } from "react";

import { formatCurrency } from "./dashboard";
import type { DashboardData } from "./dashboard";

const integers = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });
const numbers = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });

type DriverPanelProps = {
  data: DashboardData;
  headingRef: Ref<HTMLHeadingElement>;
  tab: "Charge" | "Receipts";
  busy: boolean;
  onStartSession: (payload: {
    charger_id: string;
    connector_id: number;
    weight: number;
    tariff_id: string | null;
  }) => Promise<void>;
  onStopSession: (sessionId: string) => Promise<void>;
  onFinalizeCharge: (sessionId: string) => Promise<void>;
};

export function DriverPanel({
  data,
  headingRef,
  tab,
  busy,
  onStartSession,
  onStopSession,
  onFinalizeCharge,
}: DriverPanelProps) {
  const siteNames = new Map(data.sites.map(({ id, name }) => [id, name]));
  const chargerNames = new Map(data.chargers.map(({ id, name }) => [id, name]));
  const allocationsByKey = new Map(
    data.allocations.map((allocation) => [`${allocation.charger_id}:${allocation.connector_id}`, allocation]),
  );
  const chargesBySession = new Map(data.charges.map((charge) => [charge.session_id, charge]));

  const activeSessions = data.sessions.filter((session) => session.state === "active");
  const stoppedSessions = data.sessions.filter((session) => session.state === "stopped");
  const occupiedKeys = new Set(activeSessions.map((session) => `${session.charger_id}:${session.connector_id}`));

  const [selectedSiteId, setSelectedSiteId] = useState(data.sites[0]?.id ?? "");
  const activeSiteId = data.sites.some((s) => s.id === selectedSiteId) ? selectedSiteId : (data.sites[0]?.id ?? "");

  const siteConnectors = data.chargers
    .filter((charger) => !activeSiteId || charger.site_id === activeSiteId)
    .flatMap((charger) =>
      charger.connectors.map((connector) => {
        const key = `${charger.id}:${connector.id}`;
        const reading = data.latest.get(charger.id)?.get(connector.id);
        const isOccupied = occupiedKeys.has(key);
        const isFaulted = reading?.payload.status === "faulted";
        const statusLabel = isOccupied ? "In use" : isFaulted ? "Faulted" : "Available";
        return {
          key,
          chargerId: charger.id,
          chargerName: charger.name,
          siteName: siteNames.get(charger.site_id) ?? "Unknown site",
          connectorId: connector.id,
          limitW: connector.power_limit_w,
          reading,
          disabled: isOccupied || isFaulted,
          statusLabel,
        };
      }),
    );

  const firstAvailable = siteConnectors.find((item) => !item.disabled);
  const [selectedConnector, setSelectedConnector] = useState(firstAvailable?.key ?? "");
  const [selectedTariff, setSelectedTariff] = useState(data.tariffs[0]?.id ?? "");

  const activeChoice = siteConnectors.find((item) => item.key === selectedConnector && !item.disabled) ?? firstAvailable;
  const activeKey = activeChoice?.key ?? "";
  const activeTariff = data.tariffs.some((t) => t.id === selectedTariff) ? selectedTariff : (data.tariffs[0]?.id ?? "");

  function handleStart(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!activeChoice) return;
    void onStartSession({
      charger_id: activeChoice.chargerId,
      connector_id: activeChoice.connectorId,
      weight: 1,
      tariff_id: activeTariff || null,
    });
  }

  if (tab === "Receipts") {
    return (
      <div className="workflow-stack">
        <section aria-labelledby="driver-receipts-heading" className="panel">
          <div className="panel-heading">
            <h2 id="driver-receipts-heading" ref={headingRef} tabIndex={-1}>Charging receipts</h2>
          </div>
          {stoppedSessions.length ? (
            <ul className="workflow-list" role="list">
              {stoppedSessions.map((session) => {
                const receipt = chargesBySession.get(session.id);
                return (
                  <li key={session.id}>
                    <div className="action-row">
                      <strong>{chargerNames.get(session.charger_id) ?? session.charger_id} / Connector {session.connector_id}</strong>
                      {!receipt && session.tariff_id ? (
                        <button
                          className="primary-button"
                          disabled={busy}
                          onClick={() => void onFinalizeCharge(session.id)}
                          type="button"
                        >
                          Get receipt
                        </button>
                      ) : null}
                    </div>
                    {receipt ? (
                      <dl className="workflow-fields">
                        <div><dt>Total paid</dt><dd>{formatCurrency(receipt.total_minor, receipt.currency)}</dd></div>
                        <div><dt>Energy delivered</dt><dd>{numbers.format(receipt.energy_wh / 1000)} kWh</dd></div>
                        <div><dt>Energy charge</dt><dd>{formatCurrency(receipt.energy_minor, receipt.currency)}</dd></div>
                        <div><dt>Session fee</dt><dd>{formatCurrency(receipt.session_fee_minor, receipt.currency)}</dd></div>
                      </dl>
                    ) : <p className="panel-note">Receipt pending finalization.</p>}
                  </li>
                );
              })}
            </ul>
          ) : <p className="panel-note">No completed sessions yet.</p>}
        </section>
      </div>
    );
  }

  return (
    <div className="workflow-stack">
      <section aria-labelledby="driver-heading" className="panel">
        <div className="panel-heading">
          <h2 id="driver-heading" ref={headingRef} tabIndex={-1}>Driver</h2>
        </div>
        {data.sites.length > 0 ? (
          <form className="kiosk-steps action-grid" onSubmit={handleStart}>
            <div className="kiosk-step">
              <span className="kiosk-step-label">
                <span className="kiosk-step-num">1</span>
                Select location
              </span>
              <select
                aria-label="Select location"
                onChange={(event) => {
                  setSelectedSiteId(event.currentTarget.value);
                  setSelectedConnector("");
                }}
                value={activeSiteId}
              >
                {data.sites.map((site) => (
                  <option key={site.id} value={site.id}>{site.name}</option>
                ))}
              </select>
            </div>

            {activeSiteId ? (
              <div className="kiosk-step">
                <span className="kiosk-step-label">
                  <span className="kiosk-step-num">2</span>
                  Select available charger
                </span>
                <select
                  aria-label="Available charger"
                  onChange={(event) => setSelectedConnector(event.currentTarget.value)}
                  value={activeKey}
                >
                  {!activeChoice ? <option value="">No available connectors at this site</option> : null}
                  {siteConnectors.map((item) => (
                    <option disabled={item.disabled} key={item.key} value={item.key}>
                      {item.chargerName} #{item.connectorId} ({item.statusLabel})
                    </option>
                  ))}
                </select>
              </div>
            ) : null}

            {activeChoice ? (
              <div className="kiosk-step">
                <span className="kiosk-step-label">
                  <span className="kiosk-step-num">3</span>
                  Confirm pricing tariff
                </span>
                <select
                  aria-label="Pricing tariff"
                  onChange={(event) => setSelectedTariff(event.currentTarget.value)}
                  value={activeTariff}
                >
                  <option value="">No tariff</option>
                  {data.tariffs.map((tariff) => (
                    <option key={tariff.id} value={tariff.id}>
                      {tariff.name} ({formatCurrency(tariff.energy_minor_per_kwh, tariff.currency)}/kWh + {formatCurrency(tariff.session_fee_minor, tariff.currency)} fee)
                    </option>
                  ))}
                </select>
              </div>
            ) : null}

            <div className="action-submit">
              <button className="primary-button" disabled={busy || !activeChoice} type="submit">Start charging</button>
            </div>
          </form>
        ) : <p className="panel-note">No charging locations are available for this operator yet.</p>}
      </section>

      <section aria-labelledby="driver-active-heading" className="panel">
        <div className="panel-heading">
          <h2 id="driver-active-heading">Active driver sessions</h2>
        </div>
        {activeSessions.length ? (
          <ul className="workflow-list" role="list">
            {activeSessions.map((session) => {
              const alloc = allocationsByKey.get(`${session.charger_id}:${session.connector_id}`);
              const reading = data.latest.get(session.charger_id)?.get(session.connector_id);
              return (
                <li key={session.id}>
                  <div className="action-row">
                    <strong>{chargerNames.get(session.charger_id) ?? session.charger_id} / Connector {session.connector_id}</strong>
                    <button
                      className="outline-button"
                      disabled={busy}
                      onClick={() => void onStopSession(session.id)}
                      type="button"
                    >
                      Stop charging
                    </button>
                  </div>
                  <dl className="workflow-fields">
                    <div><dt>Site</dt><dd>{siteNames.get(session.site_id) ?? session.site_id}</dd></div>
                    <div><dt>Allocated power</dt><dd>{alloc ? `${numbers.format(alloc.target_w / 1000)} kW` : "-"}</dd></div>
                    <div><dt>Live meter power</dt><dd>{reading ? `${numbers.format(reading.payload.power_w / 1000)} kW` : "No reading"}</dd></div>
                    <div><dt>Meter energy</dt><dd>{reading ? `${integers.format(reading.payload.cumulative_energy_wh)} Wh` : "-"}</dd></div>
                  </dl>
                </li>
              );
            })}
          </ul>
        ) : <p className="panel-note">No active charging sessions. Complete steps 1–3 above to begin.</p>}
      </section>
    </div>
  );
}
