import json
import secrets
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from nimbusdesk.api.domain import app
from nimbusdesk.config import load_config
from tools.seed_domain import seed_domain


@pytest.fixture
def domain():
    with TestClient(app) as client:
        yield client


@pytest.fixture
def context(monkeypatch):
    namespace = f"test-{uuid4().hex}"

    tokens = {
        user: secrets.token_urlsafe(32)
        for user in ("alice", "anton", "olga", "boris")
    }

    write_token = secrets.token_urlsafe(32)

    monkeypatch.setenv(
        "AUTH_TOKENS_JSON", json.dumps(tokens)
    )
    monkeypatch.setenv("DOMAIN_WRITE_TOKEN", write_token)
    monkeypatch.setenv("ALLOW_TEST_NAMESPACES", "true")

    seed_domain(namespace)

    def headers(user="alice"):
        return {
            "Authorization": f"Bearer {tokens[user]}",
            "X-Namespace": namespace,
            "X-Domain-Key": write_token,
        }

    yield namespace, headers

    # Удаляем исключительно данные этого теста.
    with psycopg.connect(load_config().database.url) as conn:
        conn.execute(
            "DELETE FROM domain_tickets WHERE namespace = %s",
            (namespace,),
        )
        conn.execute(
            "DELETE FROM domain_identities WHERE namespace = %s",
            (namespace,),
        )
        conn.execute(
            "DELETE FROM domain_service_statuses WHERE namespace = %s",
            (namespace,),
        )
        conn.execute(
            "DELETE FROM domain_accounts WHERE namespace = %s",
            (namespace,),
        )


def ticket_body():
    return {
        "service_id": "upload",
        "subject": "Upload problem",
        "description": "File upload takes too long",
        "priority": "P2",
    }


def count_tickets(namespace):
    with psycopg.connect(load_config().database.url) as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) FROM domain_tickets
            WHERE namespace = %s
            """,
            (namespace,),
        ).fetchone()

        return row[0]


def test_authentication(domain):
    response = domain.get("/account")
    assert response.status_code == 401


def test_account(domain, context):
    _, headers = context

    response = domain.get("/account", headers=headers())

    assert response.status_code == 200
    assert response.json()["tenant_id"] == "aurora"
    assert response.json()["plan"] == "Team"


def test_service_status(domain, context):
    _, headers = context

    response = domain.get(
        "/services/upload/status",
        headers=headers(),
    )

    assert response.status_code == 200
    assert response.json()["status"] == "degraded"


def test_ticket_access(domain, context):
    _, headers = context

    cases = [
        ("alice", "T100", 200),
        ("alice", "T101", 404),
        ("olga", "T101", 200),
        ("olga", "T200", 404),
    ]

    for user, ticket_id, expected in cases:
        response = domain.get(
            f"/tickets/{ticket_id}",
            headers=headers(user),
        )
        assert response.status_code == expected


def test_write_authorization(domain, context):
    namespace, headers = context

    request_headers = headers()
    del request_headers["X-Domain-Key"]
    request_headers["Idempotency-Key"] = "unauthorized"

    response = domain.post(
        "/tickets",
        json=ticket_body(),
        headers=request_headers,
    )

    assert response.status_code == 403
    assert count_tickets(namespace) == 3


def test_idempotency(domain, context):
    namespace, headers = context

    request_headers = {
        **headers(),
        "Idempotency-Key": "repeat-test",
    }

    first = domain.post(
        "/tickets",
        json=ticket_body(),
        headers=request_headers,
    )
    second = domain.post(
        "/tickets",
        json=ticket_body(),
        headers=request_headers,
    )

    assert first.status_code == 201
    assert second.status_code == 200

    assert first.json()["replay"] is False
    assert second.json()["replay"] is True

    assert (
        first.json()["ticket_id"]
        == second.json()["ticket_id"]
    )

    assert count_tickets(namespace) == 4


def test_idempotency_conflict(domain, context):
    namespace, headers = context

    request_headers = {
        **headers(),
        "Idempotency-Key": "conflict-test",
    }

    first = domain.post(
        "/tickets",
        json=ticket_body(),
        headers=request_headers,
    )

    changed = {
        **ticket_body(),
        "subject": "Different problem",
    }

    second = domain.post(
        "/tickets",
        json=changed,
        headers=request_headers,
    )

    assert first.status_code == 201
    assert second.status_code == 409
    assert count_tickets(namespace) == 4


def test_failure_after_commit(domain, context):
    namespace, headers = context

    request_headers = {
        **headers(),
        "Idempotency-Key": "failure-test",
    }

    failed = domain.post(
        "/tickets",
        json=ticket_body(),
        headers={
            **request_headers,
            "X-Test-Fail-After-Commit": "true",
        },
    )

    assert failed.status_code == 503
    assert count_tickets(namespace) == 4

    retry = domain.post(
        "/tickets",
        json=ticket_body(),
        headers=request_headers,
    )

    assert retry.status_code == 200
    assert retry.json()["replay"] is True
    assert count_tickets(namespace) == 4


def test_invalid_arguments(domain, context):
    namespace, headers = context

    response = domain.post(
        "/tickets",
        json={
            **ticket_body(),
            "user_id": "boris",
        },
        headers={
            **headers(),
            "Idempotency-Key": "invalid-test",
        },
    )

    assert response.status_code == 422
    assert count_tickets(namespace) == 3
