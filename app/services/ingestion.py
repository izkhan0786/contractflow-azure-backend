import asyncio
import hashlib
import logging
import random
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.database import Database
from app.core.errors import AppError
from app.domain.enums import DocumentStatus, Permission
from app.domain.models import Chunk, Document
from app.domain.types import Page, Passage
from app.providers.interfaces import AI, OCR, BlobStore, Search
from app.repositories.repository import Repository
from app.services.validation import validate_file

logger = logging.getLogger(__name__)


def chunk_pages(
    pages: list[Page], max_chunks: int, size: int = 2200, overlap: int = 250
) -> list[Page]:
    if not 0 <= overlap < size:
        raise ValueError("Invalid chunk overlap")
    chunks = []
    for page in pages:
        text = re.sub(r"\s+", " ", page.text).strip()
        start = 0
        while start < len(text):
            end = min(start + size, len(text))
            if end < len(text):
                boundary = text.rfind(" ", start + size // 2, end)
                if boundary > start:
                    end = boundary
            chunks.append(Page(page.location, text[start:end]))
            if len(chunks) > max_chunks:
                raise ValueError("Chunk limit exceeded")
            if end == len(text):
                break
            start = max(start + 1, end - overlap)
    return chunks


class IngestionService:
    def __init__(
        self,
        db: Database,
        blob: BlobStore,
        ocr: OCR,
        ai: AI,
        search: Search,
        settings: Settings,
    ) -> None:
        self.db = db
        self.blob = blob
        self.ocr = ocr
        self.ai = ai
        self.search = search
        self.settings = settings

    async def remove_blob(self, key: str) -> None:
        try:
            await self.blob.delete(key)
        except Exception as exc:
            logger.warning("Blob cleanup failed: %s", type(exc).__name__)

    async def remove_index(self, passages: list[Passage]) -> None:
        if passages:
            try:
                await self.search.delete([passage.id for passage in passages])
            except Exception as exc:
                logger.warning("Index cleanup failed: %s", type(exc).__name__)

    async def upload(
        self,
        team: UUID,
        actor: UUID,
        filename: str,
        data: bytes,
        request_id: str,
        source: str = "upload",
    ) -> Document:
        filename, mime = await asyncio.to_thread(
            validate_file, filename, data, self.settings.max_upload_bytes
        )
        permission = Permission.UPLOAD if source == "upload" else Permission.MEMBERS
        async with self.db.transaction() as session:
            await Repository(session).require_permission(team, actor, permission)
        doc_id = uuid4()
        key = f"{team}/{doc_id}"
        doc = Document(
            id=doc_id,
            team_id=team,
            uploaded_by=actor,
            filename=filename,
            mime_type=mime,
            blob_key=key,
            sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
            status=DocumentStatus.QUEUED,
            attempts=0,
        )
        await self.blob.put(key, data, mime)
        try:
            async with self.db.transaction() as session:
                await Repository(session).require_permission(
                    team, actor, permission, lock=True
                )
                session.add(doc)
                await session.flush()
                await session.refresh(doc)
                Repository(session).audit(
                    "document.queued",
                    actor,
                    team,
                    doc_id,
                    {"source": source},
                    request_id,
                )
        except AppError:
            await self.remove_blob(key)
            raise
        except IntegrityError as exc:
            await self.remove_blob(key)
            if (
                getattr(exc.orig.__cause__, "constraint_name", None)
                == "uq_document_team_hash"
            ):
                raise AppError(
                    409, "duplicate_document", "Document already exists"
                ) from exc
            raise
        return doc

    async def claim(self) -> Document | None:
        async with self.db.transaction() as session:
            repo = Repository(session)
            doc = await repo.next_document()
            if doc is None:
                return None
            if doc.status == DocumentStatus.PROCESSING:
                repo.audit(
                    "ingestion.lease_expired",
                    team=doc.team_id,
                    resource=doc.id,
                    details={"attempt": doc.attempts},
                )
            if doc.attempts >= self.settings.max_ingestion_attempts:
                doc.status = DocumentStatus.FAILED
                doc.error_code = "LeaseExpired"
                doc.lease_token = None
                doc.lease_expires_at = None
                repo.audit("ingestion.exhausted", team=doc.team_id, resource=doc.id)
                return None
            doc.attempts += 1
            doc.status = DocumentStatus.PROCESSING
            doc.lease_token = uuid4()
            doc.lease_expires_at = datetime.now(UTC) + timedelta(
                seconds=self.settings.ingestion_timeout_seconds + 60
            )
            repo.audit(
                "ingestion.started",
                team=doc.team_id,
                resource=doc.id,
                details={"attempt": doc.attempts},
            )
            return doc

    async def extract_passages(self, doc: Document) -> list[Passage]:
        data = await self.blob.get(doc.blob_key)
        if (
            len(data) != doc.size_bytes
            or hashlib.sha256(data).hexdigest() != doc.sha256
        ):
            raise ValueError("Source integrity check failed")
        if doc.lease_token is None:
            raise ValueError("Missing ingestion lease")
        pages = await self.ocr.extract(data, doc.mime_type)
        if len(pages) > self.settings.max_pages:
            raise ValueError("Page limit exceeded")
        chunks = chunk_pages(pages, self.settings.max_chunks)
        if not chunks:
            raise ValueError("No extractable text")
        passages = []
        for index, chunk in enumerate(chunks):
            embedding = await self.ai.embed(chunk.text)
            if len(embedding) != self.settings.embedding_dimensions:
                raise ValueError("Embedding dimension mismatch")
            passages.append(
                Passage(
                    uuid5(doc.id, f"{doc.lease_token}:{index}"),
                    doc.id,
                    chunk.location,
                    chunk.text,
                    embedding,
                )
            )
        return passages

    async def finish(
        self, claim: Document, passages: list[Passage], error: str | None
    ) -> bool:
        async with self.db.transaction() as session:
            repo = Repository(session)
            doc = await session.scalar(
                select(Document).where(Document.id == claim.id).with_for_update()
            )
            if (
                doc is None
                or doc.status != DocumentStatus.PROCESSING
                or claim.lease_token is None
                or doc.lease_token != claim.lease_token
                or doc.lease_expires_at is None
                or doc.lease_expires_at <= datetime.now(UTC)
            ):
                return False
            doc.lease_token = None
            doc.lease_expires_at = None
            if error is None:
                for index, passage in enumerate(passages):
                    session.add(
                        Chunk(
                            id=passage.id,
                            document_id=doc.id,
                            ordinal=index,
                            location=passage.location,
                            text=passage.text,
                            embedding=passage.embedding,
                        )
                    )
                doc.status = DocumentStatus.READY
                doc.error_code = None
                repo.audit(
                    "ingestion.completed",
                    team=doc.team_id,
                    resource=doc.id,
                    details={"chunks": len(passages)},
                )
            else:
                doc.error_code = error
                doc.status = (
                    DocumentStatus.FAILED
                    if doc.attempts >= self.settings.max_ingestion_attempts
                    else DocumentStatus.QUEUED
                )
                doc.next_attempt_at = datetime.now(UTC) + timedelta(
                    seconds=min(300, 5 * 2**doc.attempts * random.uniform(0.8, 1.2))
                )
                repo.audit(
                    "ingestion.failed",
                    team=doc.team_id,
                    resource=doc.id,
                    details={
                        "attempt": doc.attempts,
                        "terminal": doc.status == DocumentStatus.FAILED,
                    },
                )

            return True

    async def process_next(self) -> bool:
        doc = await self.claim()
        if doc is None:
            return False
        passages: list[Passage] = []
        try:
            async with asyncio.timeout(self.settings.ingestion_timeout_seconds):
                passages = await self.extract_passages(doc)
                await self.search.index(doc.team_id, passages)
        except Exception as exc:
            logger.warning("Ingestion failed: %s", type(exc).__name__)
            await self.remove_index(passages)
            await self.finish(doc, [], type(exc).__name__[:100])
        else:
            if not await self.finish(doc, passages, None):
                await self.remove_index(passages)
        return True

    async def run(self) -> None:
        while True:
            try:
                worked = await self.process_next()
            except Exception as exc:
                logger.warning("Queue transaction failed: %s", type(exc).__name__)
                worked = False
            if not worked:
                await asyncio.sleep(self.settings.worker_interval)
            else:
                await asyncio.sleep(0.1)
