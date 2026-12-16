from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest

from app.core.config import Settings
from app.core.errors import AppError
from app.core.security import Authenticator, hash_password, verify_password
from app.domain.enums import PERMISSIONS, Permission, Role

SECRET = "not-a-deployed-secret-used-for-unit-tests-only"


async def test_password_hashing_preserves_whitespace() -> None:
    password = " a strong long password "
    hashed = await hash_password(password)
    assert hashed != password
    assert await verify_password(password, hashed)
    assert not await verify_password(password.strip(), hashed)
    assert not await verify_password(password, "not-a-hash")


async def test_jwt_signature_expiry_and_audience() -> None:
    settings = Settings(
        database_url="postgresql+asyncpg://review:pass@localhost/review",
        jwt_secret=SECRET,
    )
    auth = Authenticator(settings)
    identity = str(uuid4())
    try:
        token = auth.local_token(identity)
        assert await auth.subject(token) == identity
        now = datetime.now(UTC)
        expired = jwt.encode(
            {
                "sub": identity,
                "iss": "document-review-local",
                "aud": "document-review-api",
                "iat": now - timedelta(hours=2),
                "nbf": now - timedelta(hours=2),
                "exp": now - timedelta(hours=1),
            },
            SECRET,
            algorithm="HS256",
        )
        wrong_audience = jwt.encode(
            {
                "sub": identity,
                "iss": "document-review-local",
                "aud": "wrong",
                "iat": now,
                "nbf": now,
                "exp": now + timedelta(minutes=1),
            },
            SECRET,
            algorithm="HS256",
        )
        for bad in (expired, wrong_audience, token + "tampered"):
            with pytest.raises(AppError) as exc:
                await auth.subject(bad)
            assert exc.value.status == 401
    finally:
        await auth.close()


def test_roles_separate_author_and_reviewer() -> None:
    assert Permission.REVIEW not in PERMISSIONS[Role.AUTHOR]
    assert Permission.DRAFT not in PERMISSIONS[Role.REVIEWER]
    assert Permission.UPLOAD not in PERMISSIONS[Role.VIEWER]
    assert Permission.AUDIT in PERMISSIONS[Role.ADMIN]
