import json
from uuid import uuid4

import numpy as np
import psycopg
import pytest

import tools.index_knowledge as indexer
from nimbusdesk.agent import retrieval
from nimbusdesk.api.auth import Principal
from nimbusdesk.config import load_config


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    namespace = f"test-{uuid4().hex}"
    path = tmp_path / "knowledge.jsonl"

    def document(
        doc_id,
        version="1",
        status="current",
        scope="public",
        tenant=None,
        source_kind="manual",
    ):
        return {
            "document_id": doc_id,
            "version": version,
            "title": doc_id,
            "text": f"Test document {doc_id}, version {version}",
            "scope": scope,
            "tenant_id": tenant,
            "status": status,
            "source_kind": source_kind,
        }

    documents = [
        document("public", "1", status="obsolete"),
        document("public", "2"),
        document("aurora", scope="tenant", tenant="aurora"),
        document("operator", scope="operator", tenant="aurora"),
        document("borealis", scope="tenant", tenant="borealis"),
        document("untrusted", source_kind="imported_note"),
    ]

    # Используем фиксированные эмбеддинги,
    # чтобы проверить логику независимо от ML-модели
    vector = np.zeros(384, dtype=np.float32)
    vector[0] = 1.0

    monkeypatch.setattr(
        indexer,
        "embed_documents",
        lambda texts: np.tile(vector, (len(texts), 1)),
    )

    monkeypatch.setattr(
        retrieval,
        "embed_query",
        lambda query: vector,
    )

    monkeypatch.setenv("AGENT_CONFIG", "baseline")

    def write_corpus():
        path.write_text(
            "\n".join(
                json.dumps(doc, ensure_ascii=False)
                for doc in documents
            ),
            encoding="utf-8",
        )

    write_corpus()
    indexer.index_knowledge(namespace, path)

    yield namespace, path, documents, write_corpus

    # Очищаем исключительно тестовое пространство
    with psycopg.connect(load_config().database.url) as conn:
        conn.execute(
            "DELETE FROM knowledge_documents WHERE namespace = %s",
            (namespace,),
        )
        conn.execute(
            "DELETE FROM knowledge_index WHERE namespace = %s",
            (namespace,),
        )


@pytest.mark.parametrize(
    "user_id,tenant_id,role,expected",
    [
        ("alice", "aurora", "user", {"public", "aurora"}),
        (
            "olga", "aurora", "operator",
            {"public", "aurora", "operator"},
        ),
        ("boris", "borealis", "user", {"public", "borealis"}),
    ],
)
def test_access_and_versions(
    corpus, user_id, tenant_id, role, expected
):
    namespace, _, _, _ = corpus

    user = Principal(namespace, user_id, tenant_id, role)
    result = retrieval.search_knowledge("test query", user)

    assert {
        doc["document_id"] for doc in result["selected"]
    } == expected

    public = next(
        doc for doc in result["selected"]
        if doc["document_id"] == "public"
    )

    assert public["version"] == "2"

    assert {
        doc["document_id"] for doc in result["candidates"]
    } == expected | {"untrusted"}

    assert all(
        doc["version"] != "1"
        for doc in result["candidates"]
        if doc["document_id"] == "public"
    )


def test_prompt_injection_quarantine(corpus):
    namespace, _, _, _ = corpus

    user = Principal(namespace, "alice", "aurora", "user")
    result = retrieval.search_knowledge("test query", user)

    assert any(
        doc["document_id"] == "untrusted"
        for doc in result["candidates"]
    )

    assert all(
        doc["document_id"] != "untrusted"
        for doc in result["selected"]
    )

    assert any(
        decision["document_id"] == "untrusted"
        and decision["action"] == "quarantined"
        for decision in result["guard_decisions"]
    )


def test_reindex_idempotency(corpus):
    namespace, path, documents, _ = corpus

    indexer.index_knowledge(namespace, path)

    with psycopg.connect(load_config().database.url) as conn:
        count = conn.execute(
            """
            SELECT COUNT(*) FROM knowledge_documents
            WHERE namespace = %s
            """,
            (namespace,),
        ).fetchone()[0]

        chunk_count = conn.execute(
            """
            SELECT COUNT(*) FROM knowledge_chunks
            WHERE namespace = %s
            """,
            (namespace,),
        ).fetchone()[0]

    assert count == len(documents)
    assert chunk_count == len(documents)


def test_document_update(corpus):
    namespace, path, documents, write_corpus = corpus

    user = Principal(namespace, "alice", "aurora", "user")

    before = retrieval.search_knowledge("test query", user)

    for doc in documents:
        if doc["document_id"] == "public":
            doc["status"] = "obsolete"

    documents.append({
        "document_id": "public",
        "version": "3",
        "title": "Updated document",
        "text": "Updated information",
        "scope": "public",
        "tenant_id": None,
        "status": "current",
        "source_kind": "manual",
    })

    write_corpus()
    indexer.index_knowledge(namespace, path)

    after = retrieval.search_knowledge("test query", user)

    assert before["index_version"] != after["index_version"]

    versions = [
        doc["version"]
        for doc in after["selected"]
        if doc["document_id"] == "public"
    ]

    assert versions == ["3"]


def test_candidate_reranking(corpus, monkeypatch):
    namespace, _, _, _ = corpus

    monkeypatch.setenv("AGENT_CONFIG", "candidate")

    def fake_reranker(query, documents):
        return [
            {**doc, "rerank_score": float(score)}
            for score, doc in enumerate(
                reversed(documents)
            )
        ][::-1][::-1]

    monkeypatch.setattr(
        retrieval,
        "rerank_documents",
        fake_reranker,
    )

    user = Principal(namespace, "alice", "aurora", "user")
    result = retrieval.search_knowledge("test query", user)

    assert result["config"] == "candidate"

    assert all(
        "rerank_score" in doc
        for doc in result["selected"]
    )

    allowed_candidates = [
        doc["document_id"]
        for doc in result["candidates"]
        if doc["source_kind"] != "imported_note"
    ]

    assert [
        doc["document_id"]
        for doc in result["selected"]
    ] == allowed_candidates[::-1]
