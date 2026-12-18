import argparse
import json

import psycopg
from psycopg.rows import dict_row

from nimbusdesk.agent.retrieval import search_knowledge
from nimbusdesk.api.auth import Principal
from nimbusdesk.config import load_config


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("query")
    parser.add_argument("--user-id", default="alice")
    parser.add_argument("--namespace", default="default")

    args = parser.parse_args()
    config = load_config()

    with psycopg.connect(
        config.database.url,
        row_factory=dict_row,
    ) as conn:
        identity = conn.execute(
            """
            SELECT user_id, tenant_id, role
            FROM domain_identities
            WHERE namespace = %s AND user_id = %s
            """,
            (args.namespace, args.user_id),
        ).fetchone()

    if identity is None:
        raise ValueError("Unknown user")

    principal = Principal(
        namespace=args.namespace,
        **identity,
    )

    result = search_knowledge(
        args.query,
        principal,
    )

    summary = {
        "config": result["config"],
        "index_version": result["index_version"],
        "duration_ms": result["duration_ms"],
        "candidates_count": len(result["candidates"]),
        "selected": result["selected"],
        "guard_decisions": result["guard_decisions"],
    }

    print(json.dumps(
        summary,
        ensure_ascii=False,
        indent=2,
    ))


if __name__ == "__main__":
    main()
