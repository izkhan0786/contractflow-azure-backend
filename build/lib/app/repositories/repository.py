from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.domain.enums import PERMISSIONS, DocumentStatus, Permission, Role
from app.domain.models import AuditEvent, Chunk, Document, Draft, Membership, Team, User
from app.domain.types import Passage, SearchHit


class Repository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def user_by_subject(self, subject: str) -> User | None:
        return await self.session.scalar(
            select(User).where(User.subject == subject, User.active.is_(True))
        )

    async def user_by_email(self, email: str) -> User | None:
        return await self.session.scalar(
            select(User).where(User.email == email, User.active.is_(True))
        )

    async def active_user(self, actor: UUID, lock: bool = False) -> User | None:
        statement = select(User).where(User.id == actor, User.active.is_(True))
        if lock:
            statement = statement.with_for_update(read=True)
        return await self.session.scalar(statement)

    async def require_permission(
        self, team_id: UUID, actor: UUID, permission: Permission, lock: bool = False
    ) -> Role:
        statement = (
            select(Membership)
            .join(User, User.id == Membership.user_id)
            .where(
                Membership.team_id == team_id,
                Membership.user_id == actor,
                User.active.is_(True),
            )
        )
        if lock:
            statement = statement.with_for_update(read=True, of=(Membership, User))
        membership = await self.session.scalar(statement)
        if membership is None or permission not in PERMISSIONS[Role(membership.role)]:
            raise AppError(403, "forbidden", "Team permission required")
        return Role(membership.role)

    async def lock_team(self, team_id: UUID) -> None:
        team = await self.session.scalar(
            select(Team).where(Team.id == team_id).with_for_update(key_share=True)
        )
        if team is None:
            raise AppError(404, "not_found", "Team not found")

    async def teams_for_user(self, actor: UUID) -> list[tuple[Team, str]]:
        rows = await self.session.execute(
            select(Team, Membership.role)
            .join(Membership)
            .where(Membership.user_id == actor)
            .order_by(Team.name, Team.id)
        )
        return [(team, role) for team, role in rows]

    async def members(self, team: UUID, offset: int, limit: int) -> list[Membership]:
        result = await self.session.scalars(
            select(Membership)
            .where(Membership.team_id == team)
            .order_by(Membership.user_id)
            .offset(offset)
            .limit(limit)
        )
        return list(result)

    async def set_membership(self, team: UUID, actor: UUID, role: Role) -> Membership:
        membership = await self.session.get(Membership, (team, actor))
        if membership is None:
            membership = Membership(team_id=team, user_id=actor, role=role)
            self.session.add(membership)
        else:
            membership.role = role
        return membership

    async def remove_membership(self, team: UUID, actor: UUID) -> None:
        membership = await self.session.get(Membership, (team, actor))
        if membership is None:
            raise AppError(404, "not_found", "Membership not found")
        await self.session.delete(membership)

    async def audit_events(
        self, team: UUID, offset: int, limit: int
    ) -> list[AuditEvent]:
        result = await self.session.scalars(
            select(AuditEvent)
            .where(AuditEvent.team_id == team)
            .order_by(AuditEvent.id.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(result)

    async def document(
        self, team_id: UUID, doc_id: UUID, lock: bool = False
    ) -> Document:
        statement = select(Document).where(
            Document.team_id == team_id, Document.id == doc_id
        )
        if lock:
            statement = statement.with_for_update()
        result = await self.session.scalar(statement)
        if result is None:
            raise AppError(404, "not_found", "Document not found")
        return result

    async def documents(self, team_id: UUID, offset: int, limit: int) -> list[Document]:
        result = await self.session.scalars(
            select(Document)
            .where(Document.team_id == team_id)
            .order_by(Document.created_at.desc(), Document.id)
            .offset(offset)
            .limit(limit)
        )
        return list(result)

    async def next_document(self) -> Document | None:
        return await self.session.scalar(
            select(Document)
            .where(
                or_(
                    and_(
                        Document.status == DocumentStatus.QUEUED,
                        Document.next_attempt_at <= func.now(),
                    ),
                    and_(
                        Document.status == DocumentStatus.PROCESSING,
                        Document.lease_expires_at <= func.now(),
                    ),
                )
            )
            .order_by(Document.created_at, Document.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )

    async def verified_hits(
        self, team_id: UUID, hits: list[SearchHit]
    ) -> list[SearchHit]:
        if not hits:
            return []
        ids = {hit.passage.id for hit in hits}
        result = await self.session.scalars(
            select(Chunk)
            .join(Document)
            .where(
                Chunk.id.in_(ids),
                Document.team_id == team_id,
                Document.status == DocumentStatus.READY,
            )
        )
        chunks = {chunk.id: chunk for chunk in result}
        verified = []
        for hit in hits:
            chunk = chunks.get(hit.passage.id)
            if chunk is not None:
                verified.append(
                    SearchHit(
                        Passage(
                            chunk.id,
                            chunk.document_id,
                            chunk.location,
                            chunk.text,
                            chunk.embedding,
                        ),
                        hit.score,
                    )
                )
        return verified

    async def draft(self, team_id: UUID, draft_id: UUID, lock: bool = False) -> Draft:
        statement = select(Draft).where(Draft.team_id == team_id, Draft.id == draft_id)
        if lock:
            statement = statement.with_for_update()
        result = await self.session.scalar(statement)
        if result is None:
            raise AppError(404, "not_found", "Draft not found")
        return result

    async def drafts(self, team_id: UUID, offset: int, limit: int) -> list[Draft]:
        result = await self.session.scalars(
            select(Draft)
            .where(Draft.team_id == team_id)
            .order_by(Draft.created_at.desc(), Draft.id)
            .offset(offset)
            .limit(limit)
        )
        return list(result)

    def audit(
        self,
        action: str,
        actor: UUID | None = None,
        team: UUID | None = None,
        resource: UUID | str | None = None,
        details: dict[str, str | int | bool] | None = None,
        request_id: str | None = None,
    ) -> None:
        self.session.add(
            AuditEvent(
                actor_id=actor,
                team_id=team,
                action=action,
                resource_id=str(resource) if resource else None,
                details=details or {},
                request_id=request_id,
            )
        )
