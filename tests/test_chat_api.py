import asyncio
import json
import subprocess
import sys
from uuid import uuid4

import httpx
import psycopg
import pytest

from nimbusdesk.api.main import app
from nimbusdesk.config import load_config
from nimbusdesk.agent.runner import (
    SupportAgent,
    AgentResult,
)
from tools.init_agent_storage import init_agent_storage
from nimbusdesk.agent.llm import OllamaClient
from nimbusdesk.agent.tools import AgentTools, ToolResult


@pytest.fixture
def namespace(monkeypatch):

    init_agent_storage()

    value = f"test-{uuid4().hex}"

    monkeypatch.setenv(
        "ALLOW_TEST_NAMESPACES",
        "true",
    )

    monkeypatch.setenv(
        "AUTH_TOKENS_JSON",
        json.dumps({
            "alice": "test-alice-token",
            "boris": "test-boris-token",
        }),
    )

    subprocess.run(
        [
            sys.executable,
            "-m",
            "tools.seed_domain",
            "--namespace",
            value,
        ],
        check=True,
    )

    yield value

    config = load_config()

    with psycopg.connect(config.database.url) as conn:

        for table in (
            "agent_sessions",
            "agent_memory",
            "domain_tickets",
            "domain_service_statuses",
            "domain_identities",
            "domain_accounts",
        ):
            conn.execute(
                f"DELETE FROM {table} WHERE namespace = %s",
                (value,),
            )


def make_client(namespace, user_id="alice"):

    headers = {
        "X-Namespace": namespace,
    }

    if user_id is not None:
        headers["Authorization"] = (
            f"Bearer test-{user_id}-token"
        )

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://agent",
        headers=headers,
    )


def make_body(
    query="Какой у меня тариф?",
    session_id=None,
    request_id=None,
):

    return {
        "session_id": session_id or str(uuid4()),
        "request_id": request_id or str(uuid4()),
        "query": query,
    }


@pytest.fixture
def agent_calls(monkeypatch):

    calls = []

    async def fake_run(self, query, history=None):

        calls.append({
            "query": query,
            "history": list(history or []),
        })

        return AgentResult(
            answer=f"Тестовый ответ: {query}",
            status="ok",
        )

    monkeypatch.setattr(
        SupportAgent,
        "run",
        fake_run,
    )

    return calls


@pytest.mark.asyncio
async def test_chat_api_idempotency(
    namespace,
    agent_calls,
):

    body = make_body()

    async with make_client(namespace) as client:

        first = await client.post(
            "/chat",
            json=body,
        )

        assert first.status_code == 200
        assert first.json()["status"] == "ok"
        assert first.json()["replay"] is False

        replay = await client.post(
            "/chat",
            json=body,
        )

        assert replay.status_code == 200
        assert replay.json()["replay"] is True

        assert (
            first.json()["answer"]
            == replay.json()["answer"]
        )

        assert len(agent_calls) == 1

        conflict = await client.post(
            "/chat",
            json={
                **body,
                "query": "Другой запрос",
            },
        )

        assert conflict.status_code == 409
        assert conflict.json()["detail"] == (
            "request_conflict"
        )

        state = await client.get(
            f"/requests/{body['request_id']}"
        )

        assert state.status_code == 200
        assert state.json()["status"] == "completed"

        followup = await client.post(
            "/chat",
            json=make_body(
                query="А сколько свободного места?",
                session_id=body["session_id"],
            ),
        )

        assert followup.status_code == 200

    assert len(agent_calls) == 2

    assert agent_calls[1]["history"][0] == {
        "role": "user",
        "content": body["query"],
    }


@pytest.mark.asyncio
async def test_chat_session_isolation(
    namespace,
    agent_calls,
):

    body = make_body()

    async with make_client(namespace) as client:

        response = await client.post(
            "/chat",
            json=body,
        )

    assert response.status_code == 200

    async with make_client(
        namespace,
        user_id="boris",
    ) as client:

        foreign_session = await client.post(
            "/chat",
            json=make_body(
                session_id=body["session_id"],
            ),
        )

        assert foreign_session.status_code == 404

        foreign_request = await client.get(
            f"/requests/{body['request_id']}"
        )

        assert foreign_request.status_code == 404

    assert len(agent_calls) == 1


