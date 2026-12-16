import asyncio
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

import httpx

from app.core.config import Settings
from app.core.database import Database
from app.core.errors import AppError
from app.core.rate_limit import RateLimiter
from app.domain.enums import DraftStatus, Permission
from app.domain.models import Draft
from app.domain.types import DraftResult, SearchHit
from app.providers.interfaces import AI, Search
from app.repositories.repository import Repository
from app.services.validation import safe_passage

ABSTENTION = "Insufficient verified evidence to prepare a supported reply."
PIPELINE_VERSION = "quote-grounded-v2"
CITATION = re.compile(r"\[[0-9a-f-]{36}\]", re.IGNORECASE)
NUMBER = re.compile(r"\b\d+(?:[.,:/-]\d+)*%?")
MIN_SCORE = 0.5


@dataclass(frozen=True, slots=True)
class ValidatedDraft:
    reply: str
    citations: list[dict[str, str | float]]
    reasons: list[str]

    @property
    def low_confidence(self) -> bool:
        return bool(self.reasons)


def abstain(reason: str) -> ValidatedDraft:
    return ValidatedDraft(ABSTENTION, [], [reason])


def validate_draft(result: DraftResult, hits: list[SearchHit]) -> ValidatedDraft:
    allowed = {str(hit.passage.id): hit for hit in hits}
    if not 1 <= len(result.claims) <= 12:
        return abstain("no_supported_claims")
    lines = []
    citations: dict[tuple[str, str], dict[str, str | float]] = {}
    scores = []
    paraphrased = False
    for claim in result.claims:
        text = claim.text.strip()
        if (
            not 1 <= len(text) <= 900
            or "\n" in text
            or "\r" in text
            or CITATION.search(text)
            or not safe_passage(text)
            or not 1 <= len(claim.evidence) <= 3
        ):
            return abstain("invalid_claim")
        refs = []
        quotes = []
        for reference in claim.evidence:
            hit = allowed.get(reference.chunk_id)
            quote = reference.quote.strip()
            if (
                hit is None
                or not 12 <= len(quote) <= 900
                or quote not in hit.passage.text
                or not safe_passage(quote)
                or not math.isfinite(hit.score)
            ):
                return abstain("unverified_evidence")
            passage = hit.passage
            refs.append(reference.chunk_id)
            quotes.append(quote)
            scores.append(hit.score)
            citations[(reference.chunk_id, quote)] = {
                "chunk_id": reference.chunk_id,
                "document_id": str(passage.document_id),
                "location": passage.location,
                "excerpt": passage.text,
                "quote": quote,
                "score": hit.score,
            }
        if not set(NUMBER.findall(text)) <= set(NUMBER.findall(" ".join(quotes))):
            return abstain("unsupported_numeric_claim")
        if not any(text in quote for quote in quotes):
            paraphrased = True
        lines.append(f"{text} " + " ".join(f"[{key}]" for key in dict.fromkeys(refs)))
    reasons = []
    if result.low_confidence:
        reasons.append("provider_uncertainty")
    if min(scores) < MIN_SCORE:
        reasons.append("weak_retrieval")
    if paraphrased:
        reasons.append("paraphrased_claim")
    return ValidatedDraft("\n\n".join(lines), list(citations.values()), reasons)


