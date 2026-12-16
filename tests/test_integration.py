import asyncio
import io
import os
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pymupdf
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text
from sqlalchemy.exc import DBAPIError

from app.core.config import get_settings
from app.core.container import Container
from app.core.security import hash_password
from app.domain.enums import Role
from app.domain.models import AuditEvent, Membership, Team, User
from app.domain.types import Passage, SearchHit
from app.main import create_app

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"),
    reason="PostgreSQL integration database required",
)


@pytest.fixture
async def runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> AsyncIterator[tuple[AsyncClient, Container, UUID, UUID, UUID, UUID]]:
    monkeypatch.setenv("MODE", "local")
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.setenv("JWT_SECRET", "test-only-012345678901234567890123456789")
    monkeypatch.setenv("STORAGE_PATH", str(tmp_path))
    monkeypatch.setenv("WORKER_ENABLED", "false")
    get_settings.cache_clear()
    app = create_app()
    async with app.router.lifespan_context(app):
        services: Container = app.state.container
        team = uuid4()
        other = uuid4()
        author = uuid4()
        reviewer = uuid4()
        async with services.db.transaction() as session:
            session.add_all([Team(id=team, name="Alpha"), Team(id=other, name="Beta")])
            session.add_all(
                [
                    User(
                        id=author,
                        subject=str(author),
                        email=f"{author}@test.example",
                        password_hash=await hash_password("test-only-123456789"),
                    ),
                    User(
                        id=reviewer,
                        subject=str(reviewer),
                        email=f"{reviewer}@test.example",
                    ),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    Membership(team_id=team, user_id=author, role=Role.ADMIN),
                    Membership(team_id=team, user_id=reviewer, role=Role.REVIEWER),
                    Membership(team_id=other, user_id=reviewer, role=Role.ADMIN),
                ]
            )
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client, services, team, other, author, reviewer
    get_settings.cache_clear()


def pdf() -> bytes:
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((50, 75), "The project payment deadline is July 1.")
        return document.tobytes()


async def test_end_to_end(
    runtime: tuple[AsyncClient, Container, UUID, UUID, UUID, UUID],
) -> None:
    client, services, team, other, author, reviewer = runtime
    login = await client.post(
        "/auth/token",
        json={"email": f"{author}@test.example", "password": "test-only-123456789"},
    )
    assert login.status_code == 200, login.text
    a = {"Authorization": f"Bearer {login.json()['access_token']}"}
    rtoken = services.auth.local_token(str(reviewer))
    r = {"Authorization": f"Bearer {rtoken}"}
    prefix = f"/teams/{team}"
    missing = await client.get(prefix + "/documents")
    assert missing.status_code == 401
    uploaded = await client.post(
        prefix + "/documents",
        headers=a,
        files={"file": ("letter.pdf", io.BytesIO(pdf()), "application/pdf")},
    )
    assert uploaded.status_code == 202, uploaded.text
    doc_id = uploaded.json()["id"]
    source = await client.get(f"{prefix}/documents/{doc_id}/download", headers=a)
    assert source.status_code == 200
    duplicate = await client.post(
        prefix + "/documents",
        headers=a,
        files={"file": ("duplicate.pdf", source.content, "application/pdf")},
    )
    assert duplicate.status_code == 409, duplicate.text
    assert await services.ingestion.process_next()
    response = await client.get(f"{prefix}/documents/{doc_id}", headers=a)
    assert response.json()["status"] == "ready", response.text
    assert response.headers["x-content-type-options"] == "nosniff"
    assert (
        await client.get(f"/teams/{other}/documents/{doc_id}", headers=a)
    ).status_code == 403
    assert (
        await client.get(f"/teams/{other}/documents/{doc_id}", headers=r)
    ).status_code == 404
    assert (
        await client.post(
            prefix + "/documents",
            headers=r,
            files={"file": ("blocked.pdf", pdf(), "application/pdf")},
        )
    ).status_code == 403
    search = await client.post(
        prefix + "/search", headers=a, json={"question": "payment deadline"}
    )
    assert search.status_code == 200 and search.json()[0]["document_id"] == doc_id
    foreign = await client.post(
        f"/teams/{other}/search", headers=r, json={"question": "payment deadline"}
    )
    assert foreign.status_code == 200 and foreign.json() == []
    draft = await client.post(
        prefix + "/drafts",
        headers=a,
        json={"question": "What is the payment deadline?"},
    )
    assert draft.status_code == 201, draft.text
    assert draft.json()["citations"], draft.text
    assert draft.json()["low_confidence"]
    url = f"{prefix}/drafts/{draft.json()['id']}/review"
    decision = {
        "decision": "approved",
        "note": "Reviewed the original letter.",
        "acknowledge_low_confidence": True,
    }
    assert (await client.post(url, headers=a, json=decision)).status_code == 403
    assert (
        await client.post(
            url, headers=r, json={**decision, "acknowledge_low_confidence": False}
        )
    ).status_code == 409
    decisions = await asyncio.gather(
        client.post(url, headers=r, json=decision),
        client.post(url, headers=r, json=decision),
    )
    assert sorted(response.status_code for response in decisions) == [200, 409]
    approved = next(response for response in decisions if response.status_code == 200)
    assert approved.json()["status"] == "approved"
    assert approved.json()["acknowledged_low_confidence"]
    with pytest.raises(DBAPIError):
        async with services.db.transaction() as session:
            await session.execute(
                text("UPDATE drafts SET reply='changed' WHERE id=:id"),
                {"id": UUID(draft.json()["id"])},
            )

    assert (await client.post(url, headers=r, json=decision)).status_code == 409
    audit = await client.get(prefix + "/audit", headers=a)
    assert audit.status_code == 200
    assert {
        "document.queued",
        "ingestion.completed",
        "draft.created",
        "draft.approved",
    } <= {event["action"] for event in audit.json()}
    async with services.db.transaction() as session:
        event_id = await session.scalar(
            select(AuditEvent.id).where(AuditEvent.team_id == team).limit(1)
        )
    with pytest.raises(DBAPIError):
        async with services.db.transaction() as session:
            await session.execute(
                text("DELETE FROM audit_events WHERE id=:id"), {"id": event_id}
            )


