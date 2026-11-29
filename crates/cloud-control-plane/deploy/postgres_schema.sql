-- LoomGate Stage 3 Cloud Control Plane — PostgreSQL Core Schema
-- Stores tenants, users, team channel pools, routing/guardrail rules, double-entry billing ledger,
-- webhook idempotency records, commercial licenses, and security audit logs.

CREATE TABLE IF NOT EXISTS tenants (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    plan            TEXT NOT NULL DEFAULT 'team',
    balance_micros  BIGINT NOT NULL DEFAULT 0 CHECK (balance_micros >= 0),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS users (
    id              TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    email           TEXT NOT NULL UNIQUE,
    password_hash   TEXT NOT NULL,
    role            TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('owner', 'admin', 'member', 'viewer')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS team_channels (
    id              TEXT NOT NULL,
    tenant_id       TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    protocol        TEXT NOT NULL CHECK (protocol IN ('anthropic', 'openai', 'openai_responses', 'gemini')),
    base_url        TEXT NOT NULL,
    encrypted_key   TEXT NOT NULL,
    weight          INTEGER NOT NULL DEFAULT 100 CHECK (weight > 0),
    models_json     JSONB NOT NULL DEFAULT '[]'::jsonb,
    enabled         BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, id)
);

CREATE TABLE IF NOT EXISTS tenant_policies (
    tenant_id           TEXT PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    default_route_mode  TEXT NOT NULL DEFAULT 'lock',
    rpm_limit           INTEGER NOT NULL DEFAULT 120,
    redact_secrets      BOOLEAN NOT NULL DEFAULT TRUE,
    redact_pii          BOOLEAN NOT NULL DEFAULT TRUE,
    blocked_tools_json  JSONB NOT NULL DEFAULT '["drop_database"]'::jsonb,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS billing_ledger (
    reservation_id  TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    model           TEXT NOT NULL,
    reserved_micros BIGINT NOT NULL,
    settled_micros  BIGINT,
    status          TEXT NOT NULL CHECK (status IN ('reserved', 'settled', 'released')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    settled_at      TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_billing_ledger_tenant_created
    ON billing_ledger (tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS billing_webhooks_seen (
    event_id        TEXT PRIMARY KEY,
    event_type      TEXT NOT NULL,
    tenant_id       TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    credit_micros   BIGINT NOT NULL DEFAULT 0 CHECK (credit_micros >= 0),
    plan            TEXT,
    processed_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_billing_webhooks_tenant_processed
    ON billing_webhooks_seen (tenant_id, processed_at DESC);

CREATE TABLE IF NOT EXISTS licenses (
    license_key     TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    tier            TEXT NOT NULL DEFAULT 'team',
    max_edge_nodes  INTEGER NOT NULL DEFAULT 10 CHECK (max_edge_nodes > 0),
    expires_at      TIMESTAMPTZ,
    revoked         BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_licenses_tenant
    ON licenses (tenant_id);

CREATE TABLE IF NOT EXISTS audit_logs (
    id              BIGSERIAL PRIMARY KEY,
    tenant_id       TEXT NOT NULL,
    actor_email     TEXT NOT NULL,
    action          TEXT NOT NULL,
    target          TEXT,
    metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_logs_tenant_created
    ON audit_logs (tenant_id, created_at DESC);
