CREATE TABLE IF NOT EXISTS domain_accounts (
    namespace TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    name TEXT NOT NULL,
    plan TEXT NOT NULL,
    region TEXT NOT NULL,
    storage_used_gib NUMERIC NOT NULL,
    storage_limit_gib NUMERIC NOT NULL,

    PRIMARY KEY (namespace, tenant_id)
);

CREATE TABLE IF NOT EXISTS domain_identities (
    namespace TEXT NOT NULL,
    user_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'operator')),

    PRIMARY KEY (namespace, user_id),
    UNIQUE (namespace, user_id, tenant_id),

    FOREIGN KEY (namespace, tenant_id)
        REFERENCES domain_accounts (namespace, tenant_id)
);

CREATE TABLE IF NOT EXISTS domain_service_statuses (
    namespace TEXT NOT NULL,
    service_id TEXT NOT NULL,
    region TEXT NOT NULL,
    status TEXT NOT NULL,
    incident_id TEXT,
    description TEXT NOT NULL,

    PRIMARY KEY (namespace, service_id, region)
);

CREATE TABLE IF NOT EXISTS domain_tickets (
    namespace TEXT NOT NULL,
    ticket_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    service_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    description TEXT NOT NULL,
    priority TEXT NOT NULL,
    status TEXT NOT NULL,
    idempotency_key TEXT,

    PRIMARY KEY (namespace, ticket_id),
    UNIQUE (namespace, user_id, idempotency_key),

    FOREIGN KEY (namespace, user_id, tenant_id)
        REFERENCES domain_identities (
            namespace, user_id, tenant_id
        )
);
