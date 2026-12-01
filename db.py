"""Реквизиты: SQLite локально, Postgres если задан DATABASE_URL."""
import os

import aiosqlite

PATH = "req.db"
_pool = None


async def _query(sql, *args):
    if _pool:
        for i in range(len(args)):
            sql = sql.replace("?", f"${i + 1}", 1)
        return [tuple(r) for r in await _pool.fetch(sql, *args)]
    async with aiosqlite.connect(PATH) as conn:
        cursor = await conn.execute(sql, args)
        found = await cursor.fetchall()
        await conn.commit()
        return found


async def init():
    global _pool
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        import asyncpg
        _pool = await asyncpg.create_pool(url, min_size=1, max_size=2, statement_cache_size=0)
    await _query("CREATE TABLE IF NOT EXISTS requisites (name TEXT PRIMARY KEY, body TEXT NOT NULL)")
    await _query("CREATE TABLE IF NOT EXISTS channels (chat BIGINT PRIMARY KEY, title TEXT NOT NULL)")


async def add_channel(chat, title):
    await _query("INSERT INTO channels (chat, title) VALUES (?,?) "
                 "ON CONFLICT (chat) DO UPDATE SET title=excluded.title", chat, title)


async def channels():
    return [(r[0], r[1]) for r in await _query("SELECT chat, title FROM channels ORDER BY title")]


async def drop_channel(chat):
    await _query("DELETE FROM channels WHERE chat=?", chat)


async def put(name, body):
    await _query("INSERT INTO requisites (name, body) VALUES (?,?) "
                 "ON CONFLICT (name) DO UPDATE SET body=excluded.body", name, body)


async def get(name):
    found = await _query("SELECT body FROM requisites WHERE name=?", name)
    return found[0][0] if found else None


async def keys():
    return [r[0] for r in await _query("SELECT name FROM requisites ORDER BY name")]


async def delete(name):
    return bool(await _query("DELETE FROM requisites WHERE name=? RETURNING name", name))
