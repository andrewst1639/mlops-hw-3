import json
import os
from uuid import uuid4

import httpx

from nimbusdesk.config import load_config


def main():

    load_config()

    tokens = json.loads(
        os.environ["AUTH_TOKENS_JSON"]
    )

    token = tokens["alice"]

    session_id = str(uuid4())
    request_id = str(uuid4())

    headers = {
        "Authorization": f"Bearer {token}",
        "X-Namespace": "default",
    }

    with httpx.Client(
        base_url="http://127.0.0.1:8000",
        headers=headers,
        timeout=180,
        trust_env=False,
    ) as client:

        body = {
            "session_id": session_id,
            "request_id": request_id,
            "query": "Какой статус моего обращения T100?",
        }

        print("\n--- First request ---")

        first = client.post(
            "/chat",
            json=body,
        )

        first.raise_for_status()

        print(json.dumps(
            first.json(),
            ensure_ascii=False,
            indent=2,
        ))

        print("\n--- Follow-up ---")

        second = client.post(
            "/chat",
            json={
                "session_id": session_id,
                "request_id": str(uuid4()),
                "query": "А какой у него приоритет?",
            },
        )

        second.raise_for_status()

        print(json.dumps(
            second.json(),
            ensure_ascii=False,
            indent=2,
        ))

        print("\n--- Replay ---")

        replay = client.post(
            "/chat",
            json=body,
        )

        replay.raise_for_status()

        print(json.dumps(
            replay.json(),
            ensure_ascii=False,
            indent=2,
        ))

        print("\n--- Request status ---")

        state = client.get(
            f"/requests/{request_id}"
        )

        state.raise_for_status()

        print(json.dumps(
            state.json(),
            ensure_ascii=False,
            indent=2,
        ))


if __name__ == "__main__":
    main()