import { useState } from "react";
import type { FormEvent, Ref } from "react";

import { formatCurrency } from "./dashboard";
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

  const activeSessions = data.sessions.filter((session) => session.state === "active");
  const stoppedSessions = data.sessions.filter((session) => session.state === "stopped");
  const occupiedKeys = new Set(activeSessions.map((session) => `${session.charger_id}:${session.connector_id}`));

  const connectors = data.chargers.flatMap((charger) =>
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

  const firstAvailable = connectors.find((item) => !item.disabled);
  const [selectedConnector, setSelectedConnector] = useState(firstAvailable?.key ?? "");
  const [selectedTariff, setSelectedTariff] = useState(data.tariffs[0]?.id ?? "");

  const activeChoice = connectors.find((item) => item.key === selectedConnector && !item.disabled) ?? firstAvailable;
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

  return (
    <div className="workflow-stack">
      <section aria-labelledby="driver-heading" className="panel">
        <div className="panel-heading">
          <div>
            <p className="eyebrow">EV driver kiosk</p>
            <h2 id="driver-heading" ref={headingRef} tabIndex={-1}>Driver</h2>
          </div>
        </div>
        {connectors.length > 0 ? (
          <form className="action-form" onSubmit={handleStart}>
            <div className="action-grid">
              <label>
                Available charger
                <select onChange={(event) => setSelectedConnector(event.currentTarget.value)} value={activeKey}>
                  {!activeChoice ? <option value="">No available connectors</option> : null}
                  {connectors.map((item) => (
                    <option disabled={item.disabled} key={item.key} value={item.key}>
                      {item.siteName} — {item.chargerName} #{item.connectorId} ({item.statusLabel})
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Pricing tariff
                <select onChange={(event) => setSelectedTariff(event.currentTarget.value)} value={activeTariff}>
                  <option value="">No tariff</option>
                  {data.tariffs.map((tariff) => (
                    <option key={tariff.id} value={tariff.id}>
                      {tariff.name} ({formatCurrency(tariff.energy_minor_per_kwh, tariff.currency)}/kWh + {formatCurrency(tariff.session_fee_minor, tariff.currency)} fee)
                    </option>
                  ))}
                </select>
              </label>
              <div className="action-submit">
                <button className="outline-button" disabled={busy || !activeChoice} type="submit">Start charging</button>
              </div>
            </div>
          </form>
        ) : <p className="panel-note">No chargers are registered for this operator yet.</p>}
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
                    <div><dt>Allocated power</dt><dd>{alloc ? `${numbers.format(alloc.target_w / 1000)} kW` : "-"}</dd></div>
                    <div><dt>Live meter power</dt><dd>{reading ? `${numbers.format(reading.payload.power_w / 1000)} kW` : "No reading"}</dd></div>
                    <div><dt>Meter energy</dt><dd>{reading ? `${integers.format(reading.payload.cumulative_energy_wh)} Wh` : "-"}</dd></div>
                  </dl>
                </li>
              );
            })}
          </ul>
        ) : <p className="panel-note">No active charging sessions. Choose an available charger above to begin.</p>}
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
