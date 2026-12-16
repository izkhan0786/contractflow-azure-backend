import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings
from app.providers.secrets import secret_provider


async def database_url(settings: Settings) -> str:
    return await secret_provider(settings).get(settings.database_secret_name)


class Database:
    def __init__(
        self, url: str, tls: bool = False, pool_size: int = 5, max_overflow: int = 5
    ) -> None:
        self.engine: AsyncEngine = create_async_engine(
            url,
            pool_pre_ping=True,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_timeout=10,
            pool_recycle=900,
            hide_parameters=True,
            connect_args={"ssl": ssl.create_default_context()} if tls else {},
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncSession]:
        async with self.sessions.begin() as session:
            yield session

    async def close(self) -> None:
        await self.engine.dispose()
