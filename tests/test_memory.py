from uuid import uuid4

import numpy as np
import psycopg
import pytest

from nimbusdesk.api.auth import Principal
from nimbusdesk.config import load_config
from nimbusdesk.storage import memory
from tools.init_agent_storage import init_agent_storage
import json

import httpx

from nimbusdesk.api.main import app as agent_app
from nimbusdesk.api.auth import get_principal
from nimbusdesk.agent.llm import OllamaClient
from nimbusdesk.agent.service import process_message
from nimbusdesk.agent import memory_context


def fake_vector(text: str):
    """Детерминированные эмбеддинги для тестирования."""

    vector = np.zeros(384, dtype=np.float32)

    text = text.lower()

    if "русск" in text or "язык" in text:
        vector[0] = 1.0

    elif "почт" in text or "уведомлен" in text:
        vector[1] = 1.0

    else:
        vector[2] = 1.0

    return vector


@pytest.fixture
def user(monkeypatch):

    init_agent_storage()

    namespace = f"test-{uuid4().hex}"

    monkeypatch.setattr(
        memory,
        "embed_documents",
        lambda texts: [
            fake_vector(text) for text in texts
        ],
    )

    monkeypatch.setattr(
        memory,
        "embed_query",
        fake_vector,
    )

    principal = Principal(
        namespace,
        "alice",
        "aurora",
        "user",
    )

    yield principal

    config = load_config()

    with psycopg.connect(config.database.url) as conn:
        conn.execute(
            """
            DELETE FROM agent_memory
            WHERE namespace = %s
            """,
            (namespace,),
        )

        conn.execute(
            """
            DELETE FROM agent_sessions
            WHERE namespace = %s
            """,
            (namespace,),
        )

def test_create_and_list(user):

    item = memory.create_memory(
        user,
        "Предпочитаю инструкции на русском языке",
    )

    assert item["memory_id"]
    assert item["version"] == 1

    items = memory.list_memories(user)

    assert len(items) == 1
    assert items[0]["memory_id"] == item["memory_id"]


def test_semantic_search(user):

    item = memory.create_memory(
        user,
        "Предпочитаю русский язык",
    )

    memory.create_memory(
        user,
        "Предпочитаю уведомления по почте",
    )

    results = memory.search_memory(
        user,
        "Какой язык я предпочитаю?",
    )

    assert len(results) == 1
    assert results[0]["memory_id"] == item["memory_id"]


def test_memory_update(user):

    item = memory.create_memory(
        user,
        "Предпочитаю русский язык",
    )

    updated = memory.update_memory(
        user,
        item["memory_id"],
        "Предпочитаю уведомления по почте",
        expected_version=1,
    )

    assert updated["version"] == 2

    assert memory.search_memory(
        user,
        "Какой язык я предпочитаю?",
    ) == []

    results = memory.search_memory(
        user,
        "Уведомления",
    )

    assert len(results) == 1
    assert results[0]["version"] == 2


def test_stale_version(user):

    item = memory.create_memory(
        user,
        "Предпочитаю русский язык",
    )

    memory.update_memory(
        user,
        item["memory_id"],
        "Предпочитаю уведомления по почте",
        expected_version=1,
    )

    with pytest.raises(
        memory.MemoryStoreError,
        match="memory_version_conflict",
    ):
        memory.update_memory(
            user,
            item["memory_id"],
            "Предпочитаю краткие ответы",
            expected_version=1,
        )


def test_memory_deletion(user):

    item = memory.create_memory(
        user,
        "Предпочитаю русский язык",
    )

    assert memory.delete_memory(
        user,
        item["memory_id"],
    )

    assert memory.list_memories(user) == []

    assert memory.search_memory(
        user,
        "Язык",
    ) == []

    assert not memory.delete_memory(
        user,
        item["memory_id"],
    )


def test_expired_memory(user):

    item = memory.create_memory(
        user,
        "Предпочитаю русский язык",
        ttl_days=1,
    )

    config = load_config()

    with psycopg.connect(config.database.url) as conn:
        conn.execute(
            """
            UPDATE agent_memory
            SET expires_at = NOW() - INTERVAL '1 minute'
            WHERE namespace = %s
              AND memory_id = %s
            """,
            (
                user.namespace,
                item["memory_id"],
            ),
        )

    assert memory.list_memories(user) == []
    assert memory.search_memory(user, "Язык") == []


