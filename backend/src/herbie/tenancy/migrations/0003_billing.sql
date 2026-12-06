ALTER TABLE control.sessions
    ADD COLUMN tariff_id uuid,
    ADD COLUMN tariff_version integer CHECK (tariff_version > 0),
    ADD COLUMN currency text CHECK (currency COLLATE "C" ~ '^[A-Z]{3}$'),
    ADD COLUMN energy_minor_per_kwh integer CHECK (energy_minor_per_kwh BETWEEN 0 AND 1000000000),
    ADD COLUMN session_fee_minor integer CHECK (session_fee_minor BETWEEN 0 AND 1000000000),
    ADD FOREIGN KEY (tenant_id, tariff_id, tariff_version)
        REFERENCES control.tariffs (tenant_id, id, version),
    ADD CHECK (num_nonnulls(tariff_id, tariff_version, currency,
                           energy_minor_per_kwh, session_fee_minor) IN (0, 5));

CREATE INDEX sessions_meter_window
    ON control.sessions (tenant_id, charger_id, connector_id, started_at DESC, id DESC);
CREATE INDEX session_events_usage_period
    ON control.session_events (tenant_id, occurred_at) INCLUDE (kind);

-- Advancing decisions form the checkpoint; the rest are immutable no-ops.
CREATE TABLE control.session_meter_decisions (
    tenant_id uuid NOT NULL,
    session_id uuid NOT NULL,
    message_id uuid NOT NULL,
    boot_id uuid NOT NULL,
    boot_started_at timestamptz NOT NULL,
    sequence bigint NOT NULL CHECK (sequence >= 0),
    occurred_at timestamptz NOT NULL CHECK (occurred_at >= boot_started_at),
    cumulative_energy_wh bigint NOT NULL CHECK (cumulative_energy_wh BETWEEN 0 AND 1000000000000000),
    decision text NOT NULL CHECK (decision IN (
        'baseline', 'new_boot', 'advanced', 'stale_boot', 'stale_sequence', 'stale_time',
        'regressed_counter'
    )),
    delta_wh bigint NOT NULL CHECK (delta_wh BETWEEN 0 AND cumulative_energy_wh),
    -- Totals are integral, but not limited to signed 64-bit sums/products.
    energy_wh numeric NOT NULL
        CHECK (scale(energy_wh) IS NOT DISTINCT FROM 0 AND energy_wh >= delta_wh),
    PRIMARY KEY (tenant_id, session_id, message_id),
    FOREIGN KEY (tenant_id, session_id) REFERENCES control.sessions (tenant_id, id),
    CHECK (decision = 'advanced' OR delta_wh = 0)
);

CREATE INDEX session_meter_checkpoint
    ON control.session_meter_decisions (tenant_id, session_id, boot_started_at DESC, sequence DESC)
    WHERE decision IN ('baseline', 'new_boot', 'advanced');

CREATE TABLE control.session_charges (
    tenant_id uuid NOT NULL,
    session_id uuid NOT NULL,
    tariff_id uuid NOT NULL,
    tariff_version integer NOT NULL,
    currency text NOT NULL CHECK (currency COLLATE "C" ~ '^[A-Z]{3}$'),
    energy_wh numeric NOT NULL CHECK (scale(energy_wh) IS NOT DISTINCT FROM 0 AND energy_wh >= 0),
    energy_minor_per_kwh integer NOT NULL CHECK (energy_minor_per_kwh BETWEEN 0 AND 1000000000),
    energy_minor numeric NOT NULL
        CHECK (energy_minor = div(energy_wh * energy_minor_per_kwh + 500, 1000)),
    session_fee_minor integer NOT NULL CHECK (session_fee_minor BETWEEN 0 AND 1000000000),
    total_minor numeric NOT NULL CHECK (total_minor = energy_minor + session_fee_minor),
    charged_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (tenant_id, session_id),
    FOREIGN KEY (tenant_id, session_id) REFERENCES control.sessions (tenant_id, id),
    FOREIGN KEY (tenant_id, tariff_id, tariff_version)
        REFERENCES control.tariffs (tenant_id, id, version)
);

CREATE TABLE control.invoices (
    tenant_id uuid NOT NULL REFERENCES control.tenants (tenant_id),
    id uuid NOT NULL,
    period_start timestamptz NOT NULL,
    period_end timestamptz NOT NULL,
    starts bigint NOT NULL CHECK (starts >= 0),
    completed_sessions bigint NOT NULL CHECK (completed_sessions >= 0),
    currency text NOT NULL CHECK (currency COLLATE "C" ~ '^[A-Z]{3}$'),
    rate_minor_per_completed_session integer NOT NULL CHECK (rate_minor_per_completed_session >= 0),
    total_minor numeric NOT NULL
        CHECK (total_minor = completed_sessions::numeric * rate_minor_per_completed_session),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, period_start, period_end),
    CHECK (period_start < period_end AND period_end <= created_at)
);

ALTER TABLE control.session_meter_decisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE control.session_meter_decisions FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON control.session_meter_decisions
    USING (tenant_id = control.current_tenant())
    WITH CHECK (tenant_id = control.current_tenant());

ALTER TABLE control.session_charges ENABLE ROW LEVEL SECURITY;
ALTER TABLE control.session_charges FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON control.session_charges
    USING (tenant_id = control.current_tenant())
    WITH CHECK (tenant_id = control.current_tenant());

ALTER TABLE control.invoices ENABLE ROW LEVEL SECURITY;
ALTER TABLE control.invoices FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON control.invoices
    USING (tenant_id = control.current_tenant())
    WITH CHECK (tenant_id = control.current_tenant());

REVOKE ALL ON control.session_meter_decisions, control.session_charges, control.invoices
    FROM PUBLIC, herbie_api;
GRANT INSERT (tariff_id, tariff_version, currency, energy_minor_per_kwh, session_fee_minor)
    ON control.sessions TO herbie_api;
GRANT SELECT, INSERT ON control.session_meter_decisions TO herbie_api;
GRANT SELECT, INSERT (tenant_id, session_id, tariff_id, tariff_version, currency, energy_wh,
    energy_minor_per_kwh, energy_minor, session_fee_minor, total_minor)
    ON control.session_charges TO herbie_api;
GRANT SELECT, INSERT (tenant_id, id, period_start, period_end, starts, completed_sessions,
    currency, rate_minor_per_completed_session, total_minor) ON control.invoices TO herbie_api;
