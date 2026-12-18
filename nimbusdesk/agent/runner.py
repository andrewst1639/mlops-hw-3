import json
import hashlib
from collections import Counter
from nimbusdesk.trace import record
import re
from dataclasses import dataclass, field
from time import perf_counter

from nimbusdesk.agent.llm import OllamaClient
from nimbusdesk.agent.prompts import SYSTEM_PROMPT
from nimbusdesk.agent.tool_schemas import get_tool_definitions
from nimbusdesk.agent.tools import AgentTools
from nimbusdesk.api.auth import Principal
from nimbusdesk.config import load_config
from nimbusdesk.agent.business_rules import check_upload_feasibility
from nimbusdesk.agent.memory_context import (
    MEMORY_POLICY,
    retrieve_memory_context,
    build_memory_message,
)
from nimbusdesk.agent.answer_guards import (
    check_memory_recall,
    resolve_ticket_lookup,
    build_ticket_answer,
)
from collections.abc import Awaitable, Callable

CITATION_PATTERN = re.compile(
    r"\[doc:([^:\]\s]+):([^:\]\s]+):(\d+)\]"
)

def remove_unverified_urls(answer: str) -> str:
    # Удаляем URL из Markdown-ссылок, сохраняя их название
    answer = re.sub(
        r"\[([^\]\n]+)\]\(\s*https?://[^\s)]+\s*\)",
        r"\1",
        answer,
        flags=re.IGNORECASE,
    )

    # Удаляем оставшиеся HTTP-ссылк
    answer = re.sub(
        r"https?://[^\s<>()\]]+",
        "[ссылка не подтверждена]",
        answer,
        flags=re.IGNORECASE,
    )

    return answer

EventSink = Callable[[str, dict], Awaitable[None]]

@dataclass
class AgentResult:
    answer: str
    status: str
    citations: list[dict] = field(default_factory=list)
    tool_calls: list[dict] = field(default_factory=list)
    llm_calls: list[dict] = field(default_factory=list)
    proposal: dict | None = None
    duration_ms: float = 0.0
    memory_trace: dict = field(default_factory=dict)