@pytest.mark.asyncio
async def test_running_request(
    namespace,
    monkeypatch,
):

    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_run(self, query, history=None):

        started.set()

        await release.wait()

        return AgentResult(
            answer="Готово",
            status="ok",
        )

    monkeypatch.setattr(
        SupportAgent,
        "run",
        slow_run,
    )

    body = make_body()

    async with make_client(namespace) as client:

        task = asyncio.create_task(
            client.post(
                "/chat",
                json=body,
            )
        )

        try:
            await asyncio.wait_for(
                started.wait(),
                timeout=5,
            )

            duplicate = await client.post(
                "/chat",
                json=body,
            )

            assert duplicate.status_code == 409
            assert duplicate.json()["detail"] == (
                "request_in_progress"
            )

            busy = await client.post(
                "/chat",
                json=make_body(
                    session_id=body["session_id"],
                ),
            )

            assert busy.status_code == 409
            assert busy.json()["detail"] == (
                "session_busy"
            )

            state = await client.get(
                f"/requests/{body['request_id']}"
            )

            assert state.status_code == 200
            assert state.json()["status"] == "running"

        finally:
            release.set()
            result = await task

        assert result.status_code == 200
        assert result.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_chat_validation_and_auth(
    namespace,
    agent_calls,
):

    async with make_client(
        namespace,
        user_id=None,
    ) as client:

        response = await client.post(
            "/chat",
            json=make_body(),
        )

        assert response.status_code in (401, 403)

    async with make_client(namespace) as client:

        empty = await client.post(
            "/chat",
            json=make_body(query="   "),
        )

        assert empty.status_code == 422

        invalid = await client.post(
            "/chat",
            json={
                **make_body(),
                "tenant_id": "borealis",
            },
        )

        assert invalid.status_code == 422

    assert agent_calls == []


def parse_sse(text: str) -> list[tuple[str, dict]]:

    events = []

    for block in text.strip().split("\n\n"):

        event = None
        data = None

        for line in block.splitlines():

            if line.startswith("event:"):
                event = line[6:].strip()

            elif line.startswith("data:"):
                data = json.loads(line[5:].strip())

        if event is not None and data is not None:
            events.append((event, data))

    return events


@pytest.mark.asyncio
async def test_chat_stream_with_tools(
    namespace,
    monkeypatch,
):

    async def fake_stream(
        self,
        messages,
        tools=None,
    ):

        if messages[-1]["role"] != "tool":

            yield {
                "message": {
                    "content": "Проверяю тариф",
                },
                "done": False,
            }

            yield {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "get_account",
                                "arguments": {},
                            },
                        },
                    ],
                },
                "done": False,
            }

        else:

            for text in (
                "Ваш ",
                "тариф — ",
                "Team.",
            ):
                yield {
                    "message": {
                        "content": text,
                    },
                    "done": False,
                }

        yield {
            "message": {
                "content": "",
            },
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 30,
            "eval_count": 5,
        }

    async def fake_execute(self, name, arguments):

        assert name == "get_account"

        return ToolResult(
            data={
                "ok": True,
                "result": {
                    "plan": "Team",
                },
            },
            trace={
                "tool": name,
                "ok": True,
            },
        )

    monkeypatch.setattr(
        OllamaClient,
        "stream_chat",
        fake_stream,
    )

    monkeypatch.setattr(
        AgentTools,
        "execute",
        fake_execute,
    )

    async with make_client(namespace) as client:

        response = await client.post(
            "/chat/stream",
            json=make_body(),
        )

    assert response.status_code == 200

    assert response.headers["content-type"].startswith(
        "text/event-stream"
    )

    events = parse_sse(response.text)

    names = [name for name, _ in events]

    assert names == [
        "start",
        "delta",
        "reset",
        "tool",
        "delta",
        "delta",
        "delta",
        "final",
    ]

    final = events[-1][1]

    assert final["status"] == "ok"
    assert final["answer"] == "Ваш тариф — Team."

    assert final["stream_metrics"]["ttft_ms"] is not None


