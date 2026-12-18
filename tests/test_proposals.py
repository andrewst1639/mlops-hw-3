from uuid import uuid4

import psycopg
import pytest

from nimbusdesk.api.auth import Principal
from nimbusdesk.config import load_config
from nimbusdesk.storage.agent_state import (
    reserve_request,
    finish_request,
)
from nimbusdesk.storage.proposals import (
    ProposalError,
    arguments_digest,
    proposal_metadata,
    decide_proposal,
    mark_proposal_created,
)
from tools.init_agent_storage import init_agent_storage
import json
import subprocess
import sys

import httpx

from nimbusdesk.api.main import app as agent_app
from nimbusdesk.api.domain import app as domain_app
from nimbusdesk.agent import confirmation


ARGUMENTS = {
    "service_id": "upload",
    "subject": "Медленная загрузка",
    "description": "Файлы загружаются слишком долго.",
    "priority": "P2",
}


@pytest.fixture
def namespace():
    init_agent_storage()

    value = f"test-{uuid4().hex}"

    yield value

    config = load_config()

    with psycopg.connect(config.database.url) as conn:
        conn.execute(
            """
            DELETE FROM agent_sessions
            WHERE namespace = %s
            """,
            (value,),
        )


async def prepare_proposal(namespace):
    user = Principal(
        namespace,
        "alice",
        "aurora",
        "user",
    )

    session_id = str(uuid4())
    request_id = str(uuid4())

    await reserve_request(
        user,
        session_id,
        request_id,
        "Создай обращение",
        "baseline",
    )

    result = {
        "status": "confirmation_required",
        "answer": "Подтвердите создание обращения.",
        "proposal": ARGUMENTS.copy(),
        **proposal_metadata(ARGUMENTS),
    }

    await finish_request(
        user,
        session_id,
        request_id,
        "completed",
        result,
    )

    return (
        user,
        session_id,
        result["proposal_id"],
        result["proposal_digest"],
    )


def test_stable_digest():
    reversed_arguments = dict(
        reversed(list(ARGUMENTS.items()))
    )

    assert arguments_digest(
        ARGUMENTS
    ) == arguments_digest(reversed_arguments)


def test_digest_changes():
    modified = {
        **ARGUMENTS,
        "priority": "P1",
    }

    assert arguments_digest(
        ARGUMENTS
    ) != arguments_digest(modified)


@pytest.mark.asyncio
async def test_approval(namespace):
    proposal = await prepare_proposal(namespace)

    result = await decide_proposal(
        *proposal,
        approved=True,
    )

    assert result["status"] == "approved"
    assert result["arguments"] == ARGUMENTS


@pytest.mark.asyncio
async def test_approval_replay(namespace):
    proposal = await prepare_proposal(namespace)

    first = await decide_proposal(
        *proposal,
        approved=True,
    )

    second = await decide_proposal(
        *proposal,
        approved=True,
    )

    assert first == second


@pytest.mark.asyncio
async def test_rejection(namespace):
    proposal = await prepare_proposal(namespace)

    result = await decide_proposal(
        *proposal,
        approved=False,
    )

    assert result["status"] == "rejected"

    with pytest.raises(
        ProposalError,
        match="proposal_already_rejected",
    ):
        await decide_proposal(
            *proposal,
            approved=True,
        )


@pytest.mark.asyncio
async def test_invalid_digest(namespace):
    user, session_id, proposal_id, digest = (
        await prepare_proposal(namespace)
    )

    with pytest.raises(
        ProposalError,
        match="proposal_digest_mismatch",
    ):
        await decide_proposal(
            user,
            session_id,
            proposal_id,
            "0" * 64,
            approved=True,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user_id,tenant_id",
    [
        ("anton", "aurora"),
        ("boris", "borealis"),
    ],
)
async def test_foreign_proposal(
    namespace,
    user_id,
    tenant_id,
):
    _, session_id, proposal_id, digest = (
        await prepare_proposal(namespace)
    )

    other_user = Principal(
        namespace,
        user_id,
        tenant_id,
        "user",
    )

    with pytest.raises(
        ProposalError,
        match="proposal_unavailable",
    ):
        await decide_proposal(
            other_user,
            session_id,
            proposal_id,
            digest,
            approved=True,
        )


