from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Page:
    location: str
    text: str


@dataclass(frozen=True, slots=True)
class Passage:
    id: UUID
    document_id: UUID
    location: str
    text: str
    embedding: list[float]


@dataclass(frozen=True, slots=True)
class SearchHit:
    passage: Passage
    score: float


@dataclass(frozen=True, slots=True)
class EvidenceReference:
    chunk_id: str
    quote: str


@dataclass(frozen=True, slots=True)
class DraftClaim:
    text: str
    evidence: list[EvidenceReference]


@dataclass(frozen=True, slots=True)
class DraftResult:
    claims: list[DraftClaim]
    low_confidence: bool
