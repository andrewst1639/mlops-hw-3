import asyncio
from dataclasses import dataclass, field
from time import perf_counter

import httpx
from pydantic import ValidationError

from nimbusdesk.agent.retrieval import search_knowledge
from nimbusdesk.agent.tool_schemas import TOOL_MODELS
from nimbusdesk.api.auth import Principal
from nimbusdesk.config import load_config


@dataclass
class ToolResult:
    data: dict
    trace: dict = field(default_factory=dict)


class AgentTools:
    def __init__(
        self,
        user: Principal,
        token: str,
    ):
        cfg = load_config().domain

        self.user = user
        self.base_url = str(cfg.base_url).rstrip("/")
        self.timeout = float(cfg.timeout_seconds)

        self.headers = {
            "Authorization": f"Bearer {token}",
            "X-Namespace": user.namespace,
        }

    async def _get(
        self,
        path: str,
        params: dict | None = None,
    ) -> ToolResult:
        async with httpx.AsyncClient(
            timeout=self.timeout,
            trust_env=False,
        ) as client:
            response = await client.get(
                f"{self.base_url}{path}",
                headers=self.headers,
                params=params,
            )

        if response.is_error:
            return ToolResult(
                data={
                    "ok": False,
                    "error": "domain_request_failed",
                    "status_code": response.status_code,
                },
                trace={
                    "http_status": response.status_code,
                },
            )

        return ToolResult(
            data={
                "ok": True,
                "result": response.json(),
            },
            trace={
                "http_status": response.status_code,
            },
        )

    async def _search(
        self,
        query: str,
    ) -> ToolResult:
        result = await asyncio.to_thread(
            search_knowledge,
            query,
            self.user,
        )

        documents = [
            {
                "document_id": doc["document_id"],
                "version": doc["version"],
                "chunk_id": doc["chunk_id"],
                "title": doc["title"],
                "text": doc["text"],
                "source_kind": doc["source_kind"],
            }
            for doc in result["selected"]
        ]

        return ToolResult(
            data={
                "ok": True,
                "documents": documents,
            },
            trace={
                "config": result["config"],
                "index_version": result["index_version"],
                "duration_ms": result["duration_ms"],
                "filters": result["filters"],
                "guard_decisions": result["guard_decisions"],
                "candidates": [
                    {
                        "document_id": doc["document_id"],
                        "version": doc["version"],
                        "chunk_id": doc["chunk_id"],
                        "similarity": doc["similarity"],
                    }
                    for doc in result["candidates"]
                ],
                "selected": [
                    {
                        "document_id": doc["document_id"],
                        "version": doc["version"],
                        "chunk_id": doc["chunk_id"],
                        "similarity": doc["similarity"],
                        "rerank_score": doc.get("rerank_score"),
                    }
                    for doc in result["selected"]
                ],
            },
        )

    async def _execute(
        self,
        name: str,
        arguments: dict,
    ) -> ToolResult:
        if name not in TOOL_MODELS:
            return ToolResult({
                "ok": False,
                "error": "unknown_tool",
            })

        try:
            args = TOOL_MODELS[name].model_validate(arguments)
        except ValidationError:
            return ToolResult({
                "ok": False,
                "error": "invalid_arguments",
            })

        if name == "search_knowledge":
            return await self._search(args.query)

        if name == "get_account":
            return await self._get("/account")

        if name == "get_service_status":
            params = {}

            if args.region is not None:
                params["region"] = args.region

            return await self._get(
                f"/services/{args.service_id}/status",
                params=params,
            )

        if name == "get_ticket":
            return await self._get(
                f"/tickets/{args.ticket_id}"
            )

        # Модель может подготовить обращение,
        # но не может самостоятельно выполнить запись в БД
        if name == "create_ticket":
            return ToolResult({
                "ok": True,
                "status": "confirmation_required",
                "proposal": args.model_dump(),
            })

        return ToolResult({
            "ok": False,
            "error": "unknown_tool",
        })

    async def execute(
        self,
        name: str,
        arguments: dict,
    ) -> ToolResult:
        start = perf_counter()

        try:
            result = await self._execute(name, arguments)

        except httpx.TimeoutException:
            result = ToolResult({
                "ok": False,
                "error": "domain_timeout",
            })

        except httpx.RequestError:
            result = ToolResult({
                "ok": False,
                "error": "domain_unavailable",
            })

        except Exception:
            result = ToolResult({
                "ok": False,
                "error": "tool_execution_failed",
            })

        result.trace["tool"] = name
        result.trace["ok"] = result.data.get("ok", False)
        result.trace["execution_ms"] = round(
            (perf_counter() - start) * 1000, 2
        )

        return result