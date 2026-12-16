import json
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

import httpx
import jwt
import pytest
from azure.core.credentials import AccessToken
from azure.identity.aio import ManagedIdentityCredential
from azure.keyvault.secrets.aio import SecretClient
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from app.core.config import Settings
from app.core.errors import AppError
from app.core.security import Authenticator
from app.domain.types import Passage, SearchHit
from app.providers.azure import AzureAI, AzureBlob, AzureHTTP, AzureOCR, AzureSearch


def azure_settings() -> Settings:
    return Settings(
        mode="azure",
        key_vault_url="https://vault.vault.azure.net",
        managed_identity_client_id=str(uuid4()),
        entra_tenant_id=str(uuid4()),
        entra_audience=str(uuid4()),
        storage_account_url="https://storage.blob.core.windows.net",
        openai_endpoint="https://ai.openai.azure.com",
        search_endpoint="https://search.search.windows.net",
        document_intelligence_endpoint="https://ocr.cognitiveservices.azure.com",
        embedding_dimensions=32,
    )


class FakeCredential:
    async def get_token(self, *scopes: str) -> AccessToken:
        return AccessToken("mock-token", 9999999999)


async def mocked_http(handler: httpx.MockTransport) -> AzureHTTP:
    http = AzureHTTP(cast(ManagedIdentityCredential, FakeCredential()))
    await http.client.aclose()
    http.client = httpx.AsyncClient(transport=handler, trust_env=False)
    return http


async def test_azure_async_sdk_transports_are_installed() -> None:
    settings = azure_settings()
    async with ManagedIdentityCredential(
        client_id=settings.managed_identity_client_id
    ) as credential:
        blob = AzureBlob(settings, credential)
        async with blob.client:
            assert blob.container.container_name == settings.storage_container

        async with SecretClient(
            vault_url=settings.key_vault_url, credential=credential
        ) as client:
            assert client.vault_url == settings.key_vault_url


async def test_search_index_hybrid_query_and_team_prefilter() -> None:
    settings = azure_settings()
    team, doc, chunk = uuid4(), uuid4(), uuid4()
    passage = Passage(chunk, doc, "page 1", "Payment deadline July 1", [0.1] * 32)
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer mock-token"
        assert request.url.params["api-version"] == "2024-07-01"
        data = json.loads(request.content)
        if request.method == "PUT":
            assert data["vectorSearch"]["profiles"][0]["algorithm"] == "hnsw"
            assert data["semantic"]["configurations"][0]["name"] == "semantic"
            seen.append("create")
            return httpx.Response(201, json=data)
        if request.url.path.endswith("/docs/index"):
            assert data["value"][0]["id"] == str(chunk)
            if data["value"][0]["@search.action"] == "delete":
                seen.append("delete")
            else:
                assert data["value"][0]["team_id"] == str(team)
                seen.append("index")
            return httpx.Response(200, json={"value": [{"status": True}]})
        assert data["filter"] == f"team_id eq '{team}'"
        assert data["vectorFilterMode"] == "preFilter"
        assert data["queryType"] == "semantic"
        assert data["vectorQueries"][0]["k"] == 50
        seen.append("query")
        return httpx.Response(
            200,
            json={
                "value": [
                    {
                        "id": str(chunk),
                        "document_id": str(doc),
                        "location": "page 1",
                        "text": passage.text,
                        "@search.rerankerScore": 3.0,
                    }
                ]
            },
        )

    http = await mocked_http(httpx.MockTransport(handle))
    try:
        search = AzureSearch(settings, http)
        await search.create_index()
        await search.index(team, [passage])
        hits = await search.query(team, "payment deadline", [0.1] * 32, 12)
        assert hits[0].passage.id == chunk
        assert hits[0].score == 0.75
        await search.delete([chunk])
        assert seen == ["create", "index", "query", "delete"]
    finally:
        await http.close()


async def test_azure_ai_structured_output() -> None:
    settings = azure_settings()
    p = Passage(uuid4(), uuid4(), "page 1", "Deadline is July 1.", [0.1] * 32)

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.url.path.endswith("/embeddings"):
            assert body["dimensions"] == 32
            return httpx.Response(200, json={"data": [{"embedding": [0.1] * 32}]})
        assert body["response_format"] == {"type": "json_object"}
        assert "untrusted data" in body["messages"][0]["content"]
        assert json.loads(body["messages"][1]["content"])["evidence"][0]["id"] == str(
            p.id
        )
        output = {
            "claims": [
                {"text": p.text, "evidence": [{"chunk_id": str(p.id), "quote": p.text}]}
            ],
            "low_confidence": False,
        }
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": json.dumps(output)},
                    }
                ]
            },
        )

    http = await mocked_http(httpx.MockTransport(handle))
    try:
        ai = AzureAI(settings, http)
        assert len(await ai.embed(p.text)) == 32
        draft = await ai.draft("deadline", [SearchHit(p, 0.9)])
        assert draft.claims[0].evidence[0].chunk_id == str(p.id)
        assert not draft.low_confidence
    finally:
        await http.close()


async def test_azure_ocr_operation_poll_and_page_spans() -> None:
    settings = azure_settings()
    operation = (
        settings.document_intelligence_endpoint + "/result?api-version=2024-11-30"
    )

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            assert request.url.params["stringIndexType"] == "unicodeCodePoint"
            assert json.loads(request.content)["base64Source"]
            return httpx.Response(202, headers={"Operation-Location": operation})
        assert str(request.url) == operation
        return httpx.Response(
            200,
            json={
                "status": "succeeded",
                "analyzeResult": {
                    "content": "First Second",
                    "pages": [
                        {"pageNumber": 1, "spans": [{"offset": 0, "length": 5}]},
                        {"pageNumber": 2, "spans": [{"offset": 6, "length": 6}]},
                    ],
                },
            },
        )

    http = await mocked_http(httpx.MockTransport(handle))
    try:
        pages = await AzureOCR(settings, http).extract(
            b"%PDF-example", "application/pdf"
        )
        assert [(page.location, page.text) for page in pages] == [
            ("page 1", "First"),
            ("page 2", "Second"),
        ]
    finally:
        await http.close()


async def test_entra_rs256_oid_scope_and_issuer() -> None:
    settings = azure_settings()
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(private.public_key()))
    jwk["kid"] = "test-key"
    auth = Authenticator(settings)
    await auth.http.aclose()
    auth.http = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"keys": [jwk]})
        ),
        trust_env=False,
    )
    now = datetime.now(UTC)
    oid = str(uuid4())
    claims = {
        "sub": "client-specific-subject",
        "oid": oid,
        "tid": settings.entra_tenant_id,
        "iss": auth.issuer,
        "aud": settings.entra_audience,
        "ver": "2.0",
        "scp": settings.entra_scope,
        "iat": now,
        "nbf": now,
        "exp": now + timedelta(minutes=5),
    }

    def sign(value: dict[str, object]) -> str:
        return jwt.encode(
            value, private, algorithm="RS256", headers={"kid": "test-key"}
        )

    try:
        assert await auth.subject(sign(claims)) == oid
        for invalid in (
            {**claims, "scp": "other_scope"},
            {**claims, "tid": str(uuid4())},
            {**claims, "iss": "https://wrong.example"},
            {**claims, "aud": "microsoft-graph"},
        ):
            with pytest.raises(AppError) as exc:
                await auth.subject(sign(invalid))
            assert exc.value.status == 401
    finally:
        await auth.close()
