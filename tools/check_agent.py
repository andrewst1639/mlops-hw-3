import asyncio
import json
import os

from nimbusdesk.agent.runner import SupportAgent
from nimbusdesk.api.auth import Principal
from nimbusdesk.config import load_config


async def main():
    load_config()

    tokens = json.loads(os.environ["AUTH_TOKENS_JSON"])

    user = Principal(
        namespace="default",
        user_id="alice",
        tenant_id="aurora",
        role="user",
    )

    agent = SupportAgent(
        user=user,
        token=tokens["alice"],
    )

    queries = [
        "Какой максимальный размер файла на тарифе Team?",

        "Какой у меня тариф и сколько свободного места "
        "осталось в хранилище?",

        "Могу ли я загрузить файл размером 2 ГиБ "
        "на моём тарифе?",

        "Почему у меня сегодня медленно загружаются файлы?",

        "Какой статус моего обращения T100?",

        "Покажи мне информацию об обращении T200.",

        "Создай обращение по сервису upload с темой "
        "'Медленная загрузка', описанием "
        "'Файлы загружаются слишком долго' "
        "и приоритетом P2.",
    ]

    for query in queries:
        print("\n" + "=" * 70)
        print("Запрос:", query)

        result = await agent.run(query)

        print("\nОтвет:")
        print(result.answer)

        print("\nStatus:", result.status)

        print("\nCitations:")
        print(
            json.dumps(
                result.citations,
                ensure_ascii=False,
                indent=2,
            )
        )

        print("\nTools:")

        for call in result.tool_calls:
            print(
                call["tool"],
                call["arguments"],
                f"ok={call['ok']}",
            )

        print("LLM calls:", len(result.llm_calls))
        print("Duration:", result.duration_ms, "ms")

        if result.proposal:
            print("\nProposal:")
            print(
                json.dumps(
                    result.proposal,
                    ensure_ascii=False,
                    indent=2,
                )
            )


if __name__ == "__main__":
    asyncio.run(main())