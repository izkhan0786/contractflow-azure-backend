import asyncio
import hashlib
import json
import math
import os
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from app.core.database import Database
from app.domain.enums import DocumentStatus
from app.domain.models import Chunk, Document
from app.domain.types import (
    DraftClaim,
    DraftResult,
    EvidenceReference,
    Page,
    Passage,
    SearchHit,
)

WORD_PATTERN = re.compile(r"\b\w{2,}\b", re.UNICODE)
STOP = frozenset("the a an to of and in for is are on with by be as or".split())


def terms(text: str) -> list[str]:
    return [word for word in WORD_PATTERN.findall(text.casefold()) if word not in STOP]


class LocalBlob:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def path(self, key: str) -> Path:
        target = (self.root / key).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError("Invalid blob key")
        return target

    async def put(self, key: str, data: bytes, mime_type: str) -> None:
        def write() -> None:
            path = self.path(key)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(data)

        await asyncio.to_thread(write)

    async def get(self, key: str) -> bytes:
        return await asyncio.to_thread(self.path(key).read_bytes)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self.path(key).unlink, missing_ok=True)


class LocalOCR:
    def __init__(self, max_pages: int) -> None:
        self.max_pages = max_pages

    async def extract(self, data: bytes, mime_type: str) -> list[Page]:
        environment = {
            key: os.environ[key]
            for key in (
                "PATH",
                "LANG",
                "TESSDATA_PREFIX",
                "SYSTEMROOT",
                "WINDIR",
                "TEMP",
                "TMP",
            )
            if key in os.environ
        }
        environment["HOME"] = tempfile.gettempdir()
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "app.providers.local_ocr",
            mime_type,
            str(self.max_pages),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=environment,
        )
        try:
            output, _ = await process.communicate(data)
        except asyncio.CancelledError:
            if process.returncode is None:
                process.kill()
                await process.wait()
            raise
        if process.returncode != 0 or len(output) > 16_000_000:
            raise ValueError("Local document extraction failed")
        return [Page(**page) for page in json.loads(output)]


class LocalAI:
    def __init__(self, dimensions: int) -> None:
        self.dimensions = dimensions

    async def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for word, count in Counter(terms(text)).items():
            digest = hashlib.blake2b(word.encode(), digest_size=8).digest()
            index = int.from_bytes(digest, "big") % self.dimensions
            vector[index] += 1 + math.log(count)
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / norm for value in vector]

    async def draft(self, question: str, hits: list[SearchHit]) -> DraftResult:
        query = set(terms(question))
        candidates = [
            hit for hit in hits if query.intersection(terms(hit.passage.text))
        ][:3]
        claims = []
        for hit in candidates:
            passage = hit.passage
            parts = re.split(r"(?<=[.!?])\s+|\n+", passage.text)
            sentence = max(parts, key=lambda p: len(query.intersection(terms(p))))[:900]
            claims.append(
                DraftClaim(sentence, [EvidenceReference(str(passage.id), sentence)])
            )
        return DraftResult(claims, True)


class LocalSearch:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def index(self, team_id: UUID, passages: list[Passage]) -> None:
        if not passages:
            raise ValueError("Cannot index an empty document")

    async def delete(self, chunk_ids: list[UUID]) -> None:
        if not chunk_ids:
            raise ValueError("Cannot delete an empty batch")

    async def query(
        self, team_id: UUID, question: str, vector: list[float], limit: int
    ) -> list[SearchHit]:
        async with self.db.transaction() as session:
            result = await session.scalars(
                select(Chunk)
                .join(Document, Document.id == Chunk.document_id)
                .where(
                    Document.team_id == team_id,
                    Document.status == DocumentStatus.READY,
                )
                .order_by(Chunk.id)
                .limit(20_000)
            )
            passages = [
                Passage(c.id, c.document_id, c.location, c.text, c.embedding)
                for c in result
            ]
        return await asyncio.to_thread(rank, passages, question, vector, limit)


def rank(
    passages: list[Passage], question: str, vector: list[float], limit: int
) -> list[SearchHit]:
    query = set(terms(question))
    texts = {p.id: terms(p.text) for p in passages}
    lexical = {
        p.id: sum(math.log1p(texts[p.id].count(term)) for term in query)
        / (1 + 0.01 * len(texts[p.id]))
        for p in passages
    }
    semantic = {
        p.id: sum(a * b for a, b in zip(vector, p.embedding, strict=True))
        for p in passages
    }
    fusion: Counter[UUID] = Counter()
    for scores in (lexical, semantic):
        ordered = sorted(passages, key=lambda p: scores[p.id], reverse=True)
        for position, passage in enumerate(ordered[:50], 1):
            if scores[passage.id] > 0:
                fusion[passage.id] += 1 / (60 + position)
    ranked = []
    for passage in passages:
        if passage.id not in fusion:
            continue
        coverage = len(query.intersection(texts[passage.id])) / max(len(query), 1)
        score = 0.7 * coverage + 0.2 * semantic[passage.id] + 3 * fusion[passage.id]
        ranked.append(SearchHit(passage, score))
    return sorted(ranked, key=lambda hit: hit.score, reverse=True)[:limit]


class DisabledGraph:
    async def drive_file(self, drive_id: str, item_id: str) -> tuple[str, bytes]:
        from app.core.errors import AppError

        raise AppError(503, "graph_disabled", "Graph integration is disabled")

    async def attachment(
        self, user_id: str, message_id: str, attachment_id: str
    ) -> tuple[str, bytes]:
        from app.core.errors import AppError

        raise AppError(503, "graph_disabled", "Graph integration is disabled")
