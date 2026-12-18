from pathlib import Path

import psycopg

from nimbusdesk.config import load_config


def init_agent_storage():
    cfg = load_config()

    root = Path(__file__).resolve().parents[1]
    schema_path = root / "nimbusdesk/storage/agent.sql"

    schema = schema_path.read_text(encoding="utf-8")

    with psycopg.connect(str(cfg.database.url)) as conn:
        with conn.cursor() as cur:
            cur.execute(schema, prepare=False)


if __name__ == "__main__":
    init_agent_storage()

    print("Agent storage initialized")