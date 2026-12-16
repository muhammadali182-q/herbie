type Site = {
  id: string;
  name: string;
  power_limit_w: number;
  maintenance_start: string | null;
  maintenance_end: string | null;
  offline_alert_after_s: number | null;
};

type Connector = { id: number; power_limit_w: number };

type Charger = {
  id: string;
  site_id: string;
  name: string;
  power_limit_w: number;
  connectors: Connector[];
};

type Tariff = {
  id: string;
  name: string;
  currency: string;
  energy_minor_per_kwh: number;
  session_fee_minor: number;
  version: number;
};

type TelemetryEvent = {
  tenant_id: string;
  charger_id: string;
  connector_id: number;
  occurred_at: string;
  payload: { status: string; power_w: number; cumulative_energy_wh: number };
};

type Session = {
  id: string;
  site_id: string;
  charger_id: string;
  connector_id: number;
  state: "active" | "stopped";
  weight: number;
  started_at: string;
  stopped_at: string | null;
  tariff_id: string | null;
  tariff_version: number | null;
};

type Allocation = {
  site_id: string;
  charger_id: string;
  connector_id: number;
  target_w: number;
  applied_w: number;
  version: number;
  applied_version: number;
};

type Usage = {
  period_start: string | null;
  period_end: string | null;
  starts: number;
  completed_sessions: number;
};

type SessionCharge = {
  session_id: string;
  tariff_id: string;
  tariff_version: number;
  currency: string;
  energy_wh: number;
  energy_minor_per_kwh: number;
  energy_minor: number;
  session_fee_minor: number;
  total_minor: number;
  charged_at: string;
};

type Invoice = {
  id: string;
  period_start: string;
  period_end: string;
  starts: number;
  completed_sessions: number;
  currency: string;
  rate_minor_per_completed_session: number;
  total_minor: number;
  created_at: string;
};

export type DashboardData = {
  tenantId: string;
  sites: Site[];
  chargers: Charger[];
  tariffs: Tariff[];
  latest: ReadonlyMap<string, ReadonlyMap<number, TelemetryEvent>>;
  sessions: Session[];
  allocations: Allocation[];
  usage: Usage;
  charges: SessionCharge[];
  invoices: Invoice[];
};

export class DashboardHttpError extends Error {
  constructor(readonly status: number) {
    super(`Dashboard request failed (HTTP ${status}).`);
  }
}

