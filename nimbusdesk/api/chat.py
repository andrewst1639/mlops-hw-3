from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import (
    HTTPBearer,
    HTTPAuthorizationCredentials,
)
from pydantic import BaseModel, ConfigDict, Field

from nimbusdesk.api.auth import Principal, get_principal
from nimbusdesk.agent.service import process_message
from nimbusdesk.storage.agent_state import (
    StateError,
    get_request,
)
import asyncio
import json
import logging

from contextlib import suppress
from time import perf_counter

from anyio import CancelScope
from nimbusdesk.trace import attach_stream
from fastapi.responses import StreamingResponse
from nimbusdesk.agent.cancellation import cancel_task


router = APIRouter()
bearer = HTTPBearer()


CurrentUser = Annotated[
    Principal,
    Depends(get_principal),
]

Credentials = Annotated[
    HTTPAuthorizationCredentials,
    Depends(bearer),
]


class ChatRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    session_id: UUID
    request_id: UUID

    query: str = Field(
        min_length=1,
        max_length=1200,
    )


def state_http_error(exc: StateError) -> HTTPException:

    error = str(exc)

    status_code = {
        "session_unavailable": 404,
        "request_unavailable": 404,
        "request_conflict": 409,
        "request_in_progress": 409,
        "session_busy": 409,
    }.get(error, 400)

    return HTTPException(
        status_code=status_code,
        detail=error,
    )


@router.post("/chat")
async def chat(
    body: ChatRequest,
    user: CurrentUser,
    credentials: Credentials,
):

    try:
        return await process_message(
            user=user,
            token=credentials.credentials,
            session_id=str(body.session_id),
            request_id=str(body.request_id),
            query=body.query,
        )

    except StateError as exc:
        raise state_http_error(exc) from exc


@router.get("/requests/{request_id}")
async def request_status(
    request_id: UUID,
    user: CurrentUser,
):

    result = await get_request(
        user=user,
        request_id=str(request_id),
    )

    if result is None:
        raise HTTPException(
            status_code=404,
            detail="request_unavailable",
        )

    return result


def encode_sse(event: str, data: dict) -> str:

    return (
        f"event: {event}\n"
        f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
    )


async def chat_events(
    body: ChatRequest,
    user: Principal,
    token: str,
):

    started = perf_counter()

    queue = asyncio.Queue(maxsize=32)

    first_text_ms = None
    draft_first_ms = None
    draft_text = ""
    text_events = 0
    start_sent = False
    final_sent = False

    def elapsed_ms():
        return round(
            (perf_counter() - started) * 1000,
            2,
        )

    async def emit(event: str, data: dict):
        nonlocal start_sent

        # Сохраняем start первым событием и при ошибке регистрации.
        if event != "start" and not start_sent:
            await queue.put((
                "start",
                {
                    "session_id": str(body.session_id),
                    "request_id": str(body.request_id),
                },
            ))
            start_sent = True

        if event == "start":
            start_sent = True

        await queue.put((event, data))

    async def worker():

        try:
            result = await process_message(
                user=user,
                token=token,
                session_id=str(body.session_id),
                request_id=str(body.request_id),
                query=body.query,
                on_event=emit,
            )

        except StateError as exc:

            error = state_http_error(exc)

            await emit(
                "error",
                {
                    "status_code": error.status_code,
                    "error": error.detail,
                },
            )

        except Exception:

            logging.getLogger(__name__).exception(
                "SSE processing failed"
            )

            await emit(
                "error",
                {
                    "status_code": 500,
                    "error": "stream_processing_failed",
                },
            )

        else:

            await emit("final", result)

    task = asyncio.create_task(worker())

    try:

        while True:

            event, data = await queue.get()

            if event == "delta":

                text = data["text"]

                draft_text += text
                text_events += 1

                if text.strip():

                    if first_text_ms is None:
                        first_text_ms = elapsed_ms()

                    if draft_first_ms is None:
                        draft_first_ms = elapsed_ms()

            elif event == "reset":

                draft_text = ""
                draft_first_ms = None

            elif event == "final":

                answer = data.get("answer", "")

                # Если окончательный ответ был исправлен
                # или получен без LLM, отправляем его целиком.
                if draft_text.strip() != answer.strip():

                    if draft_text:
                        yield encode_sse(
                            "reset",
                            {
                                "reason": "final_validation",
                            },
                        )

                    if answer.strip():

                        draft_first_ms = elapsed_ms()

                        if first_text_ms is None:
                            first_text_ms = draft_first_ms

                        text_events += 1

                        yield encode_sse(
                            "delta",
                            {
                                "text": answer,
                                "provisional": False,
                            },
                        )

                    else:
                        draft_first_ms = None

                data = {
                    **data,
                    "stream_metrics": {
                        "ttft_ms": first_text_ms,
                        "final_text_ttft_ms": draft_first_ms,
                        "total_ms": elapsed_ms(),
                        "text_events": text_events,
                    },
                }

            if event == "final":
                attach_stream(user.namespace, str(body.request_id), data.get("trace_id"), data["stream_metrics"])
                final_sent = True
            yield encode_sse(event, data)

            if event in {"final", "error"}:
                break

    finally:

        # При отключении клиента дожидаемся отмены задачи и записи в БД.
        with CancelScope(shield=True):
            if not task.done():
                task.cancel()

            with suppress(asyncio.CancelledError):
                await task
            if not final_sent:
                attach_stream(user.namespace, str(body.request_id), None, {
                    "ttft_ms": first_text_ms, "final_text_ttft_ms": draft_first_ms,
                    "total_ms": elapsed_ms(), "text_events": text_events,
                    "stream_ended_without_final": True,
                })


@router.post("/chat/stream")
async def chat_stream(
    body: ChatRequest,
    user: CurrentUser,
    credentials: Credentials,
):

    return StreamingResponse(
        chat_events(
            body=body,
            user=user,
            token=credentials.credentials,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post(
    "/requests/{request_id}/cancel",
    status_code=202,
)
async def cancel_request(
    request_id: UUID,
    user: CurrentUser,
):

    request_id = str(request_id)

    request = await get_request(
        user=user,
        request_id=request_id,
    )

    if request is None:
        raise HTTPException(
            status_code=404,
            detail="request_unavailable",
        )

    if request["status"] != "running":
        raise HTTPException(
            status_code=409,
            detail="request_not_running",
        )

    if not cancel_task(user, request_id):
        raise HTTPException(
            status_code=409,
            detail="request_not_cancellable",
        )

    return {
        "request_id": request_id,
        "status": "cancellation_requested",
    }