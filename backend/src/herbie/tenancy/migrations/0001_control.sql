CREATE SCHEMA control;
REVOKE ALL ON SCHEMA control FROM PUBLIC, herbie_api;
GRANT USAGE ON SCHEMA control TO herbie_api;

CREATE FUNCTION control.current_tenant() RETURNS uuid
LANGUAGE sql STABLE
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT NULLIF(pg_catalog.current_setting('app.tenant_id', true), '')::uuid
$$;

REVOKE ALL ON FUNCTION control.current_tenant() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION control.current_tenant() TO herbie_api, herbie_migrator;

CREATE TABLE control.tenants (
    tenant_id uuid PRIMARY KEY,
    name text NOT NULL,
    active boolean NOT NULL DEFAULT true
);

CREATE TABLE control.principals (
    principal_id uuid PRIMARY KEY,
    issuer text NOT NULL,
    subject text NOT NULL,
    active boolean NOT NULL DEFAULT true,
    UNIQUE (issuer, subject)
);

CREATE TABLE control.memberships (
    tenant_id uuid NOT NULL REFERENCES control.tenants (tenant_id),
    principal_id uuid NOT NULL REFERENCES control.principals (principal_id),
    access_role text NOT NULL CHECK (access_role IN ('admin', 'viewer')),
    active boolean NOT NULL DEFAULT true,
    PRIMARY KEY (tenant_id, principal_id)
);

CREATE TABLE control.sites (
    tenant_id uuid NOT NULL REFERENCES control.tenants (tenant_id),
    id uuid NOT NULL,
    name text NOT NULL,
    power_limit_w integer NOT NULL CHECK (power_limit_w BETWEEN 1 AND 100000000),
    maintenance_start timestamptz,
    maintenance_end timestamptz,
    offline_alert_after_s integer CHECK (offline_alert_after_s BETWEEN 1 AND 604800),
    PRIMARY KEY (tenant_id, id),
    CHECK (
        (maintenance_start IS NULL AND maintenance_end IS NULL)
        OR (maintenance_start IS NOT NULL AND maintenance_end IS NOT NULL
            AND maintenance_end > maintenance_start)
    )
);

CREATE TABLE control.chargers (
    tenant_id uuid NOT NULL,
    id uuid NOT NULL,
    site_id uuid NOT NULL,
    name text NOT NULL,
    power_limit_w integer NOT NULL CHECK (power_limit_w BETWEEN 1 AND 1000000),
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, site_id) REFERENCES control.sites (tenant_id, id)
);

CREATE TABLE control.connectors (
    tenant_id uuid NOT NULL,
    charger_id uuid NOT NULL,
    connector_id integer NOT NULL CHECK (connector_id BETWEEN 1 AND 64),
    power_limit_w integer NOT NULL CHECK (power_limit_w BETWEEN 1 AND 1000000),
    PRIMARY KEY (tenant_id, charger_id, connector_id),
    FOREIGN KEY (tenant_id, charger_id) REFERENCES control.chargers (tenant_id, id)
);

CREATE TABLE control.tariffs (
    tenant_id uuid NOT NULL REFERENCES control.tenants (tenant_id),
    id uuid NOT NULL,
    version integer NOT NULL,
    name text NOT NULL,
    currency text NOT NULL CHECK (currency COLLATE "C" ~ '^[A-Z]{3}$'),
    energy_minor_per_kwh integer NOT NULL CHECK (energy_minor_per_kwh BETWEEN 0 AND 1000000000),
    session_fee_minor integer NOT NULL CHECK (session_fee_minor BETWEEN 0 AND 1000000000),
    PRIMARY KEY (tenant_id, id, version)
);

CREATE TABLE control.fleet_audit (
    tenant_id uuid NOT NULL,
    principal_id uuid NOT NULL,
    resource text NOT NULL,
    resource_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    audit_id bigint GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (tenant_id, audit_id),
    FOREIGN KEY (tenant_id, principal_id) REFERENCES control.memberships (tenant_id, principal_id)
);

ALTER TABLE control.tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE control.tenants FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON control.tenants
    USING (tenant_id = control.current_tenant())
    WITH CHECK (tenant_id = control.current_tenant());

ALTER TABLE control.memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE control.memberships FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON control.memberships
    USING (tenant_id = control.current_tenant())
    WITH CHECK (tenant_id = control.current_tenant());

ALTER TABLE control.sites ENABLE ROW LEVEL SECURITY;
ALTER TABLE control.sites FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON control.sites
    USING (tenant_id = control.current_tenant())
    WITH CHECK (tenant_id = control.current_tenant());

ALTER TABLE control.chargers ENABLE ROW LEVEL SECURITY;
ALTER TABLE control.chargers FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON control.chargers
    USING (tenant_id = control.current_tenant())
    WITH CHECK (tenant_id = control.current_tenant());

ALTER TABLE control.connectors ENABLE ROW LEVEL SECURITY;
ALTER TABLE control.connectors FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON control.connectors
    USING (tenant_id = control.current_tenant())
    WITH CHECK (tenant_id = control.current_tenant());

ALTER TABLE control.tariffs ENABLE ROW LEVEL SECURITY;
ALTER TABLE control.tariffs FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON control.tariffs
    USING (tenant_id = control.current_tenant())
    WITH CHECK (tenant_id = control.current_tenant());

ALTER TABLE control.fleet_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE control.fleet_audit FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON control.fleet_audit
    USING (tenant_id = control.current_tenant())
    WITH CHECK (tenant_id = control.current_tenant());

-- The SECURITY DEFINER lookup runs as the owner, before a tenant is set.
CREATE POLICY membership_lookup ON control.tenants
    FOR SELECT TO herbie_migrator USING (true);
CREATE POLICY membership_lookup ON control.memberships
    FOR SELECT TO herbie_migrator USING (true);

CREATE FUNCTION control.resolve_membership(in_issuer text, in_subject text, in_tenant uuid)
RETURNS TABLE (tenant_id uuid, principal_id uuid, access_role text)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT m.tenant_id, m.principal_id, m.access_role
    FROM control.principals AS p
    JOIN control.memberships AS m ON m.principal_id = p.principal_id
    JOIN control.tenants AS t ON t.tenant_id = m.tenant_id
    WHERE p.issuer = in_issuer AND p.subject = in_subject AND m.tenant_id = in_tenant
      AND p.active AND t.active AND m.active
$$;

REVOKE ALL ON FUNCTION control.resolve_membership(text, text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION control.resolve_membership(text, text, uuid)
    TO herbie_api, herbie_migrator;

REVOKE ALL ON ALL TABLES IN SCHEMA control FROM PUBLIC, herbie_api;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA control FROM PUBLIC, herbie_api;
GRANT SELECT, INSERT, UPDATE ON control.sites, control.chargers, control.connectors TO herbie_api;
GRANT SELECT, INSERT ON control.tariffs TO herbie_api;
GRANT INSERT ON control.fleet_audit TO herbie_api;
