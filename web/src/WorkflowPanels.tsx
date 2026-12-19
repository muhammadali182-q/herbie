import { useState } from "react";
import type { FormEvent, Ref } from "react";

import { formatCurrency } from "./dashboard";
import type { DashboardData } from "./dashboard";

const integers = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });
const timestamps = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "medium", timeZone: "UTC" });

type PanelProps = { data: DashboardData; headingRef: Ref<HTMLHeadingElement> };
type BillingPanelProps = PanelProps & {
  busy?: boolean;
  onFinalizeCharge?: (sessionId: string) => Promise<void>;
  onFinalizeInvoice?: (periodStart: string, periodEnd: string) => Promise<void>;
};

function Timestamp({ value }: { value: string }) {
  return <time dateTime={value}>{timestamps.format(Date.parse(value))} UTC</time>;
}

function money(amount: number, currency: string) {
  return formatCurrency(amount, currency);
}

export function SessionsPanels({ data, headingRef }: PanelProps) {
  const siteNames = new Map(data.sites.map(({ id, name }) => [id, name]));
  const chargerNames = new Map(data.chargers.map(({ id, name }) => [id, name]));
  const tariffNames = new Map(data.tariffs.map(({ id, name }) => [id, name]));

  return (
    <div className="workflow-stack">
      <section aria-labelledby="sessions-heading" className="panel">
        <div className="panel-heading">
          <h2 id="sessions-heading" ref={headingRef} tabIndex={-1}>Sessions</h2>
        </div>
        {(["active", "stopped"] as const).map((state) => {
          const sessions = data.sessions.filter((session) => session.state === state);
          return (
            <section aria-labelledby={`${state}-sessions`} className="workflow-group" key={state}>
              <div className="group-header">
                <h3 id={`${state}-sessions`}>{state === "active" ? "Active sessions" : "Stopped sessions"}</h3>
                <span className="group-count">{sessions.length}</span>
              </div>
              {sessions.length ? (
                <ul className="workflow-list session-list" role="list">
                  {sessions.map((session) => {
                    const tariffLabel = session.tariff_id === null
                      ? "No tariff"
                      : `${tariffNames.get(session.tariff_id) ?? session.tariff_id.slice(0, 8)} · v${session.tariff_version}`;
                    return (
                      <li className="session-card" key={session.id}>
                        <div className="session-card-head">
                          <span className={state === "active" ? "status-pill status-active" : "status-pill status-stopped"}>
                            {state}
                          </span>
                          <strong className="session-id">Session {session.id}</strong>
                        </div>
                        <dl className="workflow-fields">
                          <div><dt>Site</dt><dd>{siteNames.get(session.site_id) ?? session.site_id}</dd></div>
                          <div><dt>Charger</dt><dd>{chargerNames.get(session.charger_id) ?? session.charger_id} / Connector {session.connector_id}</dd></div>
                          <div><dt>Started</dt><dd><Timestamp value={session.started_at} /></dd></div>
                          {session.stopped_at !== null ? <div><dt>Stopped</dt><dd><Timestamp value={session.stopped_at} /></dd></div> : null}
                          <div><dt>Allocation weight</dt><dd>{integers.format(session.weight)}</dd></div>
                          <div><dt>Tariff</dt><dd>{tariffLabel}</dd></div>
                        </dl>
                      </li>
                    );
                  })}
                </ul>
              ) : <p className="panel-note">No {state} sessions for this tenant.</p>}
            </section>
          );
        })}
      </section>

      <section aria-labelledby="allocations-heading" className="panel">
        <div className="panel-heading">
          <h2 id="allocations-heading">Power allocations</h2>
        </div>
        {data.allocations.length ? (
          <>
            <p className="panel-note">Confirmed power is the last setpoint acknowledged by the charger, not live metered power.</p>
            <ul className="workflow-list" role="list">
              {data.allocations.map((allocation) => (
                <li key={`${allocation.charger_id}:${allocation.connector_id}`}>
                  <strong>{chargerNames.get(allocation.charger_id) ?? allocation.charger_id} / Connector {allocation.connector_id}</strong>
                  <dl className="workflow-fields">
                    <div><dt>Site</dt><dd>{siteNames.get(allocation.site_id) ?? allocation.site_id}</dd></div>
                    <div>
                      <dt>Target power</dt>
                      <dd>{allocation.version === 0 ? "No target issued" : `${integers.format(allocation.target_w)} W`}</dd>
                    </div>
                    <div>
                      <dt>Confirmed power (ACK)</dt>
                      <dd>{allocation.applied_version === 0 ? "Not confirmed yet" : `${integers.format(allocation.applied_w)} W`}</dd>
                    </div>
                    <div>
                      <dt>Command status</dt>
                      <dd>{allocation.version === 0 ? "Never commanded" : allocation.applied_version === allocation.version
                        ? "Confirmed by charger" : "Pending charger ACK"}</dd>
                    </div>
                  </dl>
                </li>
              ))}
            </ul>
          </>
        ) : <p className="panel-note">No connector allocations are available for this tenant.</p>}
      </section>
    </div>
  );
}

