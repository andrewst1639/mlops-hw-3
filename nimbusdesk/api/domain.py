from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI, HTTPException

from nimbusdesk.api.auth import Principal, get_principal
from nimbusdesk.storage.db import fetch_one

import os
import secrets
from uuid import uuid4

from fastapi import Header, Response

from nimbusdesk.api.contracts import TicketCreate, TicketResult
from nimbusdesk.storage.db import connect

app = FastAPI(
    title="NimbusDesk Domain Service",
    version="0.1.0",
)

CurrentUser = Annotated[Principal, Depends(get_principal)]


@app.get("/health")
async def health():
    try:
        await fetch_one("SELECT 1 AS ok")
    except psycopg.Error:
        raise HTTPException(
            status_code=503,
            detail="Database unavailable",
        )

    return {"status": "ok"}


@app.get("/account")
async def get_account(user: CurrentUser):
    account = await fetch_one(
        """
        SELECT tenant_id, name, plan, region,
               storage_used_gib, storage_limit_gib
        FROM domain_accounts
        WHERE namespace = %s AND tenant_id = %s
        """,
        (user.namespace, user.tenant_id),
    )

    if account is None:
        raise HTTPException(
            status_code=404,
            detail="Account not found",
        )

    return account


@app.get("/services/{service_id}/status")
async def get_service_status(
    service_id: str,
    user: CurrentUser,
    region: str | None = None,
):
    if region is None:
        account = await get_account(user)
        region = account["region"]

    status = await fetch_one(
        """
        SELECT service_id, region, status,
               incident_id, description
        FROM domain_service_statuses
        WHERE namespace = %s
          AND service_id = %s
          AND region = %s
        """,
        (user.namespace, service_id, region),
    )

    if status is None:
        raise HTTPException(
            status_code=404,
            detail="Unknown service or region",
        )

    return status


@app.get("/tickets/{ticket_id}")
async def get_ticket(
    ticket_id: str,
    user: CurrentUser,
):
    # Пользователь видит свои обращения,
    # оператор — обращения своей организации.
    ticket = await fetch_one(
        """
        SELECT ticket_id, user_id, tenant_id,
               service_id, subject, description,
               priority, status
        FROM domain_tickets
        WHERE namespace = %s
          AND ticket_id = %s
          AND tenant_id = %s
          AND (user_id = %s OR %s = 'operator')
        """,
        (
            user.namespace,
            ticket_id,
            user.tenant_id,
            user.user_id,
            user.role,
        ),
    )

    if ticket is None:
        raise HTTPException(
            status_code=404,
            detail="Ticket not found or unavailable",
        )

    return ticket


@app.post(
    "/tickets",
    response_model=TicketResult,
    status_code=201,
)
async def create_ticket(
    body: TicketCreate,
    user: CurrentUser,
    response: Response,
    idempotency_key: Annotated[
        str, Header(min_length=1, max_length=128)
    ],
    domain_key: Annotated[
        str | None, Header(alias="X-Domain-Key")
    ] = None,
    fail_after_commit: Annotated[
        bool, Header(alias="X-Test-Fail-After-Commit")
    ] = False,
):
    # Создание тикетов доступно только доверенному Agent API.
    expected_key = os.getenv("DOMAIN_WRITE_TOKEN", "")

    if not expected_key or not domain_key or not secrets.compare_digest(
        domain_key.encode("utf-8"),
        expected_key.encode("utf-8"),
    ):
        raise HTTPException(
            status_code=403,
            detail="Internal authorization required",
        )

    # Имитация сбоя разрешена только в тестовом пространстве.
    if fail_after_commit and not user.namespace.startswith("test-"):
        raise HTTPException(
            status_code=403,
            detail="Fault injection is not allowed",
        )

    ticket_id = f"T{uuid4().hex.upper()}"

    async with await connect() as conn:
        async with conn.cursor() as cur:

            await cur.execute(
                """
                SELECT 1
                FROM domain_service_statuses
                WHERE namespace = %s AND service_id = %s
                LIMIT 1
                """,
                (user.namespace, body.service_id),
            )

            if await cur.fetchone() is None:
                raise HTTPException(
                    status_code=404,
                    detail="Unknown service",
                )

            await cur.execute(
                """
                INSERT INTO domain_tickets (
                    namespace, ticket_id,
                    user_id, tenant_id, service_id,
                    subject, description, priority,
                    status, idempotency_key
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, 'open', %s
                )
                ON CONFLICT (
                    namespace, user_id, idempotency_key
                )
                DO NOTHING
                RETURNING ticket_id, user_id, tenant_id,
                          service_id, subject, description,
                          priority, status
                """,
                (
                    user.namespace,
                    ticket_id,
                    user.user_id,
                    user.tenant_id,
                    body.service_id,
                    body.subject,
                    body.description,
                    body.priority,
                    idempotency_key,
                ),
            )

            ticket = await cur.fetchone()
            replay = ticket is None

            if replay:
                await cur.execute(
                    """
                    SELECT ticket_id, user_id, tenant_id,
                           service_id, subject, description,
                           priority, status
                    FROM domain_tickets
                    WHERE namespace = %s
                      AND user_id = %s
                      AND idempotency_key = %s
                    """,
                    (
                        user.namespace,
                        user.user_id,
                        idempotency_key,
                    ),
                )

                ticket = await cur.fetchone()

                if ticket is None:
                    raise HTTPException(
                        status_code=500,
                        detail="Idempotency lookup failed",
                    )

                if any(
                    ticket[field] != value
                    for field, value in body.model_dump().items()
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Idempotency key conflict",
                    )

    # К этому моменту транзакция уже зафиксирована.
    if fail_after_commit and not replay:
        raise HTTPException(
            status_code=503,
            detail="Simulated failure after commit",
        )

    response.status_code = 200 if replay else 201

    return TicketResult(
        **ticket,
        replay=replay,
    )
