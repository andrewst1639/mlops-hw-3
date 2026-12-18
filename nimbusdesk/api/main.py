import psycopg
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from nimbusdesk.config import load_config
from nimbusdesk.api.confirmation import (
    router as confirmation_router,
)
from nimbusdesk.api.memory import router as memory_router
from nimbusdesk.api.chat import router as chat_router

config = load_config()

app = FastAPI(
    title="NimbusDesk Support Agent",
    version="0.1.0",
)

app.include_router(confirmation_router)
app.include_router(memory_router)
app.include_router(chat_router)

@app.get("/health")
async def health():
    try:
        # Проверяем соединение с БД и доступность pgvector
        async with await psycopg.AsyncConnection.connect(
            config.database.url,
            connect_timeout=3,
        ) as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT extversion FROM pg_extension "
                    "WHERE extname = 'vector'"
                )
                result = await cur.fetchone()

        if result is None:
            return JSONResponse(
                status_code=503,
                content={"status": "error", "pgvector": "missing"},
            )

        return {
            "status": "ok",
            "database": "ok",
            "pgvector": result[0],
            "config": config.agent.name,
        }

    except psycopg.Error:
        return JSONResponse(
            status_code=503,
            content={"status": "error", "database": "unavailable"},
        )
