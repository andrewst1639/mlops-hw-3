import asyncio
import json
import os
import sys
from uuid import uuid4

from nimbusdesk.agent.service import process_message
from nimbusdesk.api.auth import Principal
from nimbusdesk.config import load_config
from nimbusdesk.storage.agent_state import StateError


async def main():
    load_config()

    tokens = json.loads(os.environ["AUTH_TOKENS_JSON"])

    user = Principal(
        namespace="default",
        user_id="alice",
        tenant_id="aurora",
        role="user",
    )

    session_id = str(uuid4())
    request_id = str(uuid4())

    query = "Какой статус моего обращения T100?"

    async def send(text, req_id):
        result = await process_message(
            user=user,
            token=tokens["alice"],
            session_id=session_id,
            request_id=req_id,
            query=text,
        )

        print(
            json.dumps(
                result,
                ensure_ascii=False,
                indent=2,
            )
        )

    print("\n--- First message ---")
    await send(query, request_id)

    print("\n--- Follow-up message ---")
    await send(
        "А какой у него приоритет?",
        str(uuid4()),
    )

    print("\n--- Replay ---")
    await send(query, request_id)

    print("\n--- Request conflict ---")

    try:
        await send(
            "Какой у меня тариф?",
            request_id,
        )
    except StateError as exc:
        print("Expected error:", exc)


if __name__ == "__main__":
    loop_factory = (
        asyncio.SelectorEventLoop
        if sys.platform == "win32"
        else None
    )

    asyncio.run(
        main(),
        loop_factory=loop_factory,
    )