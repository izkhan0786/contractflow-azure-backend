import asyncio

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.core.config import get_settings
from app.core.container import build_container
from app.core.database import Database, database_url
from app.providers.azure import AzureSearch


async def deploy() -> None:
    settings = get_settings()
    if (
        settings.mode != "azure"
        or settings.database_secret_name != "migration-database-url"
    ):
        raise RuntimeError("Migration job requires its dedicated Azure identity")
    await asyncio.to_thread(command.upgrade, Config("alembic.ini"), "head")
    runtime_settings = settings.model_copy(
        update={"database_secret_name": "database-url"}
    )
    runtime = make_url(await database_url(runtime_settings))
    if runtime.username != "review_runtime" or runtime.password is None:
        raise RuntimeError("Unexpected runtime database identity")
    db = Database(await database_url(settings), tls=True)
    try:
        async with db.engine.begin() as connection:
            await connection.execute(text("SELECT pg_advisory_xact_lock(79324621)"))
            exists = await connection.scalar(
                text("SELECT 1 FROM pg_roles WHERE rolname = 'review_runtime'")
            )
            if not exists:
                await connection.execute(text("CREATE ROLE review_runtime LOGIN"))
            await connection.execute(
                text("""
                CREATE OR REPLACE FUNCTION pg_temp.set_runtime_password(value text)
                RETURNS void LANGUAGE plpgsql AS $$
                BEGIN
                    EXECUTE format('ALTER ROLE review_runtime PASSWORD %L', value);
                END;
                $$
            """)
            )
            await connection.execute(
                text("SELECT pg_temp.set_runtime_password(:password)"),
                {"password": runtime.password},
            )
            for query in (
                "REVOKE CREATE ON SCHEMA public FROM PUBLIC",
                "GRANT USAGE ON SCHEMA public TO review_runtime",
                "GRANT SELECT, INSERT, UPDATE ON users, teams, documents, drafts "
                "TO review_runtime",
                "GRANT SELECT, INSERT, UPDATE, DELETE ON memberships, rate_buckets "
                "TO review_runtime",
                "GRANT SELECT, INSERT ON chunks, audit_events TO review_runtime",
                "GRANT USAGE, SELECT ON SEQUENCE audit_events_id_seq TO review_runtime",
            ):
                await connection.execute(text(query))
    finally:
        await db.close()
    services = await build_container(settings)
    try:
        if not isinstance(services.search, AzureSearch):
            raise RuntimeError("Search setup requires Azure Search")
        await services.search.create_index()
    finally:
        await services.close()


if __name__ == "__main__":
    asyncio.run(deploy())