class SupportAgent:
    def __init__(
        self,
        user: Principal,
        token: str,
    ):
        cfg = load_config()

        self.llm = OllamaClient()
        self.tools = AgentTools(user, token)
        self.definitions = get_tool_definitions()

        self.max_steps = int(cfg.runtime.max_steps)
        self.max_tool_calls = int(cfg.runtime.max_tool_calls)
        self.max_context_chars = int(
            cfg.runtime.max_context_chars
        )
        self.max_repeated_tool_calls = int(cfg.runtime.max_repeated_tool_calls)
        self.max_output_tokens = int(cfg.runtime.max_output_tokens)
        self.user = user

    @staticmethod
    def _extract_citations(
        answer: str,
        documents: dict,
    ) -> list[dict]:
        citations = []
        seen = set()

        for match in CITATION_PATTERN.finditer(answer):
            key = (
                match.group(1),
                match.group(2),
                int(match.group(3)),
            )

            if key not in documents:
                raise ValueError("Invalid citation")

            if key not in seen:
                citations.append(documents[key])
                seen.add(key)

        return citations

    async def run(
        self,
        query: str,
        history: list[dict] | None = None,
        on_event: EventSink | None = None,
    ) -> AgentResult:
        start = perf_counter()
        memory_records, memory_trace = await retrieve_memory_context(
            self.user,
            query,
        )
        messages = [
            {
                "role": "system",
                "content": SYSTEM_PROMPT + "\n\n" + MEMORY_POLICY,
            },
            *(history or []),
            {
                "role": "user",
                "content": build_memory_message(
                    query,
                    memory_records,
                    memory_trace["status"],
                ),
            },
        ]

        record("memory", trace=memory_trace, context=memory_records)
        tool_calls = []
        tool_counts = Counter()
        cumulative_output = 0
        llm_calls = []
        documents = {}
        retrieved_documents = {}
        account_data = None

        def finish(
            answer: str,
            status: str,
            citations: list[dict] | None = None,
            proposal: dict | None = None,
        ) -> AgentResult:
            return AgentResult(
                answer=answer,
                status=status,
                citations=citations or [],
                tool_calls=tool_calls,
                llm_calls=llm_calls,
                proposal=proposal,
                duration_ms=round(
                    (perf_counter() - start) * 1000, 2
                ),
                memory_trace=memory_trace,
            )
        # Не позволяем модели угадывать отсутствующие
        # сохранённые предпочтения пользователя.
        memory_answer = check_memory_recall(
            query,
            memory_records,
            memory_trace["status"],
        )

        if memory_answer is not None:
            answer, status = memory_answer
            return finish(answer, status)

        ticket_lookup = resolve_ticket_lookup(
            query,
            history,
        )
        if ticket_lookup is not None:

            if self.max_tool_calls < 1:
                return finish(
                    "Превышено допустимое количество "
                    "вызовов инструментов.",
                    "tool_limit",
                )

            ticket_id, requested_field = ticket_lookup

            arguments = {"ticket_id": ticket_id}

            result = await self.tools.execute(
                "get_ticket",
                arguments,
            )

            record("tool", name="get_ticket", arguments=arguments, trace=result.trace, result=result.data)
            tool_calls.append({
                **result.trace,
                "arguments": arguments,
                "error": result.data.get("error"),
            })

            answer, status = build_ticket_answer(
                ticket_id,
                requested_field,
                result.data,
            )

            return finish(
                remove_unverified_urls(answer),
                status,
            )
        for step in range(self.max_steps):

            context_size = len(
                json.dumps(
                    messages + self.definitions,
                    ensure_ascii=False,
                )
            )

            if context_size > self.max_context_chars:
                return finish(
                    "Не удалось обработать запрос: "
                    "превышен размер контекста.",
                    "context_limit",
                )

            llm_start = perf_counter()
            record("llm_start", step=step+1, model=self.llm.model, digest=self.llm.digest,
                   prompt_version=hashlib.sha256((SYSTEM_PROMPT + MEMORY_POLICY).encode()).hexdigest(),
                   params=self.llm.options, context=messages, tools=self.definitions,
                   context_chars=context_size, cost=None, cost_reason="local_model_no_price")

            if on_event is None:

                response = await self.llm.chat(
                    messages,
                    tools=self.definitions,
                )

            else:

                async def on_text(fragment: str):

                    await on_event(
                        "delta",
                        {
                            "text": fragment,
                            "step": step + 1,
                            "provisional": True,
                        },
                    )

                response = await self.llm.collect_chat(
                    messages=messages,
                    tools=self.definitions,
                    on_text=on_text,
                )

            llm_calls.append({
                "step": step + 1,
                "model": self.llm.model,
                "digest": self.llm.digest,
                "input_tokens": response.get("prompt_eval_count"),
                "output_tokens": response.get("eval_count"),
                "done_reason": response.get("done_reason"),
                "ttft_ms": response.get("llm_ttft_ms"),
                "duration_ms": round(
                    (perf_counter() - llm_start) * 1000, 2
                ),
            })

            record("llm_end", **llm_calls[-1])
            cumulative_output += int(response.get("eval_count") or 0)
            if cumulative_output >= self.max_output_tokens:
                return finish("Превышен бюджет токенов ответа.", "generation_limit")

            if response.get("done_reason") == "length":
                return finish(
                    "Не удалось сформировать полный ответ.",
                    "generation_limit",
                )

            message = response["message"]
            requested_tools = message.get("tool_calls") or []
            if requested_tools and on_event is not None:

                await on_event(
                    "reset",
                    {
                        "step": step + 1,
                        "reason": "tool_call",
                    },
                )

            # Если модель не запрашивает инструменты,
            # считаем её сообщение итоговым ответом
            if not requested_tools:
                answer = message.get("content", "").strip()
                computed_answer = check_upload_feasibility(
                    query,
                    account_data,
                    list(retrieved_documents.values()),
                )

                if computed_answer is not None:
                    answer = computed_answer

                answer = remove_unverified_urls(answer)

                if not answer:
                    return finish(
                        "Не удалось сформировать ответ.",
                        "empty_response",
                    )

                try:
                    citations = self._extract_citations(
                        answer,
                        documents,
                    )

                except ValueError:
                    return finish(
                        "Не удалось проверить источник ответа.",
                        "invalid_citations",
                    )

                return finish(
                    answer,
                    "ok",
                    citations=citations,
                )

            if (
                len(tool_calls) + len(requested_tools)
                > self.max_tool_calls
            ):
                return finish(
                    "Превышено допустимое количество "
                    "вызовов инструментов.",
                    "tool_limit",
                )

            messages.append(message)

            for call in requested_tools:
                function = call.get("function", {})
                name = function.get("name")
                arguments = function.get("arguments", {})

                if not isinstance(name, str):
                    return finish(
                        "Модель сформировала некорректный вызов.",
                        "invalid_tool_call",
                    )

                call_key = (name, json.dumps(arguments, ensure_ascii=False, sort_keys=True))
                tool_counts[call_key] += 1
                if tool_counts[call_key] > self.max_repeated_tool_calls:
                    return finish("Превышен лимит повторных вызовов.", "tool_limit")
                result = await self.tools.execute(
                    name,
                    arguments,
                )
                if name == "get_account" and result.data.get("ok"):
                    account_data = result.data["result"]

                record("tool", name=name, arguments=arguments, trace=result.trace, result=result.data)
                tool_calls.append({
                    **result.trace,
                    "arguments": arguments,
                    "error": result.data.get("error"),
                })
                if on_event is not None:

                    await on_event(
                        "tool",
                        {
                            "name": name,
                            "ok": bool(result.data.get("ok")),
                            "step": step + 1,
                        },
                    )

                for doc in result.data.get("documents", []):
                    key = (
                        doc["document_id"],
                        str(doc["version"]),
                        doc["chunk_id"],
                    )

                    retrieved_documents[key] = doc

                    documents[key] = {
                        "document_id": doc["document_id"],
                        "version": str(doc["version"]),
                        "chunk_id": doc["chunk_id"],
                        "title": doc["title"],
                    }

                # Запрос на запись останавливает цикл
                if (
                    result.data.get("status")
                    == "confirmation_required"
                ):
                    proposal = result.data["proposal"]

                    answer = (
                        "Подготовлено обращение:\n"
                        f"Сервис: {proposal['service_id']}\n"
                        f"Тема: {proposal['subject']}\n"
                        f"Описание: {proposal['description']}\n"
                        f"Приоритет: {proposal['priority']}\n\n"
                        "Для создания обращения необходимо "
                        "ваше подтверждение."
                    )

                    return finish(
                        answer,
                        "confirmation_required",
                        proposal=proposal,
                    )

                # Передаём модели только результат инструмента
                messages.append({
                    "role": "tool",
                    "tool_name": name,
                    "content": json.dumps(
                        result.data,
                        ensure_ascii=False,
                    ),
                })

        return finish(
            "Не удалось завершить обработку запроса "
            "за допустимое количество шагов.",
            "step_limit",
        )