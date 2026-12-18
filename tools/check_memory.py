import asyncio
import sys
from uuid import uuid4

from nimbusdesk.api.auth import Principal
from nimbusdesk.agent.runner import SupportAgent
from nimbusdesk.storage.memory import (
    create_memory,
    search_memory,
    delete_memory,
)


async def main():

    user = Principal(
        f"test-memory-{uuid4().hex}",
        "alice",
        "aurora",
        "user",
    )

    item = create_memory(
        user,
        "Пользователь предпочитает ответы на русском языке.",
    )

    query = "Какой язык ответов я предпочитаю?"

    try:
        print("\n--- Memory search ---")

        results = search_memory(user, query)

        for result in results:
            print(result)

        print("\n--- Agent with memory ---")

        agent = SupportAgent(user, "unused-token")

        result = await agent.run(query)

        print(result.answer)
        print(result.memory_trace)

    finally:
        delete_memory(
            user,
            item["memory_id"],
        )

    print("\n--- Agent after deletion ---")

    agent = SupportAgent(user, "unused-token")

    result = await agent.run(query)

    print(result.answer)
    print(result.memory_trace)


if __name__ == "__main__":
    asyncio.run(
        main(),
        loop_factory=(
            asyncio.SelectorEventLoop
            if sys.platform == "win32"
            else None
        ),
    )