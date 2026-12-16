from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, File, Query, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import text

from app.api.dependencies import (
    CanAudit,
    CanDraft,
    CanManage,
    CanRead,
    CanReview,
    CanUpload,
    CurrentActor,
    Services,
)
from app.api.schemas import (
    AuditView,
    DocumentView,
    DraftRequest,
    DraftView,
    DriveRequest,
    Login,
    MailRequest,
    MemberUpdate,
    MemberView,
    ReviewRequest,
    SearchRequest,
    SearchView,
    TeamView,
    Token,
)
from app.domain.enums import DraftStatus

router = APIRouter()
teams = APIRouter(prefix="/teams/{team_id}")
Offset = Annotated[int, Query(ge=0, le=100_000)]
Limit = Annotated[int, Query(ge=1, le=100)]


@router.get("/health/live", tags=["health"])
async def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready", tags=["health"])
async def ready(services: Services) -> dict[str, str]:
    async with services.db.transaction() as session:
        await session.execute(text("SELECT 1 FROM teams LIMIT 1"))
    return {"status": "ok"}


@router.post("/auth/token", response_model=Token, tags=["authentication"])
async def login(payload: Login, request: Request, services: Services) -> Token:
    ip = request.client.host if request.client else "unknown"
    actor_id, token = await services.identity.login(
        payload.email, payload.password, ip, request.state.request_id
    )
    request.state.actor_id = actor_id
    return Token(access_token=token)


@router.get("/teams", response_model=list[TeamView], tags=["teams"])
async def list_teams(
    actor: CurrentActor, services: Services, request: Request
) -> list[TeamView]:
    rows = await services.teams.list_teams(actor.id, request.state.request_id)
    return [TeamView(id=t.id, name=t.name, role=role) for t, role in rows]


@teams.get("/members", response_model=list[MemberView], tags=["teams"])
async def members(
    team_id: UUID,
    actor: CanManage,
    services: Services,
    request: Request,
    offset: Offset = 0,
    limit: Limit = 50,
) -> list[MemberView]:
    rows = await services.teams.members(
        team_id, actor.id, offset, limit, request.state.request_id
    )
    return [MemberView.model_validate(row) for row in rows]


@teams.put("/members/{user_id}", response_model=MemberView, tags=["teams"])
async def update_member(
    team_id: UUID,
    user_id: UUID,
    payload: MemberUpdate,
    actor: CanManage,
    services: Services,
    request: Request,
) -> MemberView:
    member = await services.teams.update(
        team_id, actor.id, user_id, payload.role, request.state.request_id
    )
    return MemberView.model_validate(member)


@teams.delete("/members/{user_id}", status_code=204, tags=["teams"])
async def delete_member(
    team_id: UUID, user_id: UUID, actor: CanManage, services: Services, request: Request
) -> Response:
    await services.teams.remove(team_id, actor.id, user_id, request.state.request_id)
    return Response(status_code=204)


@teams.post(
    "/documents", response_model=DocumentView, status_code=202, tags=["documents"]
)
async def upload(
    team_id: UUID,
    actor: CanUpload,
    services: Services,
    request: Request,
    file: Annotated[UploadFile, File()],
) -> DocumentView:
    try:
        data = await file.read(services.settings.max_upload_bytes + 1)
        doc = await services.documents.upload(
            team_id, actor.id, file.filename or "", data, request.state.request_id
        )
        return DocumentView.model_validate(doc)
    finally:
        await file.close()


@teams.get("/documents", response_model=list[DocumentView], tags=["documents"])
async def documents(
    team_id: UUID,
    actor: CanRead,
    services: Services,
    request: Request,
    offset: Offset = 0,
    limit: Limit = 50,
) -> list[DocumentView]:
    rows = await services.documents.list(
        team_id, actor.id, offset, limit, request.state.request_id
    )
    return [DocumentView.model_validate(row) for row in rows]


@teams.get("/documents/{document_id}", response_model=DocumentView, tags=["documents"])
async def document(
    team_id: UUID,
    document_id: UUID,
    actor: CanRead,
    services: Services,
    request: Request,
) -> DocumentView:
    value = await services.documents.get(
        team_id, actor.id, document_id, request.state.request_id
    )
    return DocumentView.model_validate(value)


