import asyncio
import json
from time import perf_counter

from nimbusdesk.agent.llm import OllamaClient


async def main():
    client = OllamaClient()

    # Проверяем версию модели.
    model = await client.verify_model()

    print("Model:", model["name"])
    print("Digest:", model["digest"])

    messages = [
        {
            "role": "system",
            "content": (
                "Отвечай только на русском языке. "
                "Давай краткие и точные ответы."
            ),
        },
        {
            "role": "user",
            "content": "Объясни в двух предложениях, что такое RAG.",
        },
    ]

    # Обычный запрос.
    print("\n--- Chat ---")

    result = await client.chat(messages)

    print(result["message"]["content"])
    print("Done reason:", result.get("done_reason"))
    print("Input tokens:", result.get("prompt_eval_count"))
    print("Output tokens:", result.get("eval_count"))

    duration = result.get("eval_duration", 0)

    if duration:
        speed = result["eval_count"] / (duration / 1e9)
        print(f"Generation speed: {speed:.2f} tokens/s")

    # Потоковая генерация.
    print("\n--- Streaming ---")

    start = perf_counter()
    first_token_at = None
    final_event = {}

    async for event in client.stream_chat(messages):
        content = event.get("message", {}).get("content", "")

        if content:
            if first_token_at is None:
                first_token_at = perf_counter()

            print(content, end="", flush=True)

        if event.get("done"):
            final_event = event

    print()

    if first_token_at is not None:
        ttft = (first_token_at - start) * 1000
        print(f"TTFT: {ttft:.2f} ms")

    print(f"Total time: {(perf_counter() - start) * 1000:.2f} ms")
    print("Output tokens:", final_event.get("eval_count"))

    # Проверяем вызов инструмента.
    print("\n--- Tool calling ---")

    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_account",
                "description": (
                    "Получить тариф и сведения "
                    "о текущей учётной записи пользователя."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {},
                    "required": [],
                    "additionalProperties": False,
                },
            },
        },
    ]

    result = await client.chat(
        messages=[
            {
                "role": "system",
                "content": (
                    "Ты помощник технической поддержки. "
                    "Для получения сведений об учётной записи "
                    "обязательно используй доступный инструмент."
                ),
            },
            {
                "role": "user",
                "content": "Какой у меня тариф?",
            },
        ],
        tools=tools,
    )

    print(
        json.dumps(
            result["message"],
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())