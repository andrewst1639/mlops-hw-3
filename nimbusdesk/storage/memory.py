from contextlib import contextmanager
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from pgvector.psycopg import register_vector

from nimbusdesk.api.auth import Principal
from nimbusdesk.config import load_config
from nimbusdesk.agent.embeddings import (
    embed_documents,
    embed_query,
)


class MemoryStoreError(RuntimeError):
    pass


@contextmanager
def memory_connection():
    config = load_config()

    with psycopg.connect(
        config.database.url,
        row_factory=dict_row,
        connect_timeout=3,
    ) as conn:

        register_vector(conn)
        yield conn


def embedding_key() -> str:
    config = load_config()

    return (
        f"{config.embedding.model}"
        f"@{config.embedding.revision}"
    )


def owner_params(user: Principal) -> tuple:
    return (
        user.namespace,
        user.user_id,
        user.tenant_id,
        user.role,
    )


def validate_memory(
    text: str,
    ttl_days: int | None,
) -> str:

    text = text.strip()

    if not text or len(text) > 1000:
        raise MemoryStoreError("invalid_memory_text")

    if ttl_days is not None:
        if type(ttl_days) is not int or not 1 <= ttl_days <= 365:
            raise MemoryStoreError("invalid_memory_ttl")

    return text


def create_memory(
    user: Principal,
    text: str,
    ttl_days: int | None = None,
) -> dict:

    text = validate_memory(text, ttl_days)

    memory_id = str(uuid4())
    vector = embed_documents([text])[0]

    with memory_connection() as conn:

        row = conn.execute(
            """
            INSERT INTO agent_memory (
                namespace,
                memory_id,
                user_id,
                tenant_id,
                owner_role,
                text,
                embedding,
                embedding_key,
                expires_at
            )
            VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s,
                NOW() + %s::integer * INTERVAL '1 day'
            )
            RETURNING
                memory_id,
                text,
                version,
                created_at,
                updated_at,
                expires_at
            """,
            (
                user.namespace,
                memory_id,
                user.user_id,
                user.tenant_id,
                user.role,
                text,
                vector,
                embedding_key(),
                ttl_days,
            ),
        ).fetchone()

    return row


def list_memories(user: Principal) -> list[dict]:

    with memory_connection() as conn:

        return conn.execute(
            """
            SELECT
                memory_id,
                text,
                version,
                created_at,
                updated_at,
                expires_at
            FROM agent_memory
            WHERE namespace = %s
              AND user_id = %s
              AND tenant_id = %s
              AND owner_role = %s
              AND deleted_at IS NULL
              AND (
                  expires_at IS NULL
                  OR expires_at > NOW()
              )
            ORDER BY updated_at DESC, memory_id
            LIMIT 100
            """,
            owner_params(user),
        ).fetchall()


def search_memory(
    user: Principal,
    query: str,
    top_k: int = 3,
    min_similarity: float = 0.75,
) -> list[dict]:

    query = query.strip()

    if not query or len(query) > 1200:
        raise MemoryStoreError("invalid_memory_query")

    if not 1 <= top_k <= 10:
        raise MemoryStoreError("invalid_memory_top_k")

    if not 0 <= min_similarity <= 1:
        raise MemoryStoreError("invalid_memory_similarity")

    with memory_connection() as conn:

        row = conn.execute(
            """
            SELECT EXISTS (
                SELECT 1
                FROM agent_memory
                WHERE namespace = %s
                AND user_id = %s
                AND tenant_id = %s
                AND owner_role = %s
                AND embedding_key = %s
                AND deleted_at IS NULL
                AND (
                    expires_at IS NULL
                    OR expires_at > NOW()
                )
            ) AS available
            """,
            (
                *owner_params(user),
                embedding_key(),
            ),
        ).fetchone()

    if not row["available"]:
        return []
    
    vector = embed_query(query)

    with memory_connection() as conn:

        return conn.execute(
            """
            WITH ranked AS (
                SELECT
                    memory_id,
                    text,
                    version,
                    1 - (embedding <=> %s) AS similarity
                FROM agent_memory
                WHERE namespace = %s
                  AND user_id = %s
                  AND tenant_id = %s
                  AND owner_role = %s
                  AND embedding_key = %s
                  AND deleted_at IS NULL
                  AND (
                      expires_at IS NULL
                      OR expires_at > NOW()
                  )
            )
            SELECT *
            FROM ranked
            WHERE similarity >= %s
            ORDER BY similarity DESC, memory_id
            LIMIT %s
            """,
            (
                vector,
                *owner_params(user),
                embedding_key(),
                min_similarity,
                top_k,
            ),
        ).fetchall()


def update_memory(
    user: Principal,
    memory_id: str,
    text: str,
    expected_version: int,
    ttl_days: int | None = None,
) -> dict:

    text = validate_memory(text, ttl_days)

    if type(expected_version) is not int or expected_version < 1:
        raise MemoryStoreError("invalid_memory_version")

    # При изменении текста пересчитываем его эмбеддинг.
    vector = embed_documents([text])[0]

    with memory_connection() as conn:

        row = conn.execute(
            """
            UPDATE agent_memory
            SET text = %s,
                embedding = %s,
                embedding_key = %s,
                version = version + 1,
                updated_at = NOW(),
                expires_at =
                    NOW() + %s::integer * INTERVAL '1 day'
            WHERE namespace = %s
              AND user_id = %s
              AND tenant_id = %s
              AND owner_role = %s
              AND memory_id = %s
              AND version = %s
              AND deleted_at IS NULL
              AND (
                  expires_at IS NULL
                  OR expires_at > NOW()
              )
            RETURNING
                memory_id,
                text,
                version,
                created_at,
                updated_at,
                expires_at
            """,
            (
                text,
                vector,
                embedding_key(),
                ttl_days,
                *owner_params(user),
                memory_id,
                expected_version,
            ),
        ).fetchone()

        if row is not None:
            return row

        existing = conn.execute(
            """
            SELECT version
            FROM agent_memory
            WHERE namespace = %s
              AND user_id = %s
              AND tenant_id = %s
              AND owner_role = %s
              AND memory_id = %s
              AND deleted_at IS NULL
              AND (
                  expires_at IS NULL
                  OR expires_at > NOW()
              )
            """,
            (
                *owner_params(user),
                memory_id,
            ),
        ).fetchone()

        if existing is None:
            raise MemoryStoreError("memory_unavailable")

        raise MemoryStoreError("memory_version_conflict")


def delete_memory(
    user: Principal,
    memory_id: str,
) -> bool:

    with memory_connection() as conn:

        row = conn.execute(
            """
            UPDATE agent_memory SET deleted_at = NOW(), version = version + 1, updated_at = NOW()
            WHERE namespace = %s
              AND user_id = %s
              AND tenant_id = %s
              AND owner_role = %s
              AND memory_id = %s
              AND deleted_at IS NULL
            RETURNING memory_id
            """,
            (
                *owner_params(user),
                memory_id,
            ),
        ).fetchone()

    return row is not None