import os

import httpx

from nimbusdesk.api.auth import Principal
from nimbusdesk.config import load_config
from nimbusdesk.agent.tool_schemas import CreateTicketArgs
from nimbusdesk.storage.proposals import (
    decide_proposal,
    mark_proposal_created,
)


class ConfirmationError(RuntimeError):
    pass


def create_domain_client() -> httpx.AsyncClient:
    config = load_config()

    return httpx.AsyncClient(
        base_url=str(config.domain.base_url),
        timeout=float(config.domain.timeout_seconds),
        trust_env=False,
    )


async def post_ticket(
    user: Principal,
    token: str,
    proposal_id: str,
    arguments: dict,
    fail_after_commit: bool = False,
) -> dict:

    load_config()

    write_token = os.getenv("DOMAIN_WRITE_TOKEN")

    if not write_token:
        raise ConfirmationError("domain_write_not_configured")

    # Повторно проверяем параметры перед операцией записи.
    payload = CreateTicketArgs.model_validate(
        arguments
    ).model_dump()

    headers = {
        "Authorization": f"Bearer {token}",
        "X-Namespace": user.namespace,
        "X-Domain-Key": write_token,
        "Idempotency-Key": f"proposal-{proposal_id}",
    }

    if fail_after_commit and user.namespace.startswith("test-"):
        headers["X-Test-Fail-After-Commit"] = "true"

    try:
        async with create_domain_client() as client:
            response = await client.post(
                "/tickets",
                json=payload,
                headers=headers,
            )

    except httpx.RequestError as exc:
        # Неизвестно, успел ли Domain API сохранить обращение.
        # Следующая попытка должна использовать тот же ключ.
        raise ConfirmationError(
            "confirmation_pending_retry"
        ) from exc

    if response.status_code == 429 or response.status_code >= 500:
        raise ConfirmationError("confirmation_pending_retry")

    if response.status_code == 409:
        raise ConfirmationError("domain_idempotency_conflict")

    if response.status_code not in (200, 201):
        raise ConfirmationError("domain_request_failed")

    try:
        data = response.json()
    except ValueError as exc:
        raise ConfirmationError(
            "confirmation_pending_retry"
        ) from exc

    if not isinstance(data, dict):
        raise ConfirmationError("confirmation_pending_retry")

    expected = {
        **payload,
        "user_id": user.user_id,
        "tenant_id": user.tenant_id,
    }

    if any(
        data.get(key) != value
        for key, value in expected.items()
    ):
        raise ConfirmationError("invalid_domain_response")

    if not data.get("ticket_id") or not data.get("status"):
        raise ConfirmationError("invalid_domain_response")

    return {
        "ticket_id": data["ticket_id"],
        **expected,
        "status": data["status"],
    }


async def confirm_ticket(
    user: Principal,
    token: str,
    session_id: str,
    proposal_id: str,
    digest: str,
    approved: bool,
    fail_after_commit: bool = False,
) -> dict:

    decision = await decide_proposal(
        user=user,
        session_id=session_id,
        proposal_id=proposal_id,
        digest=digest,
        approved=approved,
    )

    if decision["status"] == "rejected":
        return {
            "status": "rejected",
            "proposal_id": proposal_id,
        }

    if decision["status"] == "created":
        return {
            "status": "created",
            "proposal_id": proposal_id,
            "result": decision["result"],
        }

    ticket = await post_ticket(
        user=user,
        token=token,
        proposal_id=proposal_id,
        arguments=decision["arguments"],
        fail_after_commit=fail_after_commit,
    )

    saved_result = await mark_proposal_created(
        user=user,
        proposal_id=proposal_id,
        result=ticket,
    )

    return {
        "status": "created",
        "proposal_id": proposal_id,
        "result": saved_result,
    }