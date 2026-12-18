import json
import os

from time import perf_counter
from uuid import uuid4

import httpx

from nimbusdesk.config import load_config


def main():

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
            "Какой максимальный размер файла "
            "на тарифе Team?"
        ),
    }

    started = perf_counter()
    first_text_ms = None
    event = None

    with httpx.Client(
        base_url="http://127.0.0.1:8000",
        headers=headers,
        timeout=180,
        trust_env=False,
    ) as client:

        with client.stream(
            "POST",
            "/chat/stream",
            json=body,
        ) as response:

            response.raise_for_status()

            for line in response.iter_lines():

                if line.startswith("event:"):
                    event = line[6:].strip()

                elif line.startswith("data:"):

                    data = json.loads(line[5:].strip())

                    if event == "start":
                        print("--- Stream started ---")

                    elif event == "delta":

                        text = data["text"]

                        if first_text_ms is None and text.strip():

                            first_text_ms = round(
                                (perf_counter() - started) * 1000,
                                2,
                            )

                        print(
                            text,
                            end="",
                            flush=True,
                        )

                    elif event == "reset":

                        print("\n--- Draft reset ---")

                    elif event == "tool":

                        print(
                            f"\n[Tool: {data['name']}] "
                            f"ok={data['ok']}"
                        )

                    elif event == "final":

                        print("\n\n--- Final result ---")

                        print(json.dumps(
                            data,
                            ensure_ascii=False,
                            indent=2,
                        ))

                        print(
                            f"\nClient TTFT: "
                            f"{first_text_ms} ms"
                        )

                    elif event == "error":

                        print(f"\nError: {data}")


if __name__ == "__main__":
    main()