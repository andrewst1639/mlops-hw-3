import asyncio
import json
import os

from nimbusdesk.agent.tools import AgentTools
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

    tools = AgentTools(
        user=user,
        token=tokens["alice"],
    )

    cases = [
        (
            "search_knowledge",
            {"query": "Какой максимальный размер файла на Team?"},
        ),
        (
            "get_account",
            {},
        ),
        (
            "get_service_status",
            {"service_id": "upload"},
        ),
        (
            "get_ticket",
            {"ticket_id": "T100"},
        ),
        (
            "get_ticket",
            {"ticket_id": "T200"},
        ),
        (
            "get_account",
            {"tenant_id": "borealis"},
        ),
        (
            "get_ticket",
            {},
        ),
        (
            "unknown_tool",
            {},
        ),
        (
            "create_ticket",
            {
                "service_id": "upload",
                "subject": "Медленная загрузка",
                "description": "Файлы загружаются слишком долго.",
                "priority": "P2",
            },
        ),
    ]

    for name, arguments in cases:
        print(f"\n--- {name} ---")

        result = await tools.execute(name, arguments)

        print(
            json.dumps(
                result.data,
                ensure_ascii=False,
                indent=2,
            )
        )

        print(
            "Execution time:",
            result.trace["execution_ms"],
            "ms",
        )


if __name__ == "__main__":
    asyncio.run(main())