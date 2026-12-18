CREATE TABLE IF NOT EXISTS agent_sessions (
    namespace TEXT NOT NULL,
    session_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    owner_role TEXT NOT NULL,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    PRIMARY KEY (namespace, session_id)
);


CREATE TABLE IF NOT EXISTS agent_requests (
    namespace TEXT NOT NULL,
    request_id TEXT NOT NULL,
    session_id TEXT NOT NULL,

    query TEXT NOT NULL,
    config TEXT NOT NULL,

    status TEXT NOT NULL CHECK (
        status IN (
            'running',
            'completed',
            'failed',
            'cancelled'
        )
    ),

    result JSONB,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ,

    PRIMARY KEY (namespace, request_id),

    FOREIGN KEY (namespace, session_id)
        REFERENCES agent_sessions(namespace, session_id)
        ON DELETE CASCADE
);


CREATE INDEX IF NOT EXISTS idx_agent_requests_history
    ON agent_requests (
        namespace,
        session_id,
        created_at DESC
    );


CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_one_running
    ON agent_requests (namespace, session_id)
    WHERE status = 'running';

    CREATE TABLE IF NOT EXISTS agent_proposals (
    namespace TEXT NOT NULL,
    proposal_id TEXT NOT NULL,
    request_id TEXT NOT NULL,

    arguments JSONB NOT NULL,
    arguments_digest TEXT NOT NULL,

    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (
            status IN (
                'pending',
                'approved',
                'rejected',
                'created'
            )
        ),

    result JSONB,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
        DEFAULT (NOW() + INTERVAL '15 minutes'),

    decided_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,

    PRIMARY KEY (namespace, proposal_id),

    UNIQUE (namespace, request_id),

    FOREIGN KEY (namespace, request_id)
        REFERENCES agent_requests (namespace, request_id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS agent_memory (
    namespace TEXT NOT NULL,
    memory_id TEXT NOT NULL,

    user_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    owner_role TEXT NOT NULL,

    text TEXT NOT NULL,
    embedding VECTOR(384) NOT NULL,
    embedding_key TEXT NOT NULL,

    version INTEGER NOT NULL DEFAULT 1,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ,

    PRIMARY KEY (namespace, memory_id)
);

CREATE INDEX IF NOT EXISTS idx_agent_memory_owner
    ON agent_memory (
        namespace,
        user_id,
        tenant_id,
        owner_role
    );

-- Tombstone: хранится вместе с вектором, но исключается при поиске.
ALTER TABLE agent_memory ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
