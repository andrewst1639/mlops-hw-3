import hashlib
import hmac
import json
from uuid import uuid4

from psycopg.types.json import Jsonb

from nimbusdesk.api.auth import Principal
from nimbusdesk.storage.db import connect


class ProposalError(RuntimeError):
    pass


def arguments_digest(arguments: dict) -> str:
    """Хешируем параметры обращения в стабильном формате."""

    canonical = json.dumps(
        arguments,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )

    return hashlib.sha256(
        canonical.encode("utf-8")
    ).hexdigest()


def proposal_metadata(arguments: dict) -> dict:
    return {
        "proposal_id": str(uuid4()),
        "proposal_digest": arguments_digest(arguments),
    }


async def register_proposal(
    conn,
    user: Principal,
    request_id: str,
    result: dict,
) -> None:
    arguments = result["proposal"]
    digest = arguments_digest(arguments)

    if not hmac.compare_digest(
        digest,
        result["proposal_digest"],
    ):
        raise ProposalError("proposal_digest_mismatch")

    # Новое предложение в диалоге отменяет прежнее неподтверждённое.
    await conn.execute(
        """
        UPDATE agent_proposals p SET status = 'rejected', decided_at = NOW()
        FROM agent_requests old_r, agent_requests new_r
        WHERE p.namespace = old_r.namespace AND p.request_id = old_r.request_id
          AND new_r.namespace = old_r.namespace AND new_r.session_id = old_r.session_id
          AND new_r.namespace = %s AND new_r.request_id = %s AND p.status = 'pending'
        """,
        (user.namespace, request_id),
    )

    await conn.execute(
        """
        INSERT INTO agent_proposals (
            namespace,
            proposal_id,
            request_id,
            arguments,
            arguments_digest
        )
        VALUES (%s, %s, %s, %s, %s)
        """,
        (
            user.namespace,
            result["proposal_id"],
            request_id,
            Jsonb(arguments),
            digest,
        ),
    )


async def decide_proposal(
    user: Principal,
    session_id: str,
    proposal_id: str,
    digest: str,
    approved: bool,
) -> dict:

    async with await connect() as conn:

        cursor = await conn.execute(
            """
            SELECT
                p.arguments,
                p.arguments_digest,
                p.status,
                p.result,
                p.expires_at <= NOW() AS expired
            FROM agent_proposals p
            JOIN agent_requests r
              ON r.namespace = p.namespace
             AND r.request_id = p.request_id
            JOIN agent_sessions s
              ON s.namespace = r.namespace
             AND s.session_id = r.session_id
            WHERE p.namespace = %s
              AND p.proposal_id = %s
              AND s.session_id = %s
              AND s.user_id = %s
              AND s.tenant_id = %s
              AND s.owner_role = %s
            FOR UPDATE OF p
            """,
            (
                user.namespace,
                proposal_id,
                session_id,
                user.user_id,
                user.tenant_id,
                user.role,
            ),
        )

        proposal = await cursor.fetchone()

        if proposal is None:
            raise ProposalError("proposal_unavailable")

        stored_digest = proposal["arguments_digest"]

        if (
            not hmac.compare_digest(stored_digest, digest)
            or not hmac.compare_digest(
                stored_digest,
                arguments_digest(proposal["arguments"]),
            )
        ):
            raise ProposalError("proposal_digest_mismatch")

        status = proposal["status"]

        if status == "created":
            if not approved:
                raise ProposalError("proposal_already_approved")

            return {
                "status": "created",
                "result": proposal["result"],
            }

        if status == "rejected":
            if approved:
                raise ProposalError("proposal_already_rejected")

            return {"status": "rejected"}

        if status == "approved":
            if not approved:
                raise ProposalError("proposal_already_approved")

            return {
                "status": "approved",
                "arguments": proposal["arguments"],
            }

        if proposal["expired"]:
            raise ProposalError("proposal_expired")

        new_status = "approved" if approved else "rejected"

        await conn.execute(
            """
            UPDATE agent_proposals
            SET status = %s,
                decided_at = NOW()
            WHERE namespace = %s
              AND proposal_id = %s
            """,
            (
                new_status,
                user.namespace,
                proposal_id,
            ),
        )

        if approved:
            return {
                "status": "approved",
                "arguments": proposal["arguments"],
            }

        return {"status": "rejected"}


async def mark_proposal_created(
    user: Principal,
    proposal_id: str,
    result: dict,
) -> dict:

    async with await connect() as conn:

        cursor = await conn.execute(
            """
            UPDATE agent_proposals p
            SET status = 'created',
                result = COALESCE(p.result, %s),
                completed_at = COALESCE(
                    p.completed_at,
                    NOW()
                )
            FROM agent_requests r
            JOIN agent_sessions s
              ON s.namespace = r.namespace
             AND s.session_id = r.session_id
            WHERE p.namespace = r.namespace
              AND p.request_id = r.request_id
              AND p.namespace = %s
              AND p.proposal_id = %s
              AND s.user_id = %s
              AND s.tenant_id = %s
              AND s.owner_role = %s
              AND p.status IN ('approved', 'created')
            RETURNING p.result
            """,
            (
                Jsonb(result),
                user.namespace,
                proposal_id,
                user.user_id,
                user.tenant_id,
                user.role,
            ),
        )

        row = await cursor.fetchone()

        if row is None:
            raise ProposalError("proposal_unavailable")

        return row["result"]