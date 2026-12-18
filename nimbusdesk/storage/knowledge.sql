CREATE TABLE IF NOT EXISTS knowledge_documents (
    namespace TEXT NOT NULL,
    document_id TEXT NOT NULL,
    version TEXT NOT NULL,
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    scope TEXT NOT NULL,
    tenant_id TEXT,
    status TEXT NOT NULL,
    source_kind TEXT NOT NULL,

    PRIMARY KEY (namespace, document_id, version)
);

CREATE TABLE IF NOT EXISTS knowledge_chunks (
    namespace TEXT NOT NULL,
    document_id TEXT NOT NULL,
    version TEXT NOT NULL,
    chunk_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    embedding VECTOR(384) NOT NULL,

    PRIMARY KEY (
        namespace, document_id, version, chunk_id
    ),

    FOREIGN KEY (namespace, document_id, version)
        REFERENCES knowledge_documents (
            namespace, document_id, version
        )
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS knowledge_index (
    namespace TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    document_count INTEGER NOT NULL,
    chunk_count INTEGER NOT NULL
);