@pytest.mark.asyncio
async def test_expired_proposal(namespace):
    proposal = await prepare_proposal(namespace)

    config = load_config()

    with psycopg.connect(config.database.url) as conn:
        conn.execute(
            """
            UPDATE agent_proposals
            SET expires_at = NOW() - INTERVAL '1 minute'
            WHERE namespace = %s
              AND proposal_id = %s
            """,
            (namespace, proposal[2]),
        )

    with pytest.raises(
        ProposalError,
        match="proposal_expired",
    ):
        await decide_proposal(
            *proposal,
            approved=True,
        )


@pytest.mark.asyncio
async def test_created_proposal_replay(namespace):
    proposal = await prepare_proposal(namespace)

    await decide_proposal(
        *proposal,
        approved=True,
    )

    ticket = {
        "ticket_id": "TEST-TICKET",
        "status": "open",
    }

    await mark_proposal_created(
        proposal[0],
        proposal[2],
        ticket,
    )

    result = await decide_proposal(
        *proposal,
        approved=True,
    )

    assert result["status"] == "created"
    assert result["result"] == ticket

@pytest.fixture
def confirmation_env(namespace, monkeypatch):

    monkeypatch.setenv(
        "ALLOW_TEST_NAMESPACES",
        "true",
    )

    monkeypatch.setenv(
        "AUTH_TOKENS_JSON",
        json.dumps({
            "alice": "test-alice-token",
            "anton": "test-anton-token",
            "boris": "test-boris-token",
        }),
    )

    monkeypatch.setenv(
        "DOMAIN_WRITE_TOKEN",
        "test-domain-write-token",
    )

    subprocess.run(
        [
            sys.executable,
            "-m",
            "tools.seed_domain",
            "--namespace",
            namespace,
        ],
        check=True,
    )

    yield namespace

    config = load_config()

    with psycopg.connect(config.database.url) as conn:
        for table in (
            "domain_tickets",
            "domain_service_statuses",
            "domain_identities",
            "domain_accounts",
        ):
            conn.execute(
                f"DELETE FROM {table} WHERE namespace = %s",
                (namespace,),
            )

class DomainTransport(httpx.AsyncBaseTransport):

    def __init__(self, lose_first_response=False):
        self.transport = httpx.ASGITransport(
            app=domain_app
        )

        self.lose_first_response = lose_first_response
        self.lost_response = False
        self.idempotency_keys = []

    async def handle_async_request(self, request):

        if request.method == "POST":
            self.idempotency_keys.append(
                request.headers["Idempotency-Key"]
            )

        response = await self.transport.handle_async_request(
            request
        )

        # Имитируем потерю ответа после успешной записи.
        if (
            self.lose_first_response
            and not self.lost_response
            and response.status_code == 201
        ):
            self.lost_response = True

            await response.aclose()

            raise httpx.ReadTimeout(
                "Simulated lost response",
                request=request,
            )

        return response


def configure_domain(monkeypatch, lose_first_response=False):

    transport = DomainTransport(lose_first_response)

    monkeypatch.setattr(
        confirmation,
        "create_domain_client",
        lambda: httpx.AsyncClient(
            transport=transport,
            base_url="http://domain",
        ),
    )

    return transport


def make_agent_client(namespace, user_id="alice"):

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=agent_app),
        base_url="http://agent",
        headers={
            "Authorization": f"Bearer test-{user_id}-token",
            "X-Namespace": namespace,
        },
    )


def confirmation_body(proposal, approved=True):

    _, session_id, proposal_id, digest = proposal

    return {
        "session_id": session_id,
        "proposal_id": proposal_id,
        "proposal_digest": digest,
        "approved": approved,
    }


def count_created_tickets(namespace, proposal_id):

    config = load_config()

    with psycopg.connect(config.database.url) as conn:
        row = conn.execute(
            """
            SELECT COUNT(*)
            FROM domain_tickets
            WHERE namespace = %s
              AND idempotency_key = %s
            """,
            (
                namespace,
                f"proposal-{proposal_id}",
            ),
        ).fetchone()

    return row[0]

