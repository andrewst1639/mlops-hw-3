import asyncio
import json
import os

from uuid import uuid4

import httpx

from nimbusdesk.config import load_config


async def main():

    load_config()

    tokens = json.loads(
        os.environ["AUTH_TOKENS_JSON"]
    )

    headers = {
        "Authorization": f"Bearer {tokens['alice']}",
        "X-Namespace": "default",
    }

    body = {
        "session_id": str(uuid4()),
        "request_id": str(uuid4()),
        "query": (
            "Подробно расскажи об ограничениях "
            "на загрузку файлов на тарифе Team."
        ),
    }

    request_id = body["request_id"]

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8000",
        headers=headers,
        timeout=180,
        trust_env=False,
    ) as client:

        async with client.stream(
            "POST",
            "/chat/stream",
            json=body,
        ) as response:

            response.raise_for_status()

            lines = response.aiter_lines()
            event = None

            # Дожидаемся начала обработки запроса.
            async for line in lines:

                print(line)

                if line.startswith("event:"):
                    event = line[6:].strip()

                if event == "start" and line.startswith("data:"):
                    break

            else:
                raise RuntimeError(
                    "Не получено событие start."
                )

            # Явно отменяем выполняющийся запрос.
            print("\n--- Cancellation ---")

            cancel = await client.post(
                f"/requests/{request_id}/cancel"
            )

            print(cancel.status_code)
            print(cancel.json())

            assert cancel.status_code == 202
            assert cancel.json()["status"] == "cancellation_requested"

            # Получаем оставшиеся события потока.
            print("\n--- Remaining events ---")

            final = None

            async for line in lines:

                print(line)

                if line.startswith("event:"):
                    event = line[6:].strip()

                if event == "final" and line.startswith("data:"):
                    final = json.loads(line[5:].strip())

            assert final is not None
            assert final["status"] == "cancelled"

        # Проверяем сохранённое состояние запроса.
        print("\n--- Request status ---")

        state = await client.get(
            f"/requests/{request_id}"
        )

        state.raise_for_status()

        print(json.dumps(
            state.json(),
            ensure_ascii=False,
            indent=2,
        ))

        assert state.json()["status"] == "cancelled"

        print("\nПроверка успешно пройдена.")


if __name__ == "__main__":
    asyncio.run(main())