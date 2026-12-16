import asyncio
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from jwt import PyJWTError

from app.core.config import Settings
from app.core.errors import AppError

PASSWORDS = PasswordHasher()
INVALID = "Invalid or expired credentials"


async def hash_password(password: str) -> str:
    if not 12 <= len(password) <= 128:
        raise ValueError("Password must contain 12 to 128 characters")
    return await asyncio.to_thread(PASSWORDS.hash, password)


async def verify_password(password: str, password_hash: str) -> bool:
    try:
        return await asyncio.to_thread(PASSWORDS.verify, password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


class Authenticator:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.keys: dict[str, object] = {}
        self.expires_at = 0.0
        self.last_refresh = -60.0
        self.lock = asyncio.Lock()
        self.http = httpx.AsyncClient(timeout=10, trust_env=False)
        self.issuer = (
            f"https://login.microsoftonline.com/{settings.entra_tenant_id}/v2.0"
        )

    def local_token(self, subject: str) -> str:
        if self.settings.mode != "local" or self.settings.jwt_secret is None:
            raise RuntimeError("Local authentication is disabled")
        now = datetime.now(UTC)
        return jwt.encode(
            {
                "sub": subject,
                "iss": "document-review-local",
                "aud": "document-review-api",
                "iat": now,
                "nbf": now,
                "exp": now + timedelta(minutes=self.settings.token_minutes),
            },
            self.settings.jwt_secret.get_secret_value(),
            algorithm="HS256",
        )

    async def entra_key(self, kid: str) -> object:
        async with self.lock:
            now = time.monotonic()
            if now >= self.expires_at or (
                kid not in self.keys and now - self.last_refresh >= 60
            ):
                self.last_refresh = now
                url = (
                    f"https://login.microsoftonline.com/{self.settings.entra_tenant_id}"
                    "/discovery/v2.0/keys"
                )
                response = await self.http.get(url)
                response.raise_for_status()
                self.keys = {
                    entry["kid"]: jwt.PyJWK.from_dict(entry).key
                    for entry in response.json()["keys"]
                    if entry.get("kty") == "RSA" and "kid" in entry
                }
                self.expires_at = now + 3600
            if kid not in self.keys:
                raise PyJWTError("Unknown signing key")
            return self.keys[kid]

    async def subject(self, token: str) -> str:
        if len(token) > 16_384:
            raise AppError(401, "unauthorized", INVALID)
        options = {"require": ["exp", "iat", "nbf", "sub", "iss", "aud"]}
        try:
            if self.settings.mode == "local":
                assert self.settings.jwt_secret is not None
                claims = jwt.decode(
                    token,
                    self.settings.jwt_secret.get_secret_value(),
                    algorithms=["HS256"],
                    issuer="document-review-local",
                    audience="document-review-api",
                    options=options,
                )
                return str(UUID(claims["sub"]))
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
                raise PyJWTError("Invalid token header")
            key = await self.entra_key(header["kid"])
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                issuer=self.issuer,
                audience=self.settings.entra_audience,
                options=options,
            )
            if (
                claims.get("tid") != self.settings.entra_tenant_id
                or claims.get("ver") != "2.0"
                or self.settings.entra_scope not in claims.get("scp", "").split()
            ):
                raise PyJWTError("Invalid delegated identity")
            return str(UUID(claims["oid"]))
        except (
            PyJWTError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            httpx.HTTPError,
        ) as exc:
            raise AppError(401, "unauthorized", INVALID) from exc

    async def close(self) -> None:
        await self.http.aclose()
