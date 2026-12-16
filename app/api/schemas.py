from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints

from app.domain.enums import DocumentStatus, DraftStatus, Role

Question = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=3, max_length=4000)
]
GraphID = Annotated[
    str,
    StringConstraints(
        min_length=1, max_length=512, pattern=r"^[A-Za-z0-9!@=+~-][A-Za-z0-9_.!@=+~-]*$"
    ),
]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Output(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Login(Input):
    email: Annotated[
        str,
        StringConstraints(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+$"),
    ]
    password: Annotated[
        str, StringConstraints(strip_whitespace=False, min_length=1, max_length=128)
    ]


class Token(Output):
    access_token: str
    token_type: Literal["bearer"] = "bearer"


class TeamView(Output):
    id: UUID
    name: str
    role: Role


class MemberUpdate(Input):
    role: Role


class MemberView(Output):
    user_id: UUID
    role: Role


class DocumentView(Output):
    id: UUID
    team_id: UUID
    filename: str
    mime_type: str
    size_bytes: int
    sha256: str
    status: DocumentStatus
    attempts: int
    error_code: str | None
    created_at: datetime


class DraftRequest(Input):
    question: Question


class SearchRequest(Input):
    question: Question


class Citation(Output):
    chunk_id: UUID
    document_id: UUID
    location: str
    excerpt: str
    quote: str | None = None
    score: float | None = None


class SearchView(Citation):
    score: float


class DraftView(Output):
    id: UUID
    team_id: UUID
    created_by: UUID
    question: str
    reply: str
    citations: list[Citation]
    low_confidence: bool
    confidence_reasons: list[str]
    pipeline_version: str
    generation_strategy: str
    acknowledged_low_confidence: bool
    status: DraftStatus
    reviewed_by: UUID | None
    reviewed_at: datetime | None
    review_note: str | None
    created_at: datetime


class ReviewRequest(Input):
    decision: Literal["approved", "rejected"]
    note: Annotated[str, StringConstraints(min_length=3, max_length=2000)]
    acknowledge_low_confidence: bool = False


class DriveRequest(Input):
    drive_id: GraphID
    item_id: GraphID


class MailRequest(Input):
    user_id: UUID
    message_id: GraphID
    attachment_id: GraphID


class AuditView(Output):
    id: int
    actor_id: UUID | None
    team_id: UUID | None
    action: str
    resource_id: str | None
    details: dict[str, str | int | bool]
    request_id: str | None
    created_at: datetime