export function parseTenantId(value: string) {
  const id = value.trim().toLowerCase();
  return /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(id) ? id : null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function isNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isNonNegativeInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isConnectorId(value: unknown): value is number {
  return isNonNegativeInteger(value) && value >= 1 && value <= 64;
}

function isTimestamp(value: unknown): value is string {
  return typeof value === "string" && Number.isFinite(Date.parse(value));
}

function isCurrency(value: unknown): value is string {
  return typeof value === "string" && /^[A-Z]{3}$/.test(value);
}

function isSite(value: unknown): value is Site {
  return isRecord(value) && typeof value.id === "string" && typeof value.name === "string" &&
    isNumber(value.power_limit_w) && (value.maintenance_start === null || typeof value.maintenance_start === "string") &&
    (value.maintenance_end === null || typeof value.maintenance_end === "string") &&
    (value.offline_alert_after_s === null || isNumber(value.offline_alert_after_s));
}

function isCharger(value: unknown): value is Charger {
  return isRecord(value) && typeof value.id === "string" && typeof value.name === "string" &&
    typeof value.site_id === "string" && isNumber(value.power_limit_w) && Array.isArray(value.connectors) &&
    value.connectors.every((connector: unknown) =>
      isRecord(connector) && isConnectorId(connector.id) && isNumber(connector.power_limit_w));
}

function isTariff(value: unknown): value is Tariff {
  return isRecord(value) && typeof value.id === "string" && typeof value.name === "string" &&
    typeof value.currency === "string" && isNumber(value.energy_minor_per_kwh) &&
    isNumber(value.session_fee_minor) && isNumber(value.version);
}

function isSession(value: unknown): value is Session {
  return isRecord(value) && typeof value.id === "string" && typeof value.site_id === "string" &&
    typeof value.charger_id === "string" && isConnectorId(value.connector_id) &&
    isNonNegativeInteger(value.weight) && value.weight > 0 && isTimestamp(value.started_at) &&
    ((value.state === "active" && value.stopped_at === null) ||
      (value.state === "stopped" && isTimestamp(value.stopped_at))) &&
    ((value.tariff_id === null && value.tariff_version === null) ||
      (typeof value.tariff_id === "string" && isNonNegativeInteger(value.tariff_version)));
}

function isAllocation(value: unknown): value is Allocation {
  return isRecord(value) && typeof value.site_id === "string" && typeof value.charger_id === "string" &&
    isConnectorId(value.connector_id) && isNonNegativeInteger(value.target_w) &&
    isNonNegativeInteger(value.applied_w) && isNonNegativeInteger(value.version) &&
    isNonNegativeInteger(value.applied_version) && value.applied_version <= value.version;
}

function isUsage(value: unknown): value is Usage {
  return isRecord(value) && isNonNegativeInteger(value.starts) && isNonNegativeInteger(value.completed_sessions) &&
    ((value.period_start === null && value.period_end === null) ||
      (isTimestamp(value.period_start) && isTimestamp(value.period_end)));
}

function isSessionCharge(value: unknown): value is SessionCharge {
  return isRecord(value) && typeof value.session_id === "string" && typeof value.tariff_id === "string" &&
    isNonNegativeInteger(value.tariff_version) && isCurrency(value.currency) &&
    isNonNegativeInteger(value.energy_wh) && isNonNegativeInteger(value.energy_minor_per_kwh) &&
    isNonNegativeInteger(value.energy_minor) && isNonNegativeInteger(value.session_fee_minor) &&
    isNonNegativeInteger(value.total_minor) && isTimestamp(value.charged_at);
}

function isInvoice(value: unknown): value is Invoice {
  return isRecord(value) && typeof value.id === "string" && isTimestamp(value.period_start) &&
    isTimestamp(value.period_end) && isNonNegativeInteger(value.starts) &&
    isNonNegativeInteger(value.completed_sessions) && isCurrency(value.currency) &&
    isNonNegativeInteger(value.rate_minor_per_completed_session) && isNonNegativeInteger(value.total_minor) &&
    isTimestamp(value.created_at);
}

async function readJson(path: string, token: string, signal: AbortSignal): Promise<unknown> {
  signal.throwIfAborted();
  const response = await fetch(path, {
    headers: { Accept: "application/json", Authorization: `Bearer ${token}` },
    cache: "no-store",
    credentials: "omit",
    mode: "same-origin",
    redirect: "error",
    signal,
  });
  if (!response.ok) throw new DashboardHttpError(response.status);

  const body: unknown = await response.json();
  return body;
}

async function readCollection(path: string, token: string, signal: AbortSignal): Promise<unknown[]> {
  const items: unknown[] = [];
  const seenCursors = new Set<string>();
  let cursor: string | null = null;

  do {
    const query = cursor === null ? "" : `?${new URLSearchParams({ cursor }).toString()}`;
    const page = await readJson(`${path}${query}`, token, signal);
    if (!isRecord(page) || !Array.isArray(page.items) ||
        (page.next_cursor !== null && (typeof page.next_cursor !== "string" || !page.next_cursor))) {
      throw new Error("Invalid dashboard page.");
    }

    for (const item of page.items) items.push(item);
    cursor = page.next_cursor;
    if (cursor !== null) {
      if (seenCursors.has(cursor)) throw new Error("Repeated dashboard cursor.");
      seenCursors.add(cursor);
    }
    // Latest-telemetry pages advance by charger even when they contain no readings.
  } while (cursor !== null);

  return items;
}

export async function loadDashboard(tenantId: string, token: string, signal: AbortSignal): Promise<DashboardData> {
  const scope = parseTenantId(tenantId);
  if (!scope) throw new Error("Invalid tenant UUID.");
  const prefix = `/api/v1/tenants/${scope}`;
  const [sites, chargers, tariffs, readings, sessions, allocations, usage, charges, invoices] = await Promise.all([
    readCollection(`${prefix}/sites`, token, signal),
    readCollection(`${prefix}/chargers`, token, signal),
    readCollection(`${prefix}/tariffs`, token, signal),
    readCollection(`${prefix}/chargers/latest`, token, signal),
    readCollection(`${prefix}/sessions`, token, signal),
    readCollection(`${prefix}/allocations`, token, signal),
    readJson(`${prefix}/billing/usage`, token, signal),
    readCollection(`${prefix}/billing/charges`, token, signal),
    readCollection(`${prefix}/billing/invoices`, token, signal),
  ]);
  signal.throwIfAborted();

  if (!sites.every(isSite) || !chargers.every(isCharger) || !tariffs.every(isTariff)) {
    throw new Error("Invalid dashboard inventory.");
  }
  if (!sessions.every(isSession) || !allocations.every(isAllocation) || !isUsage(usage) ||
      !charges.every(isSessionCharge) || !invoices.every(isInvoice)) {
    throw new Error("Invalid dashboard workflow data.");
  }

  const connectors = new Map(chargers.map((charger) => [charger.id, new Set(charger.connectors.map(({ id }) => id))]));
  const latest = new Map<string, Map<number, TelemetryEvent>>();
  for (const row of readings) {
    if (!isRecord(row) || typeof row.tenant_id !== "string" || row.tenant_id.toLowerCase() !== scope) continue;

    const { charger_id, connector_id, occurred_at, payload } = row;
    if (typeof charger_id !== "string" || !isConnectorId(connector_id) ||
        !connectors.get(charger_id)?.has(connector_id)) continue;
    if (!isTimestamp(occurred_at) || !isRecord(payload) ||
        typeof payload.status !== "string" || !isNumber(payload.power_w) || !isNumber(payload.cumulative_energy_wh)) {
      throw new Error("Invalid dashboard telemetry.");
    }

    const chargerReadings = latest.get(charger_id) ?? new Map<number, TelemetryEvent>();
    const previous = chargerReadings.get(connector_id);
    if (!previous || Date.parse(occurred_at) > Date.parse(previous.occurred_at)) {
      chargerReadings.set(connector_id, {
        tenant_id: scope,
        charger_id,
        connector_id,
        occurred_at,
        payload: { status: payload.status, power_w: payload.power_w, cumulative_energy_wh: payload.cumulative_energy_wh },
      });
      latest.set(charger_id, chargerReadings);
    }
  }

  return { tenantId: scope, sites, chargers, tariffs, latest, sessions, allocations, usage, charges, invoices };
}
