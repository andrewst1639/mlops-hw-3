from dataclasses import dataclass

from psycopg.types.json import Jsonb

from nimbusdesk.api.auth import Principal
from nimbusdesk.storage.db import connect
from nimbusdesk.storage.proposals import register_proposal

class StateError(RuntimeError):
    pass


@dataclass
class Reservation:
    replay: bool
    result: dict | None = None


async def reserve_request(
    user: Principal,
    session_id: str,
    request_id: str,
    query: str,
    config: str,
) -> Reservation:

    async with await connect() as conn:

        # Создаём диалог при первом обращении
        await conn.execute(
            """
            INSERT INTO agent_sessions (
                namespace, session_id,
                user_id, tenant_id, owner_role
            )
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            (
                user.namespace,
                session_id,
                user.user_id,
                user.tenant_id,
                user.role,
            ),
        )

        # Блокируем строку диалога на время регистрации запроса
        cur = await conn.execute(
            """
            SELECT user_id, tenant_id, owner_role
            FROM agent_sessions
            WHERE namespace = %s AND session_id = %s
            FOR UPDATE
            """,
            (user.namespace, session_id),
        )

        session = await cur.fetchone()

        if (
            session is None
            or session["user_id"] != user.user_id
            or session["tenant_id"] != user.tenant_id
            or session["owner_role"] != user.role
        ):
            raise StateError("session_unavailable")

        cur = await conn.execute(
            """
            SELECT session_id, query, status, result
            FROM agent_requests
            WHERE namespace = %s AND request_id = %s
            """,
            (user.namespace, request_id),
        )

        existing = await cur.fetchone()

        if existing is not None:
            return _handle_existing(
                existing, session_id, query
            )

        cur = await conn.execute(
            """
            SELECT request_id
            FROM agent_requests
            WHERE namespace = %s
              AND session_id = %s
              AND status = 'running'
            """,
            (user.namespace, session_id),
        )

        if await cur.fetchone() is not None:
            raise StateError("session_busy")

        cur = await conn.execute(
            """
            INSERT INTO agent_requests (
                namespace, request_id, session_id,
                query, config, status
            )
            VALUES (%s, %s, %s, %s, %s, 'running')
            ON CONFLICT (namespace, request_id)
                DO NOTHING
            RETURNING request_id
            """,
            (
                user.namespace,
                request_id,
                session_id,
                query,
                config,
            ),
        )

        if await cur.fetchone() is not None:
            # Новый ход может изменить ещё не подтверждённое обращение.
            # Отзываем старое предложение независимо от выбора инструмента LLM.
            # Уже одобренные/созданные записи сохраняем для идемпотентных повторов.
            await conn.execute(
                """
                UPDATE agent_proposals p
                SET status = 'rejected', decided_at = NOW()
                FROM agent_requests r
                WHERE p.namespace = r.namespace
                  AND p.request_id = r.request_id
                  AND r.namespace = %s
                  AND r.session_id = %s
                  AND p.status = 'pending'
                """,
                (user.namespace, session_id),
            )
            return Reservation(replay=False)

        cur = await conn.execute(
            """
            SELECT session_id, query, status, result
            FROM agent_requests
            WHERE namespace = %s AND request_id = %s
            """,
            (user.namespace, request_id),
        )

        existing = await cur.fetchone()

        return _handle_existing(
            existing, session_id, query
        )


def _handle_existing(
    existing: dict | None,
    session_id: str,
    query: str,
) -> Reservation:

    if existing is None:
        raise StateError("request_unavailable")

    if existing["session_id"] != session_id:
        raise StateError("request_unavailable")

    if existing["query"] != query:
        raise StateError("request_conflict")

    if existing["status"] == "running":
        raise StateError("request_in_progress")

    return Reservation(
        replay=True,
        result=existing["result"],
    )


async def load_history(
    user: Principal,
    session_id: str,
    max_turns: int = 3,
    max_chars: int = 4000,
) -> list[dict]:

    async with await connect() as conn:
        cur = await conn.execute(
            """
            SELECT r.query, r.result
            FROM agent_requests r
            JOIN agent_sessions s
              ON r.namespace = s.namespace
             AND r.session_id = s.session_id
            WHERE r.namespace = %s
              AND r.session_id = %s
              AND s.user_id = %s
              AND s.tenant_id = %s
              AND s.owner_role = %s
              AND r.status = 'completed'
            ORDER BY r.created_at DESC, r.request_id DESC
            LIMIT %s
            """,
            (
                user.namespace,
                session_id,
                user.user_id,
                user.tenant_id,
                user.role,
                max_turns,
            ),
        )

        rows = await cur.fetchall()

    history = []
    used_chars = 0

    for row in rows:
        answer = row["result"]["answer"]

        turn_size = len(row["query"]) + len(answer)

        if used_chars + turn_size > max_chars:
            break

        history[0:0] = [
            {
                "role": "user",
                "content": row["query"],
            },
            {
                "role": "assistant",
                "content": answer,
            },
        ]

        used_chars += turn_size

    return history


async def finish_request(
    user: Principal,
    session_id: str,
    request_id: str,
    status: str,
    result: dict,
):

    async with await connect() as conn:
        cur = await conn.execute(
            """
            UPDATE agent_requests r
            SET status = %s,
                result = %s,
                finished_at = NOW()
            FROM agent_sessions s
            WHERE r.namespace = s.namespace
              AND r.session_id = s.session_id
              AND r.namespace = %s
              AND r.session_id = %s
              AND r.request_id = %s
              AND s.user_id = %s
              AND s.tenant_id = %s
              AND s.owner_role = %s
              AND r.status = 'running'
            RETURNING r.request_id
            """,
            (
                status,
                Jsonb(result),
                user.namespace,
                session_id,
                request_id,
                user.user_id,
                user.tenant_id,
                user.role,
            ),
        )
        
        if await cur.fetchone() is None:
            raise StateError("request_unavailable")

        if (
            status == "completed"
            and result.get("status") == "confirmation_required"
        ):
            await register_proposal(
                conn=conn,
                user=user,
                request_id=request_id,
                result=result,
            )

async def get_request(
    user: Principal,
    request_id: str,
) -> dict | None:

    async with await connect() as conn:

        cursor = await conn.execute(
            """
            SELECT
                r.request_id,
                r.session_id,
                r.query,
                r.config,
                r.status,
                r.result,
                r.created_at,
                r.finished_at
            FROM agent_requests r
            JOIN agent_sessions s
              ON s.namespace = r.namespace
             AND s.session_id = r.session_id
            WHERE r.namespace = %s
              AND r.request_id = %s
              AND s.user_id = %s
              AND s.tenant_id = %s
              AND s.owner_role = %s
            """,
            (
                user.namespace,
                request_id,
                user.user_id,
                user.tenant_id,
                user.role,
            ),
        )

        return await cursor.fetchone()