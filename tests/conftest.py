import asyncio
import sys


# Совместимость асинхронного Psycopg с Windows
if sys.platform == "win32":
    asyncio.set_event_loop_policy(
        asyncio.WindowsSelectorEventLoopPolicy()
    )