@teams.get("/documents/{document_id}/download", tags=["documents"])
async def download(
    team_id: UUID,
    document_id: UUID,
    actor: CanRead,
    services: Services,
    request: Request,
) -> Response:
    filename, data = await services.documents.download(
        team_id, actor.id, document_id, request.state.request_id
    )
    return Response(
        data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"
        },
    )


@teams.post(
    "/documents/{document_id}/retry",
    response_model=DocumentView,
    status_code=202,
    tags=["documents"],
)
async def retry_document(
    team_id: UUID,
    document_id: UUID,
    actor: CanUpload,
    services: Services,
    request: Request,
) -> DocumentView:
    value = await services.documents.retry(
        team_id, actor.id, document_id, request.state.request_id
    )
    return DocumentView.model_validate(value)


@teams.post(
    "/graph/sharepoint", response_model=DocumentView, status_code=202, tags=["graph"]
)
async def sharepoint(
    team_id: UUID,
    payload: DriveRequest,
    actor: CanManage,
    services: Services,
    request: Request,
) -> DocumentView:
    value = await services.documents.sharepoint(
        team_id, actor.id, payload.drive_id, payload.item_id, request.state.request_id
    )
    return DocumentView.model_validate(value)


@teams.post(
    "/graph/outlook", response_model=DocumentView, status_code=202, tags=["graph"]
)
async def outlook(
    team_id: UUID,
    payload: MailRequest,
    actor: CanManage,
    services: Services,
    request: Request,
) -> DocumentView:
    value = await services.documents.outlook(
        team_id,
        actor.id,
        payload.user_id,
        payload.message_id,
        payload.attachment_id,
        request.state.request_id,
    )
    return DocumentView.model_validate(value)


@teams.post("/search", response_model=list[SearchView], tags=["retrieval"])
async def search(
    team_id: UUID,
    payload: SearchRequest,
    actor: CanRead,
    services: Services,
    request: Request,
) -> list[SearchView]:
    hits = await services.drafts.search_documents(
        team_id, actor.id, payload.question, request.state.request_id
    )
    return [
        SearchView(
            chunk_id=hit.passage.id,
            document_id=hit.passage.document_id,
            location=hit.passage.location,
            excerpt=hit.passage.text,
            score=hit.score,
        )
        for hit in hits
    ]


@teams.post("/drafts", response_model=DraftView, status_code=201, tags=["drafts"])
async def create_draft(
    team_id: UUID,
    payload: DraftRequest,
    actor: CanDraft,
    services: Services,
    request: Request,
) -> DraftView:
    value = await services.drafts.create(
        team_id, actor.id, payload.question, request.state.request_id
    )
    return DraftView.model_validate(value)


@teams.get("/drafts", response_model=list[DraftView], tags=["drafts"])
async def drafts(
    team_id: UUID,
    actor: CanRead,
    services: Services,
    request: Request,
    offset: Offset = 0,
    limit: Limit = 50,
) -> list[DraftView]:
    rows = await services.drafts.list(
        team_id, actor.id, offset, limit, request.state.request_id
    )
    return [DraftView.model_validate(row) for row in rows]


@teams.get("/drafts/{draft_id}", response_model=DraftView, tags=["drafts"])
async def draft(
    team_id: UUID, draft_id: UUID, actor: CanRead, services: Services, request: Request
) -> DraftView:
    value = await services.drafts.get(
        team_id, actor.id, draft_id, request.state.request_id
    )
    return DraftView.model_validate(value)


@teams.post("/drafts/{draft_id}/review", response_model=DraftView, tags=["drafts"])
async def review(
    team_id: UUID,
    draft_id: UUID,
    payload: ReviewRequest,
    actor: CanReview,
    services: Services,
    request: Request,
) -> DraftView:
    value = await services.drafts.review(
        team_id,
        actor.id,
        draft_id,
        DraftStatus(payload.decision),
        payload.note,
        payload.acknowledge_low_confidence,
        request.state.request_id,
    )
    return DraftView.model_validate(value)


@teams.get("/audit", response_model=list[AuditView], tags=["audit"])
async def audit(
    team_id: UUID,
    actor: CanAudit,
    services: Services,
    request: Request,
    offset: Offset = 0,
    limit: Limit = 50,
) -> list[AuditView]:
    rows = await services.teams.audit_events(
        team_id, actor.id, offset, limit, request.state.request_id
    )
    return [AuditView.model_validate(row) for row in rows]


router.include_router(teams)
