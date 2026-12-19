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

export type ConnectorAlert = {
  kind: "faulted" | "offline";
  siteName: string;
  chargerId: string;
  chargerName: string;
  connectorId: number;
  detail: string;
};

export class DashboardHttpError extends Error {
  constructor(readonly status: number, readonly detail?: string) {
    super(detail ? `Dashboard request failed (HTTP ${status}): ${detail}` : `Dashboard request failed (HTTP ${status}).`);
  }
}

export function parseTenantId(value: string) {
  const id = value.trim().toLowerCase();
  return /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(id) ? id : null;
}

export function formatCurrency(minorUnits: number, currency: string): string {
  try {
    return new Intl.NumberFormat("en-US", {
      style: "currency",
      currency,
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(minorUnits / 100);
  } catch {
    return `${currency} ${(minorUnits / 100).toFixed(2)}`;
  }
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
  if (!response.ok) {
    let detail: string | undefined;
    try {
      const errBody: unknown = await response.json();
      if (isRecord(errBody) && typeof errBody.detail === "string") detail = errBody.detail;
    } catch {
      // Ignore non-JSON error bodies.
    }
    throw new DashboardHttpError(response.status, detail);
  }

  const body: unknown = await response.json();
  return body;
}

async function postJson(
  path: string,
  token: string,
  body?: unknown,
  extraHeaders?: Record<string, string>,
): Promise<unknown> {
  const headers: Record<string, string> = {
    Accept: "application/json",
    Authorization: `Bearer ${token}`,
    ...extraHeaders,
  };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {
    method: "POST",
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
    credentials: "omit",
    mode: "same-origin",
    redirect: "error",
  });
  if (!response.ok) {
    let detail: string | undefined;
    try {
      const errBody: unknown = await response.json();
      if (isRecord(errBody) && typeof errBody.detail === "string") detail = errBody.detail;
    } catch {
      // Ignore non-JSON error bodies.
    }
    throw new DashboardHttpError(response.status, detail);
  }
  const result: unknown = await response.json();
  return result;
}

export function extractAlerts(data: DashboardData, nowMs = Date.now()): ConnectorAlert[] {
  const sitesById = new Map(data.sites.map((site) => [site.id, site]));
  const alerts: ConnectorAlert[] = [];

  for (const charger of data.chargers) {
    const site = sitesById.get(charger.site_id);
    const siteName = site?.name ?? "Unknown site";
    const chargerReadings = data.latest.get(charger.id);

    for (const connector of charger.connectors) {
      const reading = chargerReadings?.get(connector.id);
      if (!reading) continue;
      if (reading.payload.status === "faulted") {
        const formatted = new Intl.DateTimeFormat("en-US", {
          month: "short",
          day: "numeric",
          hour: "2-digit",
          minute: "2-digit",
          hour12: false,
          timeZone: "UTC",
        }).format(Date.parse(reading.occurred_at));
        alerts.push({
          kind: "faulted",
          siteName,
          chargerId: charger.id,
          chargerName: charger.name,
          connectorId: connector.id,
          detail: `Fault reported ${formatted} UTC`,
        });
      }
      if (site?.offline_alert_after_s !== null && site?.offline_alert_after_s !== undefined) {
        const ageSeconds = Math.floor((nowMs - Date.parse(reading.occurred_at)) / 1000);
        if (ageSeconds > site.offline_alert_after_s) {
          alerts.push({
            kind: "offline",
            siteName,
            chargerId: charger.id,
            chargerName: charger.name,
            connectorId: connector.id,
            detail: `No reading for ${ageSeconds} s (threshold ${site.offline_alert_after_s} s)`,
          });
        }
      }
    }
  }
  return alerts;
}

export async function saveSite(
  tenantId: string,
  token: string,
  payload: {
    id: string;
    name: string;
    power_limit_w: number;
    maintenance_start?: string | null;
    maintenance_end?: string | null;
    offline_alert_after_s: number | null;
  },
): Promise<void> {
  const scope = parseTenantId(tenantId);
  if (!scope) throw new Error("Invalid tenant UUID.");
  await postJson(`/api/v1/tenants/${scope}/sites`, token, payload);
}

export async function saveCharger(
  tenantId: string,
  token: string,
  payload: {
    id: string;
    site_id: string;
    name: string;
    power_limit_w: number;
    connectors: { id: number; power_limit_w: number }[];
  },
): Promise<void> {
  const scope = parseTenantId(tenantId);
  if (!scope) throw new Error("Invalid tenant UUID.");
  await postJson(`/api/v1/tenants/${scope}/chargers`, token, payload);
}

export async function createTariff(
  tenantId: string,
  token: string,
  payload: { id: string; name: string; currency: string; energy_minor_per_kwh: number; session_fee_minor: number },
): Promise<void> {
  const scope = parseTenantId(tenantId);
  if (!scope) throw new Error("Invalid tenant UUID.");
  await postJson(`/api/v1/tenants/${scope}/tariffs`, token, payload);
}

export async function finalizeSessionCharge(tenantId: string, token: string, sessionId: string): Promise<void> {
  const scope = parseTenantId(tenantId);
  if (!scope) throw new Error("Invalid tenant UUID.");
  await postJson(`/api/v1/tenants/${scope}/billing/charges/${sessionId}`, token);
}

export async function finalizePlatformInvoice(
  tenantId: string,
  token: string,
  periodStart: string,
  periodEnd: string,
): Promise<void> {
  const scope = parseTenantId(tenantId);
  if (!scope) throw new Error("Invalid tenant UUID.");
  await postJson(`/api/v1/tenants/${scope}/billing/invoices`, token, {
    period_start: periodStart,
    period_end: periodEnd,
  });
}

export async function startChargingSession(
  tenantId: string,
  token: string,
  payload: { charger_id: string; connector_id: number; weight: number; tariff_id: string | null },
): Promise<void> {
  const scope = parseTenantId(tenantId);
  if (!scope) throw new Error("Invalid tenant UUID.");
  await postJson(`/api/v1/tenants/${scope}/sessions`, token, payload, {
    "Idempotency-Key": crypto.randomUUID(),
  });
}

export async function stopChargingSession(
  tenantId: string,
  token: string,
  sessionId: string,
): Promise<void> {
  const scope = parseTenantId(tenantId);
  if (!scope) throw new Error("Invalid tenant UUID.");
  await postJson(`/api/v1/tenants/${scope}/sessions/${sessionId}/stop`, token, undefined, {
    "Idempotency-Key": crypto.randomUUID(),
  });
}

export type PlatformHealth = {
  live: string;
  ready: string;
  readyOk: boolean;
  version: string;
  protocol: string;
  environment: string;
  metrics: {
    total_requests: number;
    status_2xx: number;
    status_4xx: number;
    status_429: number;
    status_5xx: number;
    latency_p50_ms: number;
    latency_p95_ms: number;
    latency_p99_ms: number;
  } | null;
};

export async function fetchPlatformHealth(): Promise<PlatformHealth> {
  const [liveRes, readyRes, metaRes, metricsRes] = await Promise.all([
    fetch("/health/live", { cache: "no-store", mode: "same-origin" }),
    fetch("/health/ready", { cache: "no-store", mode: "same-origin" }),
    fetch("/api/v1/meta", { cache: "no-store", mode: "same-origin" }),
    fetch("/api/v1/metrics", { cache: "no-store", mode: "same-origin" }).catch(() => null),
  ]);
  const liveBody: unknown = liveRes.ok ? await liveRes.json() : null;
  const readyBody: unknown = await readyRes.json().catch(() => null);
  const metaBody: unknown = metaRes.ok ? await metaRes.json() : null;
  const metricsBody: unknown = metricsRes?.ok ? await metricsRes.json().catch(() => null) : null;

  const metrics =
    isRecord(metricsBody) &&
    isNumber(metricsBody.total_requests) &&
    isNumber(metricsBody.status_2xx) &&
    isNumber(metricsBody.status_4xx) &&
    isNumber(metricsBody.status_429) &&
    isNumber(metricsBody.status_5xx) &&
    isNumber(metricsBody.latency_p50_ms) &&
    isNumber(metricsBody.latency_p95_ms) &&
    isNumber(metricsBody.latency_p99_ms)
      ? {
          total_requests: metricsBody.total_requests,
          status_2xx: metricsBody.status_2xx,
          status_4xx: metricsBody.status_4xx,
          status_429: metricsBody.status_429,
          status_5xx: metricsBody.status_5xx,
          latency_p50_ms: metricsBody.latency_p50_ms,
          latency_p95_ms: metricsBody.latency_p95_ms,
          latency_p99_ms: metricsBody.latency_p99_ms,
        }
      : null;

  return {
    live: isRecord(liveBody) && typeof liveBody.status === "string" ? liveBody.status : `HTTP ${liveRes.status}`,
    ready: isRecord(readyBody) && typeof readyBody.status === "string" ? readyBody.status : `HTTP ${readyRes.status}`,
    readyOk: readyRes.ok,
    version: isRecord(metaBody) && typeof metaBody.version === "string" ? metaBody.version : "-",
    protocol: isRecord(metaBody) && typeof metaBody.protocol === "string" ? metaBody.protocol : "-",
    environment: isRecord(readyBody) && typeof readyBody.environment === "string" ? readyBody.environment : "-",
    metrics,
  };
}

export async function fetchTenantExport(tenantId: string, token: string): Promise<unknown> {
  const scope = parseTenantId(tenantId);
  if (!scope) throw new Error("Invalid tenant UUID.");
  return readJson(`/api/v1/tenants/${scope}/export`, token, new AbortController().signal);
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