@pytest.mark.parametrize(
    "identity",
    [
        "other_user",
        "other_tenant",
        "other_namespace",
        "other_role",
    ],
)
def test_memory_isolation(user, identity):

    item = memory.create_memory(
        user,
        "Предпочитаю русский язык",
    )

    identities = {
        "other_user": Principal(
            user.namespace,
            "anton",
            "aurora",
            "user",
        ),
        "other_tenant": Principal(
            user.namespace,
            "boris",
            "borealis",
            "user",
        ),
        "other_namespace": Principal(
            f"test-{uuid4().hex}",
            "alice",
            "aurora",
            "user",
        ),
        "other_role": Principal(
            user.namespace,
            "alice",
            "aurora",
            "operator",
        ),
    }

    other_user = identities[identity]

    assert memory.list_memories(other_user) == []

    assert memory.search_memory(
        other_user,
        "Язык",
    ) == []

    assert not memory.delete_memory(
        other_user,
        item["memory_id"],
    )

    with pytest.raises(
        memory.MemoryStoreError,
        match="memory_unavailable",
    ):
        memory.update_memory(
            other_user,
            item["memory_id"],
            "Изменённая запись",
            expected_version=1,
        )


def test_incompatible_embedding(user):

    item = memory.create_memory(
        user,
        "Предпочитаю русский язык",
    )

    config = load_config()

    with psycopg.connect(config.database.url) as conn:
        conn.execute(
            """
            UPDATE agent_memory
            SET embedding_key = 'old-model@old-revision'
            WHERE namespace = %s
              AND memory_id = %s
            """,
            (
                user.namespace,
                item["memory_id"],
            ),
        )

    assert memory.search_memory(user, "Язык") == []

    assert len(memory.list_memories(user)) == 1

@pytest.mark.asyncio
async def test_memory_api(user, monkeypatch):

    monkeypatch.setitem(
        agent_app.dependency_overrides,
        get_principal,
        lambda: user,
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=agent_app),
        base_url="http://agent",
    ) as client:

        created = await client.post(
            "/memory",
            json={
                "text": "Предпочитаю русский язык",
            },
        )

        assert created.status_code == 201

        item = created.json()
        memory_id = item["memory_id"]

        listed = await client.get("/memory")

        assert len(listed.json()["items"]) == 1

        searched = await client.post(
            "/memory/search",
            json={"query": "Язык"},
        )

        assert len(searched.json()["items"]) == 1

        updated = await client.put(
            f"/memory/{memory_id}",
            json={
                "text": "Предпочитаю уведомления по почте",
                "expected_version": 1,
            },
        )

        assert updated.status_code == 200
        assert updated.json()["version"] == 2

        deleted = await client.delete(
            f"/memory/{memory_id}"
        )

        assert deleted.status_code == 200

        listed = await client.get("/memory")

        assert listed.json()["items"] == []

@pytest.mark.asyncio
async def test_memory_requires_auth():

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=agent_app),
        base_url="http://agent",
    ) as client:

        response = await client.get("/memory")

    assert response.status_code in (401, 403)

@pytest.mark.asyncio
async def test_memory_between_sessions(
    user,
    monkeypatch,
):
    captured = []

    async def fake_chat(
        self,
        messages,
        tools=None,
    ):
        captured.append(messages[-1]["content"])

        return {
            "model": "qwen3:8b",
            "message": {
                "role": "assistant",
                "content": "Тестовый ответ.",
            },
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 30,
            "eval_count": 5,
        }

    monkeypatch.setattr(
        OllamaClient,
        "chat",
        fake_chat,
    )

    item = memory.create_memory(
        user,
        "Предпочитаю русский язык",
    )

    first = await process_message(
        user=user,
        token="test-token",
        session_id=str(uuid4()),
        request_id=str(uuid4()),
        query="Какой язык я предпочитаю?",
    )

    assert first["status"] == "ok"

    first_context = json.loads(captured[-1])

    assert first_context["retrieved_memory"][0]["memory_id"] == (
        item["memory_id"]
    )

    second = await process_message(
        user=user,
        token="test-token",
        session_id=str(uuid4()),
        request_id=str(uuid4()),
        query="Какой язык я предпочитаю?",
    )

    assert second["status"] == "ok"

    assert second["memory_trace"]["selected"][0]["memory_id"] == (
        item["memory_id"]
    )

    memory.delete_memory(
        user,
        item["memory_id"],
    )

    third = await process_message(
        user=user,
        token="test-token",
        session_id=str(uuid4()),
        request_id=str(uuid4()),
        query="Какой язык я предпочитаю?",
    )

    assert third["status"] == "ok"
    assert third["memory_trace"]["selected"] == []

    assert "не найдена" in third["answer"]

    # После удаления памяти модель не должна вызываться
    assert len(captured) == 2

@pytest.mark.asyncio
async def test_memory_unavailable(user, monkeypatch):

    def failed_search(*args, **kwargs):
        raise ConnectionError("Memory unavailable")

    monkeypatch.setattr(
        memory_context,
        "search_memory",
        failed_search,
    )

    records, trace = (
        await memory_context.retrieve_memory_context(
            user,
            "Какой язык я предпочитаю?",
        )
    )

    assert records == []
    assert trace["status"] == "unavailable"
    assert trace["selected"] == []