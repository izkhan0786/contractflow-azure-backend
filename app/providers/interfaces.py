from typing import Protocol
from uuid import UUID

from app.domain.types import DraftResult, Page, Passage, SearchHit


class BlobStore(Protocol):
    async def put(self, key: str, data: bytes, mime_type: str) -> None: ...

    async def get(self, key: str) -> bytes: ...

    async def delete(self, key: str) -> None: ...


class OCR(Protocol):
    async def extract(self, data: bytes, mime_type: str) -> list[Page]: ...


class AI(Protocol):
    async def embed(self, text: str) -> list[float]: ...

    async def draft(self, question: str, hits: list[SearchHit]) -> DraftResult: ...


class Search(Protocol):
    async def index(self, team_id: UUID, passages: list[Passage]) -> None: ...

    async def delete(self, chunk_ids: list[UUID]) -> None: ...

    async def query(
        self, team_id: UUID, question: str, vector: list[float], limit: int
    ) -> list[SearchHit]: ...


class GraphSource(Protocol):
    async def drive_file(self, drive_id: str, item_id: str) -> tuple[str, bytes]: ...

    async def attachment(
        self, user_id: str, message_id: str, attachment_id: str
    ) -> tuple[str, bytes]: ...
