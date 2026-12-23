"""Operate exclusively on the dedicated loopback M2 lab. No inherited PG host."""
import asyncio
import hashlib
import json
from pathlib import Path
import asyncpg
from m2_local import CONFIG, ROOT

SQL = Path(__file__).resolve().parents[1] / "migrations"/"002_postgres.sql"


def options(role):
    state = json.loads(CONFIG.read_text(encoding="utf8"))
    return dict(host="127.0.0.1",port=state["port"],user=role,database="m2",
                password=state["keys"][role],ssl=False,timeout=5,command_timeout=60,
                server_settings={"jit":"off","application_name":"digital-human-m2"})


async def admin():
    return await asyncpg.connect(**options("postgres"))


async def init():
    db = await admin()
    try:
        sql = SQL.read_text(encoding="utf8")
        digest = hashlib.sha256(sql.encode()).hexdigest()
        async with db.transaction():
            await db.execute("SELECT pg_advisory_xact_lock(712002)")
            if not await db.fetchval("SELECT to_regclass('public.knowledge_migrations') IS NOT NULL"):
                await db.execute("""
                    REVOKE CREATE ON SCHEMA public FROM PUBLIC;
                    CREATE EXTENSION vector;
                    CREATE ROLE m2_owner NOLOGIN NOSUPERUSER NOBYPASSRLS;
                    CREATE TABLE public.knowledge_migrations(version int PRIMARY KEY, checksum text NOT NULL);
                    GRANT CREATE ON DATABASE m2 TO m2_owner;
                """)
                for role in ('m2_app','m2_editor'):
                    password = options(role)['password']
                    if not password.replace('_','').replace('-','').isalnum():
                        raise ValueError("Invalid lab key")
                    await db.execute(f"CREATE ROLE {role} LOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT PASSWORD '{password}'")
                await db.execute("SET LOCAL ROLE m2_owner")
                await db.execute(sql)
                await db.execute("RESET ROLE")
                await db.execute("REVOKE CREATE ON DATABASE m2 FROM m2_owner")
                await db.execute("INSERT INTO public.knowledge_migrations VALUES(2,$1)",digest)
            elif await db.fetchval("SELECT checksum FROM public.knowledge_migrations WHERE version=2") != digest:
                raise RuntimeError("M2 migration changed; use a new isolated database or append a migration")
            extra = SQL.with_name("002b_membership.sql").read_text(encoding="utf8")
            revision = hashlib.sha256(extra.encode()).hexdigest()
            installed = await db.fetchval("SELECT checksum FROM public.knowledge_migrations WHERE version=201")
            if not installed:
                await db.execute("SET LOCAL ROLE m2_owner")
                await db.execute(extra)
                await db.execute("RESET ROLE")
                await db.execute("INSERT INTO public.knowledge_migrations VALUES(201,$1)",revision)
            elif revision != installed:
                raise RuntimeError("M2 membership migration mismatch")
        print("M2",digest[:12],"pgvector",await db.fetchval("SELECT extversion FROM pg_extension WHERE extname='vector'"))
    finally:
        await db.close()


if __name__=="__main__":
    asyncio.run(init())
