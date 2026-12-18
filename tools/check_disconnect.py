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
            "Сравни ограничения на загрузку файлов "
            "на разных тарифах, проверь мой текущий "
            "тариф и доступное место, а также объясни "
            "возможные причины ошибок при загрузке."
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

            # Дожидаемся начала обработки запроса.
            event = None

            async for line in response.aiter_lines():

                print(line)

                if line.startswith("event:"):
                    event = line[6:].strip()

                if event == "start" and line.startswith("data:"):
                    break

            else:
                raise RuntimeError(
                    "Не получено событие start."
                )

        # Закрываем соединение без явного вызова /cancel.
        print("\n--- Client disconnected ---")

        # Проверяем автоматическую отмену запроса сервером.
        for attempt in range(50):

            state = await client.get(
                f"/requests/{request_id}"
            )

            print(
                f"Попытка {attempt + 1}: "
                f"HTTP {state.status_code}, "
                f"{state.text}"
            )

            if state.status_code == 200:

                status = state.json()["status"]

                if status == "cancelled":
                    break

                if status in {
                    "completed",
                    "failed",
                }:
                    raise RuntimeError(
                        f"Запрос завершился с неожиданным статусом: {status}"
                    )

            await asyncio.sleep(0.1)

        else:
            raise RuntimeError(
                "Не удалось дождаться отмены запроса."
            )

        print("\n--- Request status ---")

        print(json.dumps(
            state.json(),
            ensure_ascii=False,
            indent=2,
        ))

        assert state.json()["status"] == "cancelled"

        print("\nПроверка успешно пройдена.")


if __name__ == "__main__":
    asyncio.run(main())