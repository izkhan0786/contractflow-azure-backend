from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.container import Container
from app.core.errors import AppError
from app.domain.enums import Permission

bearer = HTTPBearer(auto_error=False)


def container(request: Request) -> Container:
    return request.app.state.container


Services = Annotated[Container, Depends(container)]


@dataclass(frozen=True, slots=True)
class Actor:
    id: UUID


async def authenticated(
    request: Request,
    services: Services,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Actor:
    if credentials is None:
        raise AppError(401, "unauthorized", "Bearer access token required")
    actor = Actor(await services.identity.authenticate(credentials.credentials))
    request.state.actor_id = actor.id
    await services.limiter.check(
        f"user:{actor.id}", services.settings.rate_limit_per_minute
    )
    return actor


CurrentActor = Annotated[Actor, Depends(authenticated)]


class Require:
    def __init__(self, permission: Permission) -> None:
        self.permission = permission

    async def __call__(
        self, team_id: UUID, request: Request, actor: CurrentActor, services: Services
    ) -> Actor:
        await services.teams.authorize(team_id, actor.id, self.permission)
        request.state.team_id = team_id
        return actor


CanRead = Annotated[Actor, Depends(Require(Permission.READ))]
CanUpload = Annotated[Actor, Depends(Require(Permission.UPLOAD))]
CanDraft = Annotated[Actor, Depends(Require(Permission.DRAFT))]
CanReview = Annotated[Actor, Depends(Require(Permission.REVIEW))]
CanManage = Annotated[Actor, Depends(Require(Permission.MEMBERS))]
CanAudit = Annotated[Actor, Depends(Require(Permission.AUDIT))]
