"""Controlled real-provider rollout/rollback and cancellation in an isolated namespace."""
import argparse
import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx

from nimbusdesk.agent.llm import OllamaClient
from tools.experiment_common import (
    ManagedServices, dump_json, headers, prepare, provision,
    read_trace, snapshot, stream_message, version_info,
)


async def main(args):
    tokens = prepare("baseline")
    await OllamaClient().verify_model()
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=False)
    namespace = provision()
    session = str(uuid4())
    auth = headers(tokens, namespace, "alice")
    result = {
        "namespace": namespace,
        "session_id": session,
        "version_before": version_info("baseline"),
        "steps": [],
    }

    async with ManagedServices("baseline", output, args.port) as services:
        async with httpx.AsyncClient(
            base_url=services.agent_url, timeout=240, trust_env=False
        ) as client:
            prompts = (
                ("baseline", "Какой сейчас тариф нашей организации?"),
                ("candidate", "Какой максимальный размер файла разрешён на Team?"),
                ("baseline", "Есть ли официальный клиент NimbusDesk для Linux?"),
            )
            previous_queries = []
            for number, (config, query) in enumerate(prompts):
                if number:
                    services.env["AGENT_CONFIG"] = config
                    await services.restart_agent()

                request_id = str(uuid4())
                data = await stream_message(
                    client,
                    {"session_id": session, "request_id": request_id, "query": query},
                    auth,
                )
                status = await client.get(f"/requests/{request_id}", headers=auth)
                status.raise_for_status()
                stored = status.json()
                history = next(
                    (event["messages"] for event in data["trace"]["events"]
                     if event["event"] == "history"), []
                )
                history_queries = [
                    message["content"] for message in history
                    if message["role"] == "user"
                ]
                step = {
                    "config": config,
                    "query": query,
                    "response": data,
                    "stored": stored,
                    "history_queries": history_queries,
                    "history_preserved": all(q in history_queries for q in previous_queries),
                }
                result["steps"].append(step)
                dump_json(output / "rollback.json", result)
                print(config, request_id, stored["status"], step["history_preserved"], flush=True)
                assert stored["config"] == config
                assert data["trace"]["config"] == config
                assert stored["session_id"] == session
                assert stored["status"] == "completed", data["final"]
                assert step["history_preserved"], history
                previous_queries.append(query)

            # Prove that the original records remain readable after rollback.
            for step in result["steps"]:
                old = await client.get(
                    f'/requests/{step["stored"]["request_id"]}', headers=auth
                )
                old.raise_for_status()
                assert old.json()["config"] == step["config"]
                assert old.json()["session_id"] == session
            result["rollback_passed"] = True
            result["final_state"] = snapshot(namespace)
            dump_json(output / "rollback.json", result)
            print("Rollback passed", flush=True)

            # Separate request, explicit cancellation immediately after SSE start.
            request_id = str(uuid4())
            body = {
                "session_id": str(uuid4()),
                "request_id": request_id,
                "query": "Сравни ограничения файлов на разных тарифах, "
                         "проверь мой текущий тариф и свободное место.",
            }
            final = None
            event = None
            events = []
            cancelled = None
            async with client.stream(
                "POST", "/chat/stream", json=body, headers=auth
            ) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        data = json.loads(line[5:].strip())
                        events.append({"event": event, "data": data})
                        if event == "start" and cancelled is None:
                            cancel = await client.post(
                                f"/requests/{request_id}/cancel", headers=auth
                            )
                            cancelled = {
                                "http_status": cancel.status_code,
                                "body": cancel.json(),
                            }
                        elif event == "final":
                            final = data
            status = await client.get(f"/requests/{request_id}", headers=auth)
            status.raise_for_status()
            trace, _ = read_trace(namespace, request_id)
            outcome = {
                "cancel_response": cancelled,
                "final": final,
                "stored": status.json(),
                "events": events,
                "trace": trace,
            }
            dump_json(output / "cancellation.json", outcome)
            assert cancelled and cancelled["http_status"] == 202
            assert final and final["status"] == "cancelled"
            assert status.json()["status"] == "cancelled"
            assert trace and trace["status"] == "cancelled"
            print("Cancellation passed; trace_id=" + trace["trace_id"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="results/release/postfix")
    parser.add_argument("--port", type=int, default=8030)
    asyncio.run(main(parser.parse_args()))
