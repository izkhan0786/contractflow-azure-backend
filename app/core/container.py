from dataclasses import dataclass

from azure.identity.aio import ManagedIdentityCredential

from app.core.config import Settings
from app.core.database import Database, database_url
from app.core.rate_limit import RateLimiter
from app.core.security import Authenticator
from app.providers.azure import (
    AzureAI,
    AzureBlob,
    AzureHTTP,
    AzureOCR,
    AzureSearch,
    MicrosoftGraph,
)
from app.providers.interfaces import AI, OCR, BlobStore, GraphSource, Search
from app.providers.local import DisabledGraph, LocalAI, LocalBlob, LocalOCR, LocalSearch
from app.services.access import IdentityService, TeamService
from app.services.documents import DocumentService
from app.services.drafting import DraftService
from app.services.ingestion import IngestionService


@dataclass(slots=True)
class Container:
    settings: Settings
    db: Database
    auth: Authenticator
    limiter: RateLimiter
    blob: BlobStore
    graph: GraphSource
    ingestion: IngestionService
    drafts: DraftService
    search: Search
    identity: IdentityService
    teams: TeamService
    documents: DocumentService
    credential: ManagedIdentityCredential | None = None
    http: AzureHTTP | None = None

    async def close(self) -> None:
        await self.auth.close()
        if isinstance(self.blob, AzureBlob):
            await self.blob.close()
        if self.http:
            await self.http.close()
        if self.credential:
            await self.credential.close()
        await self.db.close()


async def build_container(settings: Settings) -> Container:
    db = Database(
        await database_url(settings),
        tls=settings.mode == "azure",
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
    )
    credential = None
    http = None
    blob: BlobStore
    ocr: OCR
    ai: AI
    search: Search
    graph: GraphSource = DisabledGraph()
    if settings.mode == "azure":
        credential = ManagedIdentityCredential(
            client_id=settings.managed_identity_client_id
        )
        http = AzureHTTP(credential)
        blob = AzureBlob(settings, credential)
        ocr = AzureOCR(settings, http)
        ai = AzureAI(settings, http)
        search = AzureSearch(settings, http)
        if settings.graph_enabled:
            graph = MicrosoftGraph(http, settings.max_upload_bytes)
    else:
        blob = LocalBlob(settings.storage_path)
        ocr = LocalOCR(settings.max_pages)
        ai = LocalAI(settings.embedding_dimensions)
        search = LocalSearch(db)
    auth = Authenticator(settings)
    limiter = RateLimiter(db)
    ingestion = IngestionService(db, blob, ocr, ai, search, settings)
    return Container(
        settings=settings,
        db=db,
        auth=auth,
        limiter=limiter,
        blob=blob,
        graph=graph,
        ingestion=ingestion,
        drafts=DraftService(db, ai, search, limiter, settings),
        search=search,
        identity=IdentityService(db, auth, limiter, settings),
        teams=TeamService(db),
        documents=DocumentService(db, blob, graph, ingestion, limiter, settings),
        credential=credential,
        http=http,
    )