@pytest.mark.asyncio
async def test_no_write_before_confirmation(
    confirmation_env,
    monkeypatch,
):
    transport = configure_domain(monkeypatch)

    proposal = await prepare_proposal(confirmation_env)

    assert count_created_tickets(
        confirmation_env,
        proposal[2],
    ) == 0

    assert transport.idempotency_keys == []


@pytest.mark.asyncio
async def test_confirmation_endpoint(
    confirmation_env,
    monkeypatch,
):
    transport = configure_domain(monkeypatch)

    proposal = await prepare_proposal(confirmation_env)
    body = confirmation_body(proposal)

    async with make_agent_client(confirmation_env) as client:
        first = await client.post("/confirm", json=body)
        second = await client.post("/confirm", json=body)

    assert first.status_code == 200
    assert second.status_code == 200

    assert first.json()["status"] == "created"
    assert first.json() == second.json()

    assert count_created_tickets(
        confirmation_env,
        proposal[2],
    ) == 1

    assert len(transport.idempotency_keys) == 1


@pytest.mark.asyncio
async def test_confirmation_rejected(
    confirmation_env,
    monkeypatch,
):
    transport = configure_domain(monkeypatch)

    proposal = await prepare_proposal(confirmation_env)

    async with make_agent_client(confirmation_env) as client:
        response = await client.post(
            "/confirm",
            json=confirmation_body(
                proposal,
                approved=False,
            ),
        )

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"

    assert count_created_tickets(
        confirmation_env,
        proposal[2],
    ) == 0

    assert transport.idempotency_keys == []


@pytest.mark.asyncio
async def test_foreign_confirmation(
    confirmation_env,
    monkeypatch,
):
    transport = configure_domain(monkeypatch)

    proposal = await prepare_proposal(confirmation_env)

    async with make_agent_client(
        confirmation_env,
        user_id="boris",
    ) as client:

        response = await client.post(
            "/confirm",
            json=confirmation_body(proposal),
        )

    assert response.status_code == 404
    assert transport.idempotency_keys == []


@pytest.mark.asyncio
async def test_confirmation_lost_response(
    confirmation_env,
    monkeypatch,
):
    transport = configure_domain(
        monkeypatch,
        lose_first_response=True,
    )

    proposal = await prepare_proposal(confirmation_env)
    body = confirmation_body(proposal)

    async with make_agent_client(confirmation_env) as client:

        first = await client.post("/confirm", json=body)

        assert first.status_code == 503
        assert first.json()["detail"] == (
            "confirmation_pending_retry"
        )

        # Обращение сохранено, несмотря на потерю ответа.
        assert count_created_tickets(
            confirmation_env,
            proposal[2],
        ) == 1

        second = await client.post("/confirm", json=body)

    assert second.status_code == 200
    assert second.json()["status"] == "created"

    assert count_created_tickets(
        confirmation_env,
        proposal[2],
    ) == 1

    assert len(transport.idempotency_keys) == 2

    assert (
        transport.idempotency_keys[0]
        == transport.idempotency_keys[1]
    )
    

@pytest.mark.asyncio
async def test_new_turn_invalidates_unconfirmed_proposal(namespace):
    user, session_id, proposal_id, digest = await prepare_proposal(namespace)
    reservation = await reserve_request(
        user, session_id, str(uuid4()),
        "Измени текст обращения: файл report.csv", "baseline",
    )
    assert not reservation.replay
    with pytest.raises(ProposalError, match="proposal_already_rejected"):
        await decide_proposal(
            user, session_id, proposal_id, digest, approved=True,
        )


@pytest.mark.asyncio
async def test_new_turn_preserves_approved_proposal(namespace):
    proposal = await prepare_proposal(namespace)
    user, session_id, _, _ = proposal
    first = await decide_proposal(*proposal, approved=True)
    await reserve_request(
        user, session_id, str(uuid4()), "Другой вопрос", "baseline",
    )
    assert await decide_proposal(*proposal, approved=True) == first
