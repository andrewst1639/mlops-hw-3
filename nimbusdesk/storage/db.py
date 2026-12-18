import psycopg
from psycopg.rows import dict_row

from nimbusdesk.config import load_config


config = load_config()


async def connect():
    return await psycopg.AsyncConnection.connect(
        config.database.url,
        row_factory=dict_row,
        connect_timeout=3,
    )


async def fetch_one(
    query: str,
    params: tuple = (),
) -> dict | None:
    async with await connect() as conn:
        async with conn.cursor() as cur:
            await cur.execute(query, params)
            return await cur.fetchone()
