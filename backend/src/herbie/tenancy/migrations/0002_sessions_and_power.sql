ALTER TABLE control.chargers ADD UNIQUE (tenant_id, id, site_id);
CREATE INDEX chargers_by_site ON control.chargers (tenant_id, site_id, id);

CREATE TABLE control.sessions (
    tenant_id uuid NOT NULL,
    id uuid NOT NULL,
    site_id uuid NOT NULL,
    charger_id uuid NOT NULL,
    connector_id integer NOT NULL,
    state text NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'stopped')),
    weight integer NOT NULL CHECK (weight > 0),
    started_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    stopped_at timestamptz,
    -- Enforce current site scope while active without changing stopped history on a move.
    active_site_id uuid GENERATED ALWAYS AS (CASE WHEN state = 'active' THEN site_id END) STORED,
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, site_id) REFERENCES control.sites (tenant_id, id),
    FOREIGN KEY (tenant_id, charger_id, connector_id)
        REFERENCES control.connectors (tenant_id, charger_id, connector_id),
    FOREIGN KEY (tenant_id, charger_id, active_site_id)
        REFERENCES control.chargers (tenant_id, id, site_id),
    CHECK (
        (state = 'active' AND stopped_at IS NULL)
        OR (state = 'stopped' AND stopped_at IS NOT NULL AND stopped_at >= started_at)
    )
);

CREATE UNIQUE INDEX sessions_one_active_per_connector
    ON control.sessions (tenant_id, charger_id, connector_id) WHERE state = 'active';

CREATE TABLE control.session_events (
    tenant_id uuid NOT NULL,
    session_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('started', 'stopped')),
    occurred_at timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, session_id, kind),
    FOREIGN KEY (tenant_id, session_id) REFERENCES control.sessions (tenant_id, id)
);

CREATE TABLE control.session_idempotency (
    tenant_id uuid NOT NULL,
    principal_id uuid NOT NULL,
    key text COLLATE "C" NOT NULL CHECK (char_length(key) BETWEEN 1 AND 255),
    request_hash bytea NOT NULL CHECK (octet_length(request_hash) = 32),
    response jsonb NOT NULL,
    PRIMARY KEY (tenant_id, principal_id, key),
    FOREIGN KEY (tenant_id, principal_id) REFERENCES control.memberships (tenant_id, principal_id)
);

CREATE TABLE control.allocations (
    tenant_id uuid NOT NULL,
    charger_id uuid NOT NULL,
    connector_id integer NOT NULL,
    target_w integer NOT NULL CHECK (target_w BETWEEN 0 AND 1000000),
    applied_w integer NOT NULL DEFAULT 0 CHECK (applied_w BETWEEN 0 AND 1000000),
    version bigint NOT NULL CHECK (version > 0),
    applied_version bigint NOT NULL DEFAULT 0 CHECK (applied_version IN (version - 1, version)),
    PRIMARY KEY (tenant_id, charger_id, connector_id),
    FOREIGN KEY (tenant_id, charger_id, connector_id)
        REFERENCES control.connectors (tenant_id, charger_id, connector_id),
    CHECK (applied_version <> version OR applied_w = target_w)
);

CREATE TABLE control.power_commands (
    tenant_id uuid NOT NULL,
    id uuid NOT NULL,
    charger_id uuid NOT NULL,
    connector_id integer NOT NULL,
    target_w integer NOT NULL CHECK (target_w BETWEEN 0 AND 1000000),
    version bigint NOT NULL CHECK (version > 0),
    issued_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    expires_at timestamptz NOT NULL,
    published_at timestamptz,
    acknowledged_at timestamptz,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, charger_id, connector_id, version),
    FOREIGN KEY (tenant_id, charger_id, connector_id)
        REFERENCES control.allocations (tenant_id, charger_id, connector_id),
    CHECK (expires_at > issued_at),
    CHECK (acknowledged_at < expires_at)
);

CREATE UNIQUE INDEX power_commands_one_outstanding_per_connector
    ON control.power_commands (tenant_id, charger_id, connector_id) WHERE acknowledged_at IS NULL;
CREATE INDEX power_commands_pending
    ON control.power_commands (tenant_id, expires_at, id)
    WHERE published_at IS NULL AND acknowledged_at IS NULL;

ALTER TABLE control.sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE control.sessions FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON control.sessions
    USING (tenant_id = control.current_tenant())
    WITH CHECK (tenant_id = control.current_tenant());

ALTER TABLE control.session_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE control.session_events FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON control.session_events
    USING (tenant_id = control.current_tenant())
    WITH CHECK (tenant_id = control.current_tenant());

ALTER TABLE control.session_idempotency ENABLE ROW LEVEL SECURITY;
ALTER TABLE control.session_idempotency FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON control.session_idempotency
    USING (tenant_id = control.current_tenant())
    WITH CHECK (tenant_id = control.current_tenant());

ALTER TABLE control.allocations ENABLE ROW LEVEL SECURITY;
ALTER TABLE control.allocations FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON control.allocations
    USING (tenant_id = control.current_tenant())
    WITH CHECK (tenant_id = control.current_tenant());

ALTER TABLE control.power_commands ENABLE ROW LEVEL SECURITY;
ALTER TABLE control.power_commands FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON control.power_commands
    USING (tenant_id = control.current_tenant())
    WITH CHECK (tenant_id = control.current_tenant());

REVOKE ALL ON control.sessions, control.session_events, control.session_idempotency,
    control.allocations, control.power_commands FROM PUBLIC, herbie_api;
GRANT SELECT, INSERT (tenant_id, id, site_id, charger_id, connector_id, weight),
    UPDATE (state, stopped_at) ON control.sessions TO herbie_api;
GRANT SELECT, INSERT ON control.session_events, control.session_idempotency TO herbie_api;
GRANT SELECT, INSERT, UPDATE (target_w, applied_w, version, applied_version)
    ON control.allocations TO herbie_api;
GRANT SELECT, INSERT (tenant_id, id, charger_id, connector_id, target_w, version, expires_at),
    UPDATE (published_at, acknowledged_at) ON control.power_commands TO herbie_api;
