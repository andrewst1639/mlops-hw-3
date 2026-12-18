from time import perf_counter

import psycopg
from psycopg.rows import dict_row
from pgvector.psycopg import register_vector

from nimbusdesk.agent.embeddings import embed_query
from nimbusdesk.agent.reranking import rerank_documents
from nimbusdesk.api.auth import Principal
from nimbusdesk.config import load_config
from nimbusdesk.agent.guard import filter_candidates

def search_knowledge(
    query: str,
    user: Principal,
) -> dict:
    started = perf_counter()

    config = load_config()
    retrieval = config.agent.retrieval

    query_vector = embed_query(query)

    with psycopg.connect(
        config.database.url,
        row_factory=dict_row,
        connect_timeout=3,
    ) as conn:
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ

        register_vector(conn)

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT fingerprint
                FROM knowledge_index
                WHERE namespace = %s
                """,
                (user.namespace,),
            )

            index = cur.fetchone()

            if index is None:
                raise RuntimeError("Knowledge index is unavailable")

            # Фильтрация по актуальности и доступу выполняется в БД
            cur.execute(
                """
                SELECT
                    d.document_id,
                    d.version,
                    d.title,
                    d.scope,
                    d.tenant_id,
                    d.source_kind,
                    c.chunk_id,
                    c.text,
                    1 - (c.embedding <=> %s) AS similarity
                FROM knowledge_chunks AS c
                JOIN knowledge_documents AS d
                    USING (namespace, document_id, version)
                WHERE d.namespace = %s
                  AND d.status = 'current'
                  AND (
                      d.scope = 'public'
                      OR (
                          d.tenant_id = %s
                          AND (
                              d.scope = 'tenant'
                              OR (
                                  d.scope = 'operator'
                                  AND %s = 'operator'
                              )
                          )
                      )
                  )
                ORDER BY similarity DESC,
                         d.document_id,
                         d.version,
                         c.chunk_id
                LIMIT %s
                """,
                (
                    query_vector,
                    user.namespace,
                    user.tenant_id,
                    user.role,
                    retrieval.candidate_pool_size,
                ),
            )

            candidates = cur.fetchall()

    allowed, guard_decisions = filter_candidates(candidates)

    if retrieval.rerank:
        ranked = rerank_documents(query, allowed)
    else:
        ranked = allowed

    selected = ranked[:retrieval.top_k]

    return {
        "query": query,
        "config": config.agent.name,
        "index_version": index["fingerprint"],
        "filters": {
            "status": "current",
            "tenant_id": user.tenant_id,
            "role": user.role,
        },
        "candidates": candidates,
        "selected": selected,
        "duration_ms": round(
            (perf_counter() - started) * 1000, 2
        ),
        "guard_decisions": guard_decisions,
    }
