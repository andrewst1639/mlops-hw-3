import argparse
import json

import psycopg

from nimbusdesk.config import PROJECT_ROOT, load_config


def seed_domain(namespace: str = "default") -> None:
    config = load_config()

    data_path = PROJECT_ROOT / "data" / "service_state.json"
    schema_path = PROJECT_ROOT / "nimbusdesk" / "storage" / "schema.sql"

    data = json.loads(data_path.read_text(encoding="utf-8"))
    schema = schema_path.read_text(encoding="utf-8")

    def rows(key: str) -> list[dict]:
        return [
            {**item, "namespace": namespace}
            for item in data[key]
        ]

    with psycopg.connect(config.database.url) as conn:
        with conn.cursor() as cur:
            cur.execute(schema, prepare=False)

            # Сначала загружаем организации, затем связанные сущности.
            cur.executemany(
                """
                INSERT INTO domain_accounts (
                    namespace, tenant_id, name, plan, region,
                    storage_used_gib, storage_limit_gib
                )
                VALUES (
                    %(namespace)s, %(tenant_id)s, %(name)s,
                    %(plan)s, %(region)s,
                    %(storage_used_gib)s, %(storage_limit_gib)s
                )
                ON CONFLICT DO NOTHING
                """,
                rows("accounts"),
            )

            cur.executemany(
                """
                INSERT INTO domain_identities (
                    namespace, user_id, tenant_id, role
                )
                VALUES (
                    %(namespace)s, %(user_id)s,
                    %(tenant_id)s, %(role)s
                )
                ON CONFLICT DO NOTHING
                """,
                rows("identities"),
            )

            cur.executemany(
                """
                INSERT INTO domain_service_statuses (
                    namespace, service_id, region,
                    status, incident_id, description
                )
                VALUES (
                    %(namespace)s, %(service_id)s, %(region)s,
                    %(status)s, %(incident_id)s, %(description)s
                )
                ON CONFLICT DO NOTHING
                """,
                rows("service_statuses"),
            )

            cur.executemany(
                """
                INSERT INTO domain_tickets (
                    namespace, ticket_id, user_id, tenant_id,
                    service_id, subject, description,
                    priority, status
                )
                VALUES (
                    %(namespace)s, %(ticket_id)s, %(user_id)s,
                    %(tenant_id)s, %(service_id)s, %(subject)s,
                    %(description)s, %(priority)s, %(status)s
                )
                ON CONFLICT DO NOTHING
                """,
                rows("tickets"),
            )

    print(f"Domain data initialized: namespace={namespace}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--namespace", default="default")
    args = parser.parse_args()

    seed_domain(args.namespace)