async def test_worker_lease_recovery(
    runtime: tuple[AsyncClient, Container, UUID, UUID, UUID, UUID],
) -> None:
    client, services, team, _, author, _ = runtime
    headers = {"Authorization": f"Bearer {services.auth.local_token(str(author))}"}
    uploaded = await client.post(
        f"/teams/{team}/documents",
        headers=headers,
        files={"file": ("lease.pdf", pdf(), "application/pdf")},
    )
    assert uploaded.status_code == 202
    claim = await services.ingestion.claim()
    assert claim is not None
    assert claim.id == UUID(uploaded.json()["id"])
    assert claim.status == "processing"
    assert await services.ingestion.claim() is None
    async with services.db.transaction() as session:
        await session.execute(
            text(
                "UPDATE documents SET lease_expires_at=now()-interval '1 second' "
                "WHERE id=:id"
            ),
            {"id": claim.id},
        )
    recovered = await services.ingestion.claim()
    assert recovered is not None
    assert recovered.id == claim.id
    assert recovered.lease_token != claim.lease_token
    assert not await services.ingestion.finish(claim, [], "StaleLease")
    assert await services.ingestion.claim() is None
    stale_passages = await services.ingestion.extract_passages(claim)
    passages = await services.ingestion.extract_passages(recovered)
    assert {p.id for p in stale_passages}.isdisjoint({p.id for p in passages})
    assert await services.ingestion.finish(recovered, passages, None)
    status = await client.get(f"/teams/{team}/documents/{claim.id}", headers=headers)
    assert status.json()["status"] == "ready"
    assert status.json()["attempts"] == 2