export function BillingPanels({ data, headingRef, busy = false, onFinalizeCharge, onFinalizeInvoice }: BillingPanelProps) {
  const { usage, charges, invoices, sessions } = data;
  const chargedIds = new Set(charges.map((charge) => charge.session_id));
  const unbilledStopped = sessions.filter(
    (session) => session.state === "stopped" && session.tariff_id !== null && !chargedIds.has(session.id),
  );
  const [periodStart, setPeriodStart] = useState("");
  const [periodEnd, setPeriodEnd] = useState("");

  function handleInvoiceSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!onFinalizeInvoice || !periodStart || !periodEnd) return;
    void onFinalizeInvoice(new Date(periodStart).toISOString(), new Date(periodEnd).toISOString());
  }

  return (
    <>
      <section aria-labelledby="billing-heading" className="panel">
        <div className="panel-heading">
          <h2 id="billing-heading" ref={headingRef} tabIndex={-1}>Billing</h2>
        </div>
        <dl className="workflow-fields">
          {usage.period_start !== null && usage.period_end !== null ? (
            <>
              <div><dt>Period start</dt><dd><Timestamp value={usage.period_start} /></dd></div>
              <div><dt>Period end (exclusive)</dt><dd><Timestamp value={usage.period_end} /></dd></div>
            </>
          ) : <div><dt>Usage period</dt><dd>All recorded session events</dd></div>}
          <div><dt>Session starts</dt><dd>{integers.format(usage.starts)}</dd></div>
          <div><dt>Completed sessions</dt><dd>{integers.format(usage.completed_sessions)}</dd></div>
        </dl>
        {usage.starts === 0 && usage.completed_sessions === 0 ? <p className="panel-note">No session events have been recorded for this period.</p> : null}
      </section>

      <section aria-labelledby="charges-heading" className="panel">
        <div className="panel-heading">
          <h2 id="charges-heading">Finalized session charges</h2>
        </div>
        {onFinalizeCharge && unbilledStopped.length > 0 ? (
          <div className="action-bar">
            <p className="eyebrow">Ready to finalize</p>
            <ul className="workflow-list" role="list">
              {unbilledStopped.map((session) => (
                <li className="action-row" key={session.id}>
                  <span>Session {session.id}</span>
                  <button
                    className="outline-button"
                    disabled={busy}
                    onClick={() => void onFinalizeCharge(session.id)}
                    type="button"
                  >
                    Finalize charge
                  </button>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {charges.length ? (
          <ul className="workflow-list" role="list">
            {charges.map((charge) => (
              <li key={charge.session_id}>
                <strong>Session {charge.session_id}</strong>
                <dl className="workflow-fields">
                  <div><dt>Total charge</dt><dd>{money(charge.total_minor, charge.currency)}</dd></div>
                  <div><dt>Metered energy</dt><dd>{integers.format(charge.energy_wh)} Wh</dd></div>
                  <div><dt>Energy charge</dt><dd>{money(charge.energy_minor, charge.currency)}</dd></div>
                  <div><dt>Session fee</dt><dd>{money(charge.session_fee_minor, charge.currency)}</dd></div>
                  <div><dt>Energy rate</dt><dd>{money(charge.energy_minor_per_kwh, charge.currency)} / kWh</dd></div>
                  <div><dt>Tariff</dt><dd>{data.tariffs.find((t) => t.id === charge.tariff_id)?.name ?? charge.tariff_id.slice(0, 8)} · v{charge.tariff_version}</dd></div>
                  <div><dt>Charged at</dt><dd><Timestamp value={charge.charged_at} /></dd></div>
                </dl>
              </li>
            ))}
          </ul>
        ) : <p className="panel-note">No session charges have been finalized for this tenant.</p>}
      </section>

      <section aria-labelledby="invoices-heading" className="panel">
        <div className="panel-heading">
          <h2 id="invoices-heading">Platform invoices</h2>
        </div>
        {onFinalizeInvoice ? (
          <form className="action-form" onSubmit={handleInvoiceSubmit}>
            <div className="action-grid">
              <label>
                Period start (UTC)
                <input
                  onChange={(event) => setPeriodStart(event.currentTarget.value)}
                  required
                  type="datetime-local"
                  value={periodStart}
                />
              </label>
              <label>
                Period end (UTC)
                <input
                  onChange={(event) => setPeriodEnd(event.currentTarget.value)}
                  required
                  type="datetime-local"
                  value={periodEnd}
                />
              </label>
              <div className="action-submit">
                <button className="primary-button" disabled={busy} type="submit">Generate invoice</button>
              </div>
            </div>
          </form>
        ) : null}
        {invoices.length ? (
          <ul className="workflow-list" role="list">
            {invoices.map((invoice) => (
              <li key={invoice.id}>
                <strong>Invoice {invoice.id}</strong>
                <dl className="workflow-fields">
                  <div><dt>Total invoice</dt><dd>{money(invoice.total_minor, invoice.currency)}</dd></div>
                  <div><dt>Period start</dt><dd><Timestamp value={invoice.period_start} /></dd></div>
                  <div><dt>Period end (exclusive)</dt><dd><Timestamp value={invoice.period_end} /></dd></div>
                  <div><dt>Session starts</dt><dd>{integers.format(invoice.starts)}</dd></div>
                  <div><dt>Completed sessions</dt><dd>{integers.format(invoice.completed_sessions)}</dd></div>
                  <div><dt>Rate per completed session</dt><dd>{money(invoice.rate_minor_per_completed_session, invoice.currency)}</dd></div>
                  <div><dt>Created at</dt><dd><Timestamp value={invoice.created_at} /></dd></div>
                </dl>
              </li>
            ))}
          </ul>
        ) : <p className="panel-note">No platform invoices have been finalized for this tenant.</p>}
      </section>
    </>
  );
}
