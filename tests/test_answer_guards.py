import pytest

from nimbusdesk.api.auth import Principal
from nimbusdesk.agent import runner
from nimbusdesk.agent.runner import SupportAgent
from nimbusdesk.agent.tools import AgentTools, ToolResult
from nimbusdesk.agent.llm import OllamaClient
from nimbusdesk.agent.answer_guards import (
    parse_ticket_lookup,
)
from nimbusdesk.agent.answer_guards import (
    resolve_ticket_lookup,
)


@pytest.fixture
def agent(monkeypatch):

    async def empty_memory(user, query):
        return [], {
            "status": "ok",
            "selected": [],
            "duration_ms": 0.0,
        }

    async def forbidden_llm(*args, **kwargs):
        pytest.fail(
            "LLM should not be called for this request"
        )

    monkeypatch.setattr(
        runner,
        "retrieve_memory_context",
        empty_memory,
    )

    monkeypatch.setattr(
        OllamaClient,
        "chat",
        forbidden_llm,
    )

    user = Principal(
        "default",
        "alice",
        "aurora",
        "user",
    )

    return SupportAgent(user, "test-token")


@pytest.mark.asyncio
async def test_missing_memory_answer(agent):

    result = await agent.run(
        "Какой язык ответов я предпочитаю?"
    )

    assert result.status == "ok"
    assert "не найдена" in result.answer
    assert result.llm_calls == []


@pytest.mark.asyncio
async def test_unavailable_memory_answer(
    agent,
    monkeypatch,
):

    async def failed_memory(user, query):
        return [], {
            "status": "unavailable",
            "selected": [],
        }

    monkeypatch.setattr(
        runner,
        "retrieve_memory_context",
        failed_memory,
    )

    result = await agent.run(
        "Какой язык ответов я предпочитаю?"
    )

    assert result.status == "memory_unavailable"
    assert result.llm_calls == []


@pytest.mark.asyncio
async def test_ticket_status_lookup(
    agent,
    monkeypatch,
):

    async def fake_execute(self, name, arguments):

        assert name == "get_ticket"
        assert arguments == {"ticket_id": "T100"}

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

    result = await agent.run(
        "Какой статус моего обращения T100?"
    )

    assert result.status == "ok"
    assert "open" in result.answer
    assert len(result.tool_calls) == 1
    assert result.llm_calls == []


@pytest.mark.asyncio
async def test_ticket_not_found(
    agent,
    monkeypatch,
):

    async def fake_execute(self, name, arguments):

        assert name == "get_ticket"
        assert arguments == {"ticket_id": "T200"}

        return ToolResult(
            data={
                "ok": False,
                "error": "domain_request_failed",
                "status_code": 404,
            },
            trace={
                "tool": name,
                "ok": False,
            },
        )

    monkeypatch.setattr(
        AgentTools,
        "execute",
        fake_execute,
    )

    result = await agent.run(
        "Покажи мне информацию об обращении T200."
    )

    assert result.status == "ok"
    assert "не найдено" in result.answer
    assert len(result.tool_calls) == 1
    assert result.llm_calls == []


@pytest.mark.asyncio
async def test_ticket_domain_failure(
    agent,
    monkeypatch,
):

    async def fake_execute(self, name, arguments):

        return ToolResult(
            data={
                "ok": False,
                "error": "domain_unavailable",
            },
            trace={
                "tool": name,
                "ok": False,
            },
        )

    monkeypatch.setattr(
        AgentTools,
        "execute",
        fake_execute,
    )

    result = await agent.run(
        "Какой статус моего обращения T100?"
    )

    assert result.status == "domain_error"
    assert "не найдено" not in result.answer
    assert len(result.tool_calls) == 1


def test_compound_query_not_intercepted():

    query = (
        "Покажи информацию об обращении T100 "
        "и создай новое обращение."
    )

    assert parse_ticket_lookup(query) is None

def test_ticket_followup():

    history = [
        {
            "role": "user",
            "content": "Какой статус моего обращения T100?",
        },
        {
            "role": "assistant",
            "content": "Статус обращения T100: open.",
        },
    ]

    result = resolve_ticket_lookup(
        "А какой у него приоритет?",
        history,
    )

    assert result == ("T100", "приоритет")


def test_ticket_followup_without_history():

    result = resolve_ticket_lookup(
        "А какой у него приоритет?",
        [],
    )

    assert result is None


def test_ticket_followup_after_topic_change():

    history = [
        {
            "role": "user",
            "content": "Какой статус моего обращения T100?",
        },
        {
            "role": "assistant",
            "content": "Статус обращения T100: open.",
        },
        {
            "role": "user",
            "content": "Какой у меня тариф?",
        },
        {
            "role": "assistant",
            "content": "Ваш тариф Team.",
        },
    ]

    result = resolve_ticket_lookup(
        "А какой у него приоритет?",
        history,
    )

    assert result is None