class DraftService:
    def __init__(
        self,
        db: Database,
        ai: AI,
        search: Search,
        limiter: RateLimiter,
        settings: Settings,
    ) -> None:
        self.db = db
        self.ai = ai
        self.search = search
        self.limiter = limiter
        self.settings = settings

    async def retrieve(
        self, team: UUID, actor: UUID, question: str, permission: Permission
    ) -> list[SearchHit]:
        async with self.db.transaction() as session:
            await Repository(session).require_permission(team, actor, permission)
        if not safe_passage(question):
            return []
        vector = await self.ai.embed(question)
        candidates = await self.search.query(team, question, vector, 24)
        async with self.db.transaction() as session:
            repo = Repository(session)
            await repo.require_permission(team, actor, permission, lock=True)
            verified = await repo.verified_hits(team, candidates)
        return [
            hit
            for hit in verified
            if math.isfinite(hit.score) and safe_passage(hit.passage.text)
        ][:6]

    async def search_documents(
        self, team: UUID, actor: UUID, question: str, request_id: str
    ) -> list[SearchHit]:
        async with self.db.transaction() as session:
            await Repository(session).require_permission(team, actor, Permission.READ)
        await self.limiter.check(f"team-ai:{team}", self.settings.team_ai_limit)
        try:
            async with asyncio.timeout(self.settings.draft_timeout_seconds):
                hits = await self.retrieve(team, actor, question, Permission.READ)
        except (TimeoutError, httpx.HTTPError) as exc:
            raise AppError(
                503, "retrieval_unavailable", "Retrieval temporarily unavailable"
            ) from exc
        async with self.db.transaction() as session:
            repo = Repository(session)
            await repo.require_permission(team, actor, Permission.READ, lock=True)
            repo.audit(
                "retrieval.executed",
                actor,
                team,
                details={"hits": len(hits)},
                request_id=request_id,
            )
        return hits

    async def create(
        self, team: UUID, actor: UUID, question: str, request_id: str
    ) -> Draft:
        async with self.db.transaction() as session:
            await Repository(session).require_permission(team, actor, Permission.DRAFT)
        await self.limiter.check(f"team-ai:{team}", self.settings.team_ai_limit)
        try:
            async with asyncio.timeout(self.settings.draft_timeout_seconds):
                hits = await self.retrieve(team, actor, question, Permission.DRAFT)
                if not hits:
                    validated = abstain("no_verified_evidence")
                else:
                    try:
                        result = await self.ai.draft(question, hits)
                        validated = validate_draft(result, hits)
                    except (ValueError, KeyError, TypeError, IndexError):
                        validated = abstain("invalid_provider_response")
        except (TimeoutError, httpx.HTTPError) as exc:
            raise AppError(
                503,
                "generation_unavailable",
                "Draft generation temporarily unavailable",
            ) from exc
        draft = Draft(
            team_id=team,
            created_by=actor,
            question=question,
            reply=validated.reply,
            citations=validated.citations,
            low_confidence=validated.low_confidence,
            confidence_reasons=validated.reasons,
            pipeline_version=PIPELINE_VERSION,
            generation_strategy=(
                self.settings.chat_deployment
                if self.settings.mode == "azure"
                else "local-extractive"
            ),
            status=DraftStatus.PENDING,
        )
        async with self.db.transaction() as session:
            repo = Repository(session)
            await repo.require_permission(team, actor, Permission.DRAFT, lock=True)
            session.add(draft)
            await session.flush()
            await session.refresh(draft)
            repo.audit(
                "draft.created",
                actor,
                team,
                draft.id,
                {
                    "low_confidence": draft.low_confidence,
                    "citations": len(draft.citations),
                    "pipeline": PIPELINE_VERSION,
                },
                request_id,
            )
        return draft

    async def list(
        self, team: UUID, actor: UUID, offset: int, limit: int, request_id: str
    ) -> list[Draft]:
        async with self.db.transaction() as session:
            repo = Repository(session)
            await repo.require_permission(team, actor, Permission.READ, lock=True)
            rows = await repo.drafts(team, offset, limit)
            repo.audit("draft.listed", actor, team, request_id=request_id)
            return rows

    async def get(
        self, team: UUID, actor: UUID, draft_id: UUID, request_id: str
    ) -> Draft:
        async with self.db.transaction() as session:
            repo = Repository(session)
            await repo.require_permission(team, actor, Permission.READ, lock=True)
            result = await repo.draft(team, draft_id)
            repo.audit("draft.read", actor, team, draft_id, request_id=request_id)
            return result

    async def review(
        self,
        team: UUID,
        actor: UUID,
        draft_id: UUID,
        decision: DraftStatus,
        note: str,
        acknowledge: bool,
        request_id: str,
    ) -> Draft:
        async with self.db.transaction() as session:
            repo = Repository(session)
            await repo.require_permission(team, actor, Permission.REVIEW, lock=True)
            draft = await repo.draft(team, draft_id, lock=True)
            if draft.created_by == actor:
                raise AppError(
                    403, "self_review", "Authors cannot review their own drafts"
                )
            if draft.status != DraftStatus.PENDING:
                raise AppError(
                    409, "invalid_transition", "Draft has already been reviewed"
                )
            if decision not in {DraftStatus.APPROVED, DraftStatus.REJECTED}:
                raise AppError(
                    422, "invalid_transition", "Review must approve or reject"
                )
            if decision == DraftStatus.APPROVED and (
                not draft.citations or (draft.low_confidence and not acknowledge)
            ):
                raise AppError(
                    409,
                    "evidence_required",
                    "Approval requires citations and acknowledgment of low confidence",
                )
            draft.status = decision
            draft.review_note = note
            draft.reviewed_by = actor
            draft.reviewed_at = datetime.now(UTC)
            draft.acknowledged_low_confidence = acknowledge
            repo.audit(
                f"draft.{decision}",
                actor,
                team,
                draft_id,
                {"acknowledged_low_confidence": acknowledge},
                request_id,
            )
            return draft
