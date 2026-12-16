import hashlib
from datetime import UTC, datetime
from uuid import UUID

import httpx

from app.core.config import Settings
from app.core.database import Database
from app.core.errors import AppError
from app.core.rate_limit import RateLimiter
from app.domain.enums import DocumentStatus, Permission
from app.domain.models import Document
from app.providers.interfaces import BlobStore, GraphSource
from app.repositories.repository import Repository
from app.services.ingestion import IngestionService


class DocumentService:
    def __init__(
        self,
        db: Database,
        blob: BlobStore,
        graph: GraphSource,
        ingestion: IngestionService,
        limiter: RateLimiter,
        settings: Settings,
    ) -> None:
        self.db = db
        self.blob = blob
        self.graph = graph
        self.ingestion = ingestion
        self.limiter = limiter
        self.settings = settings

    async def upload(
        self, team: UUID, actor: UUID, filename: str, data: bytes, request_id: str
    ) -> Document:
        async with self.db.transaction() as session:
            await Repository(session).require_permission(team, actor, Permission.UPLOAD)
        await self.limiter.check(f"team-upload:{team}", self.settings.team_upload_limit)
        return await self.ingestion.upload(team, actor, filename, data, request_id)

    async def list(
        self, team: UUID, actor: UUID, offset: int, limit: int, request_id: str
    ) -> list[Document]:
        async with self.db.transaction() as session:
            repo = Repository(session)
            await repo.require_permission(team, actor, Permission.READ, lock=True)
            docs = await repo.documents(team, offset, limit)
            repo.audit("document.listed", actor, team, request_id=request_id)
            return docs

    async def get(
        self, team: UUID, actor: UUID, doc_id: UUID, request_id: str
    ) -> Document:
        async with self.db.transaction() as session:
            repo = Repository(session)
            await repo.require_permission(team, actor, Permission.READ, lock=True)
            doc = await repo.document(team, doc_id)
            repo.audit("document.read", actor, team, doc_id, request_id=request_id)
            return doc

    async def download(
        self, team: UUID, actor: UUID, doc_id: UUID, request_id: str
    ) -> tuple[str, bytes]:
        async with self.db.transaction() as session:
            repo = Repository(session)
            await repo.require_permission(team, actor, Permission.READ)
            doc = await repo.document(team, doc_id)
        data = await self.blob.get(doc.blob_key)
        if (
            len(data) != doc.size_bytes
            or hashlib.sha256(data).hexdigest() != doc.sha256
        ):
            raise AppError(
                503, "integrity_error", "Stored document integrity check failed"
            )
        async with self.db.transaction() as session:
            repo = Repository(session)
            await repo.require_permission(team, actor, Permission.READ, lock=True)
            repo.audit(
                "document.downloaded", actor, team, doc_id, request_id=request_id
            )
        return doc.filename, data

    async def retry(
        self, team: UUID, actor: UUID, doc_id: UUID, request_id: str
    ) -> Document:
        async with self.db.transaction() as session:
            await Repository(session).require_permission(team, actor, Permission.UPLOAD)
        await self.limiter.check(f"team-upload:{team}", self.settings.team_upload_limit)
        async with self.db.transaction() as session:
            repo = Repository(session)
            await repo.require_permission(team, actor, Permission.UPLOAD, lock=True)
            doc = await repo.document(team, doc_id, lock=True)
            if doc.status != DocumentStatus.FAILED:
                raise AppError(
                    409, "invalid_transition", "Only failed documents can retry"
                )
            doc.status = DocumentStatus.QUEUED
            doc.attempts = 0
            doc.error_code = None
            doc.next_attempt_at = datetime.now(UTC)
            repo.audit("document.retried", actor, team, doc_id, request_id=request_id)
            return doc

    async def authorize_import(self, team: UUID, actor: UUID, source: str) -> None:
        async with self.db.transaction() as session:
            await Repository(session).require_permission(
                team, actor, Permission.MEMBERS
            )
        allowed = self.settings.graph_sources.get(str(team), [])
        if not self.settings.graph_enabled or source not in allowed:
            raise AppError(
                403, "graph_scope", "Graph source not allowlisted for this team"
            )
        await self.limiter.check(f"team-upload:{team}", self.settings.team_upload_limit)

    async def sharepoint(
        self, team: UUID, actor: UUID, drive_id: str, item_id: str, request_id: str
    ) -> Document:
        await self.authorize_import(team, actor, f"drive:{drive_id}")
        try:
            name, data = await self.graph.drive_file(drive_id, item_id)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise AppError(502, "graph_failed", "Graph import failed") from exc
        return await self.ingestion.upload(
            team, actor, name, data, request_id, "sharepoint"
        )

    async def outlook(
        self,
        team: UUID,
        actor: UUID,
        mailbox: UUID,
        message_id: str,
        attachment_id: str,
        request_id: str,
    ) -> Document:
        await self.authorize_import(team, actor, f"mail:{mailbox}")
        try:
            name, data = await self.graph.attachment(
                str(mailbox), message_id, attachment_id
            )
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise AppError(502, "graph_failed", "Graph import failed") from exc
        return await self.ingestion.upload(
            team, actor, name, data, request_id, "outlook"
        )
