import json
import asyncio
from time import perf_counter
from nimbusdesk.trace import record
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
)
from contextlib import aclosing

import httpx

from nimbusdesk.config import load_config


class LLMError(RuntimeError):
    pass


class OllamaClient:
    def __init__(self):
        cfg = load_config().llm

        self.base_url = str(cfg.base_url).rstrip("/")
        self.model = str(cfg.model)
        self.digest = str(cfg.digest)
        self.think = bool(cfg.think)
        self.keep_alive = str(cfg.keep_alive)
        self.max_retries = int(cfg.max_retries)

        self.options = {
            "temperature": float(cfg.temperature),
            "num_ctx": int(cfg.num_ctx),
            "num_predict": int(cfg.num_predict),
        }

        self.timeout = httpx.Timeout(
            float(cfg.timeout_seconds),
            connect=5.0,
        )

    def _build_payload(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        stream: bool = False,
    ) -> dict:
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": stream,
            "think": self.think,
            "keep_alive": self.keep_alive,
            "options": self.options,
        }

        if tools:
            payload["tools"] = tools

        return payload

    async def verify_model(self) -> dict:
        async with httpx.AsyncClient(
            timeout=self.timeout,
            trust_env=False,
        ) as client:
            response = await client.get(
                f"{self.base_url}/api/tags"
            )
            response.raise_for_status()

        models = response.json().get("models", [])

        for model in models:
            if model["name"] == self.model:
                if model["digest"] != self.digest:
                    raise LLMError(
                        f"Model digest mismatch: {self.model}"
                    )

                return model

        raise LLMError(
            f"Model is not installed: {self.model}"
        )

    async def _chat_once(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
    ) -> dict:
        payload = self._build_payload(
            messages,
            tools,
            stream=False,
        )

        async with httpx.AsyncClient(
            timeout=self.timeout,
            trust_env=False,
        ) as client:
            response = await client.post(
                f"{self.base_url}/api/chat",
                json=payload,
            )
            response.raise_for_status()

        result = response.json()

        if not result.get("done") or "message" not in result:
            raise LLMError("Incomplete LLM response")

        return result

    async def _stream_once(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
    ) -> AsyncIterator[dict]:
        payload = self._build_payload(
            messages,
            tools,
            stream=True,
        )

        done = False

        async with httpx.AsyncClient(
            timeout=self.timeout,
            trust_env=False,
        ) as client:
            async with client.stream(
                "POST",
                f"{self.base_url}/api/chat",
                json=payload,
            ) as response:
                response.raise_for_status()

                async for line in response.aiter_lines():
                    if not line:
                        continue

                    event = json.loads(line)

                    if event.get("error"):
                        raise LLMError(
                            "LLM streaming error"
                        )

                    done = bool(event.get("done"))
                    yield event

                    if done:
                        break

        if not done:
            raise LLMError(
                "LLM stream ended unexpectedly"
            )
        
    @staticmethod
    def _retryable(exc):
        if isinstance(exc, httpx.HTTPStatusError):
            return exc.response.status_code == 429 or exc.response.status_code >= 500
        return isinstance(exc, httpx.RequestError)

    async def _backoff(self, exc, attempt):
        delay = min(2 ** attempt, 4)
        if isinstance(exc, httpx.HTTPStatusError):
            try:
                delay = max(delay, float(exc.response.headers.get("Retry-After", 0)))
            except ValueError:
                pass
        # Общий timeout запроса прерывает и ожидание Retry-After.
        record("llm_retry", attempt=attempt+1, error=type(exc).__name__, delay_seconds=delay,
               status_code=exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None)
        await asyncio.sleep(delay)

    async def chat(self, messages, tools=None):
        for attempt in range(self.max_retries + 1):
            try:
                return await self._chat_once(messages, tools)
            except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                record("llm_attempt_error", attempt=attempt+1, error=type(exc).__name__)
                if attempt >= self.max_retries or not self._retryable(exc):
                    raise
                await self._backoff(exc, attempt)

    async def stream_chat(self, messages, tools=None):
        for attempt in range(self.max_retries + 1):
            emitted = False
            try:
                async with aclosing(self._stream_once(messages, tools)) as stream:
                    async for event in stream:
                        emitted = True
                        yield event
                return
            except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                record("llm_attempt_error", attempt=attempt+1, error=type(exc).__name__, partial=emitted)
                # После начала выдачи повтор запрещён: не склеиваем две генерации.
                if emitted or attempt >= self.max_retries or not self._retryable(exc):
                    raise
                await self._backoff(exc, attempt)

    async def collect_chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        on_text: Callable[[str], Awaitable[None]] | None = None,
    ) -> dict:

        started = perf_counter()
        first_text_ms = None
        content_parts = []
        thinking_parts = []
        tool_calls = []

        final_event = None

        async with aclosing(
            self.stream_chat(
                messages=messages,
                tools=tools,
            )
        ) as stream:

            async for event in stream:

                message = event.get("message", {})

                content = message.get("content", "")
                thinking = message.get("thinking", "")

                if content:
                    if content.strip() and first_text_ms is None:
                        first_text_ms = round((perf_counter()-started)*1000, 2)
                    content_parts.append(content)

                    if on_text is not None:
                        await on_text(content)

                if thinking:
                    thinking_parts.append(thinking)

                tool_calls.extend(
                    message.get("tool_calls") or []
                )

                if event.get("done"):
                    final_event = event
                    break

        if final_event is None:
            raise LLMError(
                "Incomplete collected LLM response"
            )

        message = {
            "role": "assistant",
            "content": "".join(content_parts),
        }

        if thinking_parts:
            message["thinking"] = "".join(
                thinking_parts
            )

        if tool_calls:
            message["tool_calls"] = tool_calls

        return {
            **final_event,
            "llm_ttft_ms": first_text_ms,
            "message": message,
        }