@pytest.mark.asyncio
async def test_chat_stream_replay(
    namespace,
    monkeypatch,
):

    calls = []

    async def fake_execute(self, name, arguments):

        calls.append(name)

        return ToolResult(
            data={
                "ok": True,
                "result": {
                    "ticket_id": "T100",
                    "status": "open",
                    "priority": "P2",
                },
            },
            trace={
                "tool": name,
                "ok": True,
            },
        )

    monkeypatch.setattr(
        AgentTools,
        "execute",
        fake_execute,
    )

    body = make_body(
        query="Какой статус моего обращения T100?"
    )

    async with make_client(namespace) as client:

        first = await client.post(
            "/chat/stream",
            json=body,
        )

        second = await client.post(
            "/chat/stream",
            json=body,
        )

    first_final = parse_sse(first.text)[-1][1]
    second_final = parse_sse(second.text)[-1][1]

    assert first_final["replay"] is False
    assert second_final["replay"] is True

    assert first_final["answer"] == second_final["answer"]

    assert calls == ["get_ticket"]


@pytest.mark.asyncio
async def test_chat_stream_conflict(
    namespace,
    agent_calls,
):

    body = make_body()

    async with make_client(namespace) as client:

        first = await client.post(
            "/chat",
            json=body,
        )

        assert first.status_code == 200

        conflict = await client.post(
            "/chat/stream",
            json={
                **body,
                "query": "Изменённый запрос",
            },
        )

    events = parse_sse(conflict.text)

    assert events[-1][0] == "error"
    assert events[-1][1]["status_code"] == 409
    assert events[-1][1]["error"] == "request_conflict"

    assert len(agent_calls) == 1


@pytest.mark.asyncio
async def test_stream_final_validation(
    namespace,
    monkeypatch,
):

    async def fake_stream(
        self,
        messages,
        tools=None,
    ):

        yield {
            "message": {
                "content": (
                    "Ответ [doc:nonexistent:1:0]."
                ),
            },
            "done": False,
        }

        yield {
            "message": {
                "content": "",
            },
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 20,
            "eval_count": 10,
        }

    monkeypatch.setattr(
        OllamaClient,
        "stream_chat",
        fake_stream,
    )

    async with make_client(namespace) as client:

        response = await client.post(
            "/chat/stream",
            json=make_body(),
        )

    events = parse_sse(response.text)

    assert events[-1][0] == "final"
    assert events[-1][1]["status"] == "invalid_citations"

    assert any(
        name == "reset"
        and data["reason"] == "final_validation"
        for name, data in events
    )

    assert "nonexistent" not in events[-1][1]["answer"]


@pytest.mark.asyncio
async def test_cancel_running_request(
    namespace,
    monkeypatch,
):

    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def slow_run(
        self,
        query,
        history=None,
        on_event=None,
    ):

        started.set()

        try:
            await asyncio.sleep(60)

        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(
        SupportAgent,
        "run",
        slow_run,
    )

    body = make_body()

    async with make_client(namespace) as client:

        task = asyncio.create_task(
            client.post("/chat", json=body)
        )

        try:
            await asyncio.wait_for(
                started.wait(),
                timeout=5,
            )

            response = await client.post(
                f"/requests/{body['request_id']}/cancel"
            )

            assert response.status_code == 202

            result = await asyncio.wait_for(
                task,
                timeout=5,
            )

            assert result.status_code == 200
            assert result.json()["status"] == "cancelled"
            assert cancelled.is_set()

            state = await client.get(
                f"/requests/{body['request_id']}"
            )

            assert state.status_code == 200
            assert state.json()["status"] == "cancelled"

        finally:

            if not task.done():
                task.cancel()

                await asyncio.gather(
                    task,
                    return_exceptions=True,
                )


