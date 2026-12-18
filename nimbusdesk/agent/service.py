import asyncio
import weakref
from nimbusdesk.trace import begin, record, end

from nimbusdesk.agent.runner import SupportAgent, EventSink
from nimbusdesk.api.auth import Principal
from nimbusdesk.config import load_config

from nimbusdesk.storage.agent_state import (
    reserve_request,
    load_history,
    finish_request,
)
from nimbusdesk.storage.proposals import proposal_metadata
import logging
from nimbusdesk.agent.cancellation import (
    register_task,
    unregister_task,
)


async def _process_message(
    user: Principal,
    token: str,
    session_id: str,
    request_id: str,
    query: str,
    on_event: EventSink | None = None,
) -> dict:

    cfg = load_config()

    reservation = await reserve_request(
        user=user,
        session_id=session_id,
        request_id=request_id,
        query=query,
        config=str(cfg.agent.name),
    )

    async def emit_start():
        if on_event is not None:
            await on_event(
                "start",
                {
                    "session_id": session_id,
                    "request_id": request_id,
                },
            )

    record("reservation", replay=reservation.replay)

    if reservation.replay:
        await emit_start()
        return {
            **reservation.result,
            "replay": True,
        }

    async def execute_agent():

        history = await load_history(
            user,
            session_id,
        )

        record("history", messages=history)
        agent = SupportAgent(user, token)

        if on_event is None:

            return await agent.run(
                query=query,
                history=history,
            )

        return await agent.run(
            query=query,
            history=history,
            on_event=on_event,
        )

    async def bounded_agent():
        loop = asyncio.get_running_loop()
        semaphore = _semaphores.get(loop)
        if semaphore is None:
            semaphore = asyncio.Semaphore(int(cfg.runtime.max_concurrency))
            _semaphores[loop] = semaphore
        async with asyncio.timeout(float(cfg.runtime.request_timeout_seconds)):
            async with semaphore:
                return await execute_agent()

    task = asyncio.create_task(bounded_agent())

    register_task(
        user,
        request_id,
        task,
    )

    try:

        try:
            # Отправляем start только после регистрации запроса и задачи.
            await emit_start()
            result = await task

        finally:
            unregister_task(
                user,
                request_id,
            )

            # Задача могла быть отменена ещё при отправке start.
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        payload = {
            "session_id": session_id,
            "request_id": request_id,
            "answer": result.answer,
            "status": result.status,
            "citations": result.citations,
            "proposal": result.proposal,
            "duration_ms": result.duration_ms,
            "memory_trace": result.memory_trace,
        }

        if (
            result.status == "confirmation_required"
            and result.proposal is not None
        ):
            payload.update(
                proposal_metadata(result.proposal)
            )

        status = (
            "completed"
            if result.status in {
                "ok", "confirmation_required"
            }
            else "failed"
        )

    except asyncio.CancelledError:

        payload = {
            "session_id": session_id,
            "request_id": request_id,
            "status": "cancelled",
            "answer": "Запрос отменён.",
        }

        record("cancelled")
        await asyncio.shield(
            finish_request(
                user=user,
                session_id=session_id,
                request_id=request_id,
                status="cancelled",
                result=payload,
            )
        )

        current_task = asyncio.current_task()

        # Если отключился клиент, продолжаем
        # распространять отмену внешней задачи.
        if (
            current_task is not None
            and current_task.cancelling()
        ):
            raise

        # При явной отмене возвращаем результат клиенту.
        return {
            **payload,
            "replay": False,
        }

    except TimeoutError:
        record("budget", reason="request_timeout")
        payload = {"session_id": session_id, "request_id": request_id,
                   "status": "request_timeout", "answer": "Превышено время обработки запроса."}
        status = "failed"

    except Exception as exc:
        record("error", error=type(exc).__name__)
        logging.getLogger(__name__).exception(
            "Agent message processing failed"
        )
        payload = {
            "session_id": session_id,
            "request_id": request_id,
            "status": "error",
            "answer": "Не удалось обработать запрос.",
        }

        status = "failed"

    record("finish_request", status=status, result=payload)
    await finish_request(
        user=user,
        session_id=session_id,
        request_id=request_id,
        status=status,
        result=payload,
    )

    return {
        **payload,
        "replay": False,
    }

_semaphores = weakref.WeakKeyDictionary()


async def process_message(user: Principal, token: str, session_id: str,
                          request_id: str, query: str, on_event: EventSink | None = None) -> dict:
    trace, context = begin(user, session_id, request_id, query, str(load_config().agent.name))
    status = "error"
    try:
        result = await _process_message(user, token, session_id, request_id, query, on_event)
        status = result.get("status", "error")
        record("result", result=result)
        return {**result, "trace_id": trace["trace_id"]}
    except asyncio.CancelledError:
        status = "cancelled"
        raise
    finally:
        end(trace, context, status)
