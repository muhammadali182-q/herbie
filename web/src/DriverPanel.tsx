import { useState } from "react";
import type { FormEvent, Ref } from "react";

import type { DashboardData } from "./dashboard";

const integers = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });
const numbers = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });

type DriverPanelProps = {
  data: DashboardData;
  headingRef: Ref<HTMLHeadingElement>;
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

  const connectors = data.chargers.flatMap((charger) =>
    charger.connectors.map((connector) => ({
      key: `${charger.id}:${connector.id}`,
      chargerId: charger.id,
      chargerName: charger.name,
      siteName: siteNames.get(charger.site_id) ?? "Unknown site",
      connectorId: connector.id,
      limitW: connector.power_limit_w,
      reading: data.latest.get(charger.id)?.get(connector.id),
    })),
  );

  const [selectedConnector, setSelectedConnector] = useState(connectors[0]?.key ?? "");
  const [selectedTariff, setSelectedTariff] = useState(data.tariffs[0]?.id ?? "");
  const activeKey = connectors.some((c) => c.key === selectedConnector) ? selectedConnector : (connectors[0]?.key ?? "");
  const activeTariff = data.tariffs.some((t) => t.id === selectedTariff) ? selectedTariff : (data.tariffs[0]?.id ?? "");

  const activeSessions = data.sessions.filter((session) => session.state === "active");
  const stoppedSessions = data.sessions.filter((session) => session.state === "stopped");

  function handleStart(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const chosen = connectors.find((c) => c.key === activeKey);
    if (!chosen) return;
    void onStartSession({
      charger_id: chosen.chargerId,
      connector_id: chosen.connectorId,
      weight: 1,
      tariff_id: activeTariff || null,
    });
  }

  return (
    <div className="workflow-stack">
      <section aria-labelledby="driver-heading" className="panel">
        <div className="panel-heading">
          <div>
            <p className="eyebrow">EV driver charging simulator</p>
            <h2 id="driver-heading" ref={headingRef} tabIndex={-1}>Driver</h2>
          </div>
        </div>
        {connectors.length > 0 ? (
          <form className="action-form" onSubmit={handleStart}>
            <div className="action-grid">
              <label>
                Charger &amp; connector
                <select onChange={(event) => setSelectedConnector(event.currentTarget.value)} value={activeKey}>
                  {connectors.map((item) => (
                    <option key={item.key} value={item.key}>
                      {item.siteName} — {item.chargerName} #{item.connectorId} ({item.reading?.payload.status ?? "no reading"})
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Tariff
                <select onChange={(event) => setSelectedTariff(event.currentTarget.value)} value={activeTariff}>
                  <option value="">No tariff</option>
                  {data.tariffs.map((tariff) => (
                    <option key={tariff.id} value={tariff.id}>
                      {tariff.name} ({tariff.currency} {tariff.energy_minor_per_kwh}/kWh)
                    </option>
                  ))}
                </select>
              </label>
              <div className="action-submit">
                <button className="outline-button" disabled={busy} type="submit">Start charging</button>
              </div>
            </div>
          </form>
        ) : <p className="panel-note">No connectors are registered for this operator yet.</p>}
      </section>

      <section aria-labelledby="driver-active-heading" className="panel">
        <div className="panel-heading">
          <div>
            <p className="eyebrow">Live charging</p>
            <h2 id="driver-active-heading">Active driver sessions</h2>
          </div>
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
                    <div><dt>Allocated target</dt><dd>{alloc ? `${numbers.format(alloc.target_w / 1000)} kW` : "-"}</dd></div>
                    <div><dt>Measured power</dt><dd>{reading ? `${numbers.format(reading.payload.power_w / 1000)} kW` : "No reading"}</dd></div>
                    <div><dt>Meter energy</dt><dd>{reading ? `${integers.format(reading.payload.cumulative_energy_wh)} Wh` : "-"}</dd></div>
                  </dl>
                </li>
              );
            })}
          </ul>
        ) : <p className="panel-note">No active charging sessions. Select a connector above to start charging.</p>}
      </section>

      <section aria-labelledby="driver-receipts-heading" className="panel">
        <div className="panel-heading">
          <div>
            <p className="eyebrow">Completed sessions</p>
            <h2 id="driver-receipts-heading">Charging receipts</h2>
          </div>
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
                        className="outline-button"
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
                      <div><dt>Total paid</dt><dd>{receipt.currency} {integers.format(receipt.total_minor)} minor units</dd></div>
                      <div><dt>Energy delivered</dt><dd>{integers.format(receipt.energy_wh)} Wh</dd></div>
                      <div><dt>Energy charge</dt><dd>{receipt.currency} {integers.format(receipt.energy_minor)} minor units</dd></div>
                      <div><dt>Session fee</dt><dd>{receipt.currency} {integers.format(receipt.session_fee_minor)} minor units</dd></div>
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
