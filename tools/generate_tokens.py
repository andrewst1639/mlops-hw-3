import json
import secrets

from dotenv import dotenv_values, set_key

from nimbusdesk.config import PROJECT_ROOT


def generate_tokens() -> None:
    env_path = PROJECT_ROOT / ".env"
    data_path = PROJECT_ROOT / "data" / "service_state.json"

    data = json.loads(data_path.read_text(encoding="utf-8"))
    env = dotenv_values(env_path)

    tokens = json.loads(env.get("AUTH_TOKENS_JSON") or "{}")

    # Существующие токены сохраняем при повторном запуске.
    for identity in data["identities"]:
        user_id = identity["user_id"]

        if user_id not in tokens:
            tokens[user_id] = secrets.token_urlsafe(32)

    set_key(
        str(env_path),
        "AUTH_TOKENS_JSON",
        json.dumps(tokens),
    )

    if not env.get("DOMAIN_WRITE_TOKEN"):
        set_key(
            str(env_path),
            "DOMAIN_WRITE_TOKEN",
            secrets.token_urlsafe(32),
        )

    print(f"Authentication configured for {len(tokens)} users")


if __name__ == "__main__":
    generate_tokens()
