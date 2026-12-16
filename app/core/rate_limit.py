import hashlib
import time

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert

from app.core.database import Database
from app.core.errors import AppError
from app.domain.models import RateBucket


class RateLimiter:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def check(self, key: str, limit: int) -> None:
        digest = hashlib.sha256(key.encode()).hexdigest()
        window = int(time.time() // 60)
        statement = insert(RateBucket).values(key=digest, window=window, count=1)
        statement = statement.on_conflict_do_update(
            index_elements=[RateBucket.key, RateBucket.window],
            set_={"count": RateBucket.count + 1},
        ).returning(RateBucket.count)
        async with self.db.transaction() as session:
            count = await session.scalar(statement)
            if count == 1:
                await session.execute(
                    delete(RateBucket).where(RateBucket.window < window - 2)
                )
        if count is not None and count > limit:
            raise AppError(429, "rate_limited", "Request limit reached")
