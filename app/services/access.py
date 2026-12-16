from uuid import UUID

from app.core.config import Settings
from app.core.database import Database
from app.core.errors import AppError
from app.core.rate_limit import RateLimiter
from app.core.security import Authenticator, hash_password, verify_password
from app.domain.enums import Permission, Role
from app.domain.models import AuditEvent, Membership, Team
from app.repositories.repository import Repository


class IdentityService:
    def __init__(
        self,
        db: Database,
        auth: Authenticator,
        limiter: RateLimiter,
        settings: Settings,
    ) -> None:
        self.db = db
        self.auth = auth
        self.limiter = limiter
        self.settings = settings

    async def authenticate(self, token: str) -> UUID:
        subject = await self.auth.subject(token)
        async with self.db.transaction() as session:
            user = await Repository(session).user_by_subject(subject)
            if user is None:
                raise AppError(403, "not_provisioned", "User has not been provisioned")
            return user.id

    async def login(
        self, email: str, password: str, ip: str, request_id: str
    ) -> tuple[UUID, str]:
        if self.settings.mode != "local":
            raise AppError(404, "not_found", "Use Entra ID to obtain an access token")
        await self.limiter.check(f"login:{ip}", self.settings.login_limit_per_minute)
        email = email.casefold()
        await self.limiter.check(
            f"login-account:{email}", self.settings.login_limit_per_minute
        )
        async with self.db.transaction() as session:
            user = await Repository(session).user_by_email(email)
        if user is None or not user.password_hash:
            await hash_password("dummy-password-for-timing")
            raise AppError(401, "unauthorized", "Invalid credentials")
        if not await verify_password(password, user.password_hash):
            raise AppError(401, "unauthorized", "Invalid credentials")
        async with self.db.transaction() as session:
            repo = Repository(session)
            active = await repo.active_user(user.id, lock=True)
            if active is None or active.password_hash != user.password_hash:
                raise AppError(401, "unauthorized", "Invalid credentials")
            repo.audit("auth.login", user.id, request_id=request_id)
            return user.id, self.auth.local_token(user.subject)


class TeamService:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def authorize(self, team: UUID, actor: UUID, permission: Permission) -> Role:
        async with self.db.transaction() as session:
            return await Repository(session).require_permission(team, actor, permission)

    async def list_teams(self, actor: UUID, request_id: str) -> list[tuple[Team, str]]:
        async with self.db.transaction() as session:
            repo = Repository(session)
            if await repo.active_user(actor, lock=True) is None:
                raise AppError(403, "forbidden", "User is not active")
            teams = await repo.teams_for_user(actor)
            repo.audit("team.listed", actor, request_id=request_id)
            return teams

    async def members(
        self, team: UUID, actor: UUID, offset: int, limit: int, request_id: str
    ) -> list[Membership]:
        async with self.db.transaction() as session:
            repo = Repository(session)
            await repo.require_permission(team, actor, Permission.MEMBERS, lock=True)
            rows = await repo.members(team, offset, limit)
            repo.audit("membership.listed", actor, team, request_id=request_id)
            return rows

    async def update(
        self, team: UUID, actor: UUID, target: UUID, role: Role, request_id: str
    ) -> Membership:
        if actor == target:
            raise AppError(403, "self_change", "Cannot change your own membership")
        async with self.db.transaction() as session:
            repo = Repository(session)
            await repo.lock_team(team)
            await repo.require_permission(team, actor, Permission.MEMBERS, lock=True)
            if await repo.active_user(target, lock=True) is None:
                raise AppError(404, "not_found", "User not found")
            member = await repo.set_membership(team, target, role)
            repo.audit(
                "membership.updated", actor, team, target, {"role": role}, request_id
            )
            return member

    async def remove(
        self, team: UUID, actor: UUID, target: UUID, request_id: str
    ) -> None:
        if actor == target:
            raise AppError(403, "self_change", "Cannot remove your own membership")
        async with self.db.transaction() as session:
            repo = Repository(session)
            await repo.lock_team(team)
            await repo.require_permission(team, actor, Permission.MEMBERS, lock=True)
            await repo.remove_membership(team, target)
            repo.audit("membership.removed", actor, team, target, request_id=request_id)

    async def audit_events(
        self, team: UUID, actor: UUID, offset: int, limit: int, request_id: str
    ) -> list[AuditEvent]:
        async with self.db.transaction() as session:
            repo = Repository(session)
            await repo.require_permission(team, actor, Permission.AUDIT, lock=True)
            rows = await repo.audit_events(team, offset, limit)
            repo.audit("audit.read", actor, team, request_id=request_id)
            return rows