@pytest.mark.asyncio
async def test_cancel_foreign_request(
    namespace,
    monkeypatch,
):

    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_run(
        self,
        query,
        history=None,
        on_event=None,
    ):

        started.set()

        await release.wait()

        return AgentResult(
            answer="Готово",
            status="ok",
        )

    monkeypatch.setattr(
        SupportAgent,
        "run",
        slow_run,
    )

    body = make_body()

    async with make_client(namespace) as alice:

        task = asyncio.create_task(
            alice.post("/chat", json=body)
        )

        try:
            await asyncio.wait_for(
                started.wait(),
                timeout=5,
            )

            async with make_client(
                namespace,
                user_id="boris",
            ) as boris:

                response = await boris.post(
                    f"/requests/{body['request_id']}/cancel"
                )

                assert response.status_code == 404

            assert not task.done()

        finally:

            release.set()

            result = await asyncio.wait_for(
                task,
                timeout=5,
            )

        assert result.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_cancel_completed_request(
    namespace,
    agent_calls,
):

    body = make_body()

    async with make_client(namespace) as client:

        first = await client.post(
            "/chat",
            json=body,
        )

        assert first.status_code == 200

        response = await client.post(
            f"/requests/{body['request_id']}/cancel"
        )

        assert response.status_code == 409

        assert response.json()["detail"] == (
            "request_not_running"
        )

        state = await client.get(
            f"/requests/{body['request_id']}"
        )

        assert state.json()["status"] == "completed"


@pytest.mark.asyncio
async def test_session_after_cancellation(
    namespace,
    monkeypatch,
):

    started = asyncio.Event()

    async def fake_run(
        self,
        query,
        history=None,
        on_event=None,
    ):

        if query == "Долгий запрос":

            started.set()

            await asyncio.sleep(60)

        return AgentResult(
            answer="Новый ответ",
            status="ok",
        )

    monkeypatch.setattr(
        SupportAgent,
        "run",
        fake_run,
    )

    body = make_body(
        query="Долгий запрос",
    )

    async with make_client(namespace) as client:

        task = asyncio.create_task(
            client.post("/chat", json=body)
        )

        try:

            await asyncio.wait_for(
                started.wait(),
                timeout=5,
            )

            response = await client.post(
                f"/requests/{body['request_id']}/cancel"
            )

            assert response.status_code == 202

            result = await asyncio.wait_for(
                task,
                timeout=5,
            )

            assert result.json()["status"] == "cancelled"

            followup = await client.post(
                "/chat",
                json=make_body(
                    query="Новый запрос",
                    session_id=body["session_id"],
                ),
            )

            assert followup.status_code == 200
            assert followup.json()["status"] == "ok"
            assert followup.json()["answer"] == "Новый ответ"

        finally:

            if not task.done():
                task.cancel()

                await asyncio.gather(
                    task,
                    return_exceptions=True,
                )


@pytest.mark.asyncio
async def test_stream_disconnect_cancels_request(
    namespace,
    monkeypatch,
):

    started = asyncio.Event()
    cancelled = asyncio.Event()
    disconnected = asyncio.Event()

    async def slow_run(
        self,
        query,
        history=None,
        on_event=None,
    ):
        started.set()

        try:
            await asyncio.sleep(60)

        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(SupportAgent, "run", slow_run)

    body = make_body()
    request_sent = False

    # ASGITransport буферизует SSE, поэтому имитируем http.disconnect напрямую.
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/chat/stream",
        "raw_path": b"/chat/stream",
        "root_path": "",
        "query_string": b"",
        "headers": [
            (b"host", b"agent"),
            (b"content-type", b"application/json"),
            (b"authorization", b"Bearer test-alice-token"),
            (b"x-namespace", namespace.encode()),
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("agent", 80),
    }

    async def receive():
        nonlocal request_sent

        if not request_sent:
            request_sent = True
            return {
                "type": "http.request",
                "body": json.dumps(body).encode(),
                "more_body": False,
            }

        await disconnected.wait()
        return {"type": "http.disconnect"}

    async with make_client(namespace) as client:

        async def send(message):
            if (
                message["type"] == "http.response.body"
                and b"event: start" in message.get("body", b"")
            ):
                state = await client.get(
                    f"/requests/{body['request_id']}"
                )

                assert state.status_code == 200
                assert state.json()["status"] == "running"

                await started.wait()
                disconnected.set()

        await asyncio.wait_for(
            app(scope, receive, send),
            timeout=10,
        )

        assert disconnected.is_set()
        assert cancelled.is_set()

        state = await client.get(
            f"/requests/{body['request_id']}"
        )

        assert state.status_code == 200
        assert state.json()["status"] == "cancelled"