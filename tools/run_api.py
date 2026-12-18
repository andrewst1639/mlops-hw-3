import argparse
import asyncio
import sys

import uvicorn


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "service",
        choices=["agent", "domain"],
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
    )

    args = parser.parse_args()

    apps = {
        "agent": ("nimbusdesk.api.main:app", 8000),
        "domain": ("nimbusdesk.api.domain:app", 8001),
    }

    app, default_port = apps[args.service]

    config = uvicorn.Config(
        app,
        host=args.host,
        port=args.port or default_port,
    )

    server = uvicorn.Server(config)

    if sys.platform == "win32":
        asyncio.run(
            server.serve(),
            loop_factory=asyncio.SelectorEventLoop,
        )
    else:
        asyncio.run(server.serve())


if __name__ == "__main__":
    main()