async def test_revocation_during_blob_read(
    runtime: tuple[AsyncClient, Container, UUID, UUID, UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, services, team, _, author, reviewer = runtime
    a = {"Authorization": f"Bearer {services.auth.local_token(str(author))}"}
    r = {"Authorization": f"Bearer {services.auth.local_token(str(reviewer))}"}
    uploaded = await client.post(
        f"/teams/{team}/documents",
        headers=a,
        files={"file": ("revocation.pdf", pdf(), "application/pdf")},
    )
    assert uploaded.status_code == 202
    assert await services.ingestion.process_next()
    original = services.blob.get

    async def revoke_on_read(key: str) -> bytes:
        data = await original(key)
        async with services.db.transaction() as session:
            await session.execute(
                delete(Membership).where(
                    Membership.team_id == team, Membership.user_id == reviewer
                )
            )
        return data

    monkeypatch.setattr(services.blob, "get", revoke_on_read)
    response = await client.get(
        f"/teams/{team}/documents/{uploaded.json()['id']}/download", headers=r
    )
    assert response.status_code == 403
    async with services.db.transaction() as session:
        event = await session.scalar(
            select(AuditEvent).where(
                AuditEvent.actor_id == reviewer,
                AuditEvent.action == "document.downloaded",
            )
        )
        assert event is None


async def test_search_index_is_not_an_authorization_boundary(
    runtime: tuple[AsyncClient, Container, UUID, UUID, UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, services, team, other, author, reviewer = runtime
    a = {"Authorization": f"Bearer {services.auth.local_token(str(author))}"}
    r = {"Authorization": f"Bearer {services.auth.local_token(str(reviewer))}"}
    uploaded = await client.post(
        f"/teams/{team}/documents",
        headers=a,
        files={"file": ("search.pdf", pdf(), "application/pdf")},
    )
    assert uploaded.status_code == 202
    assert await services.ingestion.process_next()
    original = await services.search.query(
        team, "payment", await services.drafts.ai.embed("payment"), 6
    )
    passage = original[0].passage

    async def corrupt_index(
        team_id: UUID, question: str, vector: list[float], limit: int
    ) -> list[SearchHit]:
        return [SearchHit(Passage(passage.id, uuid4(), "fake", "Forged text", []), 0.9)]

    monkeypatch.setattr(services.search, "query", corrupt_index)
    response = await client.post(
        f"/teams/{team}/search", headers=a, json={"question": "payment"}
    )
    assert response.status_code == 200
    assert response.json()[0]["excerpt"] == passage.text
    forbidden = await client.post(
        f"/teams/{other}/search", headers=r, json={"question": "payment"}
    )
    assert forbidden.status_code == 200 and forbidden.json() == []


async def test_conflicting_admin_revocations(
    runtime: tuple[AsyncClient, Container, UUID, UUID, UUID, UUID],
) -> None:
    client, services, team, _, author, reviewer = runtime
    a = {"Authorization": f"Bearer {services.auth.local_token(str(author))}"}
    r = {"Authorization": f"Bearer {services.auth.local_token(str(reviewer))}"}
    prefix = f"/teams/{team}/members"
    promotion = await client.put(
        f"{prefix}/{reviewer}", headers=a, json={"role": "admin"}
    )
    assert promotion.status_code == 200
    responses = await asyncio.gather(
        client.delete(f"{prefix}/{reviewer}", headers=a),
        client.delete(f"{prefix}/{author}", headers=r),
    )
    assert sorted(response.status_code for response in responses) == [204, 403]
    async with services.db.transaction() as session:
        members = list(
            await session.scalars(select(Membership).where(Membership.team_id == team))
        )
        assert len(members) == 1 and members[0].role == Role.ADMIN


async def test_abstention_cannot_be_approved(
    runtime: tuple[AsyncClient, Container, UUID, UUID, UUID, UUID],
) -> None:
    client, services, team, _, author, reviewer = runtime
    a = {"Authorization": f"Bearer {services.auth.local_token(str(author))}"}
    r = {"Authorization": f"Bearer {services.auth.local_token(str(reviewer))}"}
    prefix = f"/teams/{team}/drafts"
    draft = await client.post(prefix, headers=a, json={"question": "What is the SLA?"})
    assert draft.status_code == 201
    assert draft.json()["citations"] == []
    assert draft.json()["confidence_reasons"] == ["no_verified_evidence"]
    response = await client.post(
        f"{prefix}/{draft.json()['id']}/review",
        headers=r,
        json={
            "decision": "approved",
            "note": "Acknowledged",
            "acknowledge_low_confidence": True,
        },
    )
    assert response.status_code == 409
    with pytest.raises(DBAPIError):
        async with services.db.transaction() as session:
            await session.execute(
                text(
                    "UPDATE drafts SET status='approved', reviewed_by=:reviewer, "
                    "review_note='acknowledged', reviewed_at=now(), "
                    "acknowledged_low_confidence=true WHERE id=:id"
                ),
                {"reviewer": reviewer, "id": UUID(draft.json()["id"])},
            )
