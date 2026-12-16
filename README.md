# ContractFlow — enterprise document review platform

A backend portfolio project for a Senior Backend Developer (Azure). ContractFlow ingests contract and project correspondence, extracts text and OCRs scans, retrieves team-scoped evidence through hybrid search, generates citation-bearing reply drafts, and requires independent human review before approval. It never sends a reply automatically.

**Python 3.12 · FastAPI · SQLAlchemy 2.0 async · PostgreSQL · Pydantic v2 · Alembic · Azure Container Apps**

## Enterprise client requirement and scope

ContractFlow is a senior backend reference implementation for an enterprise client of an IT systems delivery company. The business problem is managing contract and project correspondence across teams: ingest documents from manual upload, SharePoint or Outlook; extract and index their contents; retrieve supporting evidence; draft a response with traceable citations; and obtain an independent review decision before the response is approved.

The backend deliberately supports one enterprise Entra tenant with multiple project teams. Authentication, team-scoped authorization, document lifecycle, evidence integrity, approval and audit are the core responsibilities. The deliverable is a backend API and its deployable Azure infrastructure; it is not a client-facing frontend, an autonomous agent or an outbound communications system. An approved draft is a recorded human decision on the exact evidence-backed reply, not an automatic send.

### Job requirements mapped to the implementation

| Role requirement | Delivered implementation | Where to inspect |
| --- | --- | --- |
| Senior Python backend on Azure | Async FastAPI, SQLAlchemy 2.0, PostgreSQL, Pydantic v2, DI, layered services/repositories and explicit transactions | `app/api/`, `app/core/`, `app/services/`, `app/repositories/`, `app/domain/` |
| Enterprise document ingestion | Validated PDF/DOCX upload, original blob, SHA-256 integrity, deduplication, OCR, asynchronous leased worker and retry | `app/services/ingestion.py`, `app/services/documents.py`, `app/worker.py` |
| RAG and cited AI drafting | Azure OpenAI embeddings/chat, Azure AI Search lexical+vector hybrid retrieval with semantic reranking, canonical evidence verification, confidence and abstention | `app/providers/azure.py`, `app/services/drafting.py`, `app/repositories/repository.py` |
| Human review and approvals | Pending/approved/rejected state machine, independent reviewer, evidence snapshots, transactional concurrency and database invariants | `app/services/drafting.py`, `app/domain/models.py`, `migrations/versions/` |
| Enterprise SSO, RBAC, audit | Entra access token validation, database-managed team roles, least-privilege runtime identity, transactional audit and correlated HTTP outcomes | `app/core/security.py`, `app/services/access.py`, `app/core/middleware.py`, `app/repositories/repository.py` |
| Microsoft Graph | SharePoint drive item and Outlook attachment import using managed identity, approved source allowlist and common ingestion flow | `app/providers/azure.py`, `app/providers/interfaces.py`, `app/services/documents.py` |
| Azure infrastructure as code | Container Apps API/worker, migration job, PostgreSQL, Blob, Search, OpenAI, Document Intelligence, Key Vault, managed identities and logging | `infra/main.bicep`, `infra/application.bicep` |
| CI/CD and reproducibility | GitHub Actions OIDC deployment, test/build gates, Alembic, Docker, isolated Python 3.12 venv and pinned dependency lock | `.github/workflows/ci-cd.yml`, `infra/deploy.sh`, `Dockerfile`, `docker-compose.yml`, `requirements.txt` |
| Production support | Health/readiness, request correlation and audit, queue diagnostics, retry and recovery paths, separate API/worker scaling, incident and release runbook | `app/api/routers.py`, `app/core/middleware.py`, `app/services/ingestion.py`, [Production support runbook](#production-support-runbook) |

**Engineering priorities:** confidentiality before retrieval recall; source integrity before AI fluency; durable queue/review state before throughput; recoverable partial failures before distributed complexity; explicit local/cloud provider differences.

## Architecture

```mermaid
flowchart TD
    U[Author / reviewer / administrator] -->|Bearer access token| API[FastAPI API]
    E[Microsoft Entra ID] -.->|JWT signing keys| API
    API --> RBAC[Team RBAC + request rate limits]
    RBAC --> S[Application services]
    S --> PG[(PostgreSQL)]
    S --> B[Blob provider]
    S --> G[Microsoft Graph adapter]
    PG -->|Leased PostgreSQL jobs| W[Ingestion worker]
    W --> B
    W --> O[OCR provider]
    W --> A[Embedding provider]
    W --> I[Hybrid search provider]
    W --> PG
    S --> I
    I -->|Candidate chunk IDs| S
    S -->|Verified evidence| C[Chat provider]
    C -->|Structured draft| S
    S -->|Validated citations + draft| PG
    PG --> R[Independent review + append-only audit]
    KV[Azure Key Vault] --> API
    KV --> M[Migration job]
```

### Provider selection

| Capability | Local | Azure |
| --- | --- | --- |
| Identity | Argon2id credentials, signed HS256 access tokens | Microsoft Entra delegated v2 RS256 access tokens |
| Database secrets | Environment | Key Vault with user-assigned managed identity |
| Binary storage | Persistent filesystem volume | Private Azure Blob container |
| PDF extraction / OCR | PyMuPDF + Tesseract English OCR in subprocess | Document Intelligence prebuilt-layout, API 2024-11-30 |
| Word | DOCX paragraphs and tables; section locators | Document Intelligence layout |
| Embeddings | Deterministic normalized hashed lexical vectors | Azure OpenAI text-embedding-3-small |
| Retrieval | Lexical score, vector cosine similarity, reciprocal rank fusion, coverage reranking | Azure AI Search BM25 + HNSW + semantic reranker |
| Draft | Extractive deterministic reply, low confidence by design | Azure OpenAI chat completion, JSON response |
| Imports | Graph adapter disabled | Microsoft Graph drive items and Outlook file attachments |

The local mode does not require any paid APIs. Local hashed vectors are not equivalent to semantic neural embeddings, and the local draft is deliberately extractive rather than an LLM simulation. Legacy binary DOC, macro-enabled Word formats and arbitrary URL ingestion are not accepted.

### Data model

```mermaid
erDiagram
    USER ||--o{ MEMBERSHIP : joins
    TEAM ||--o{ MEMBERSHIP : contains
    TEAM ||--o{ DOCUMENT : owns
    USER ||--o{ DOCUMENT : uploads
    DOCUMENT ||--o{ CHUNK : contains
    TEAM ||--o{ DRAFT : owns
    USER ||--o{ DRAFT : authors
    USER ||--o{ DRAFT : reviews
    TEAM ||--o{ AUDIT_EVENT : scope
```

- **Documents**: UUID, team, source filename, content digest, blob locator, lifecycle state and retry lease.
- **Chunks**: UUIDv5 of document ID, lease token and ordinal, section/page, extracted text and embedding. IDs are deterministic within an attempt but disjoint across attempts. PostgreSQL holds the canonical evidence.
- **Drafts**: immutable generated reply, original question, citation snapshots with exact quote and retrieval score, confidence reasons, pipeline/deployment identifiers, review decision, reviewer, timestamp, note and low-confidence acknowledgment.
- **Audit events**: actor, team, operation, resource ID, request correlation ID, outcome and time. No JWTs, passwords, original file contents or question text in audit metadata.
- **Rate buckets**: atomic PostgreSQL upsert per user/IP/account/team per minute, shared across replicas.

### Ingestion and retrieval

1. Validate filename, size, PDF signature or DOCX package structure; reject duplicates within a team by SHA-256.
2. Authorize before external I/O; write source bytes to an opaque, team-prefixed blob key. Recheck permission under a lock and commit document metadata and audit atomically. Compensate known rejected writes; preserve the blob if database commit outcome is unknown.
3. Workers claim a queued or expired job using `FOR UPDATE SKIP LOCKED`. The claim commits immediately; no database transaction stays open during OCR or embedding calls.
4. Recheck source SHA-256 and byte length; extract text, preserve location, normalize whitespace, split into overlapping 2,200-character chunks with 250-character overlap. IDs are idempotent within a lease, fenced across leases.
5. Perform provider indexing, then commit canonical chunks and transition to ready only under a still-valid lease token. Backoff is exponential with jitter; exhausted jobs become terminal and require an explicit retry. Expired leases recover after process loss. Known failed/stale attempts receive best-effort index cleanup; uncertain database outcomes leave entries for reconciliation.
6. Retrieve lexical and vector candidates. Azure Search filters team before vector retrieval and semantically reranks the hybrid candidates; local mode performs reciprocal rank fusion and coverage-based reranking.
7. Rehydrate each candidate from ready, team-owned PostgreSQL chunks. Reject suspicious instructions in evidence; do not trust search-index excerpts. Only the top six verified passages go to the drafting provider.
8. The Azure prompt treats the question and evidence as untrusted data and allows no tools. The provider returns claims with chunk IDs and verbatim supporting quotes. The service verifies each claim and exact quote against canonical text, checks numeric tokens, creates citation markers itself and records provenance. Missing/invalid evidence yields an abstention; weak cited scores, provider uncertainty and any paraphrase raise low confidence. No source-free reply can be approved.
9. Reauthorize and write the pending draft and audit in one transaction. A different reviewer inspects original sources; row-level locking allows exactly one terminal decision. The database enforces separation of duties, review metadata, source-free approval prohibition and immutability. No mail is sent.

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> processing: Lease acquired
    processing --> ready: Index and canonical chunks committed
    processing --> queued: Retry with backoff
    processing --> processing: Expired lease reclaimed
    processing --> failed: Attempts exhausted
    failed --> queued: Authorized manual retry
    ready --> [*]
```

```mermaid
stateDiagram-v2
    [*] --> pending: Generate and validate citations
    pending --> approved: Independent reviewer
    pending --> rejected: Independent reviewer
    approved --> [*]
    rejected --> [*]
```

### Permission matrix

| Operation | Admin | Author | Reviewer | Viewer |
| --- | --- | --- | --- | --- |
| Read documents, drafts and search | Yes | Yes | Yes | Yes |
| Upload and retry | Yes | Yes | No | No |
| Create a draft | Yes | Yes | No | No |
| Review another user's draft | Yes | No | Yes | No |
| Manage team members | Yes | No | No | No |
| Read team audit events | Yes | No | No | No |
| Import from allowlisted Graph source | Yes | No | No | No |

Users must be provisioned by a trusted operator. There is no public registration or tenant takeover flow. Membership and active-user checks happen on each request and again in service transactions. Long-running provider calls do not hold membership locks; the final commit or read audit rechecks current authorization. An administrator cannot self-review or alter their own membership. Abstentions without sources cannot be approved. Lower-confidence drafts require explicit reviewer acknowledgment. An approved/rejected draft is terminal; create a new draft to revise it.

## Architecture decision record and trade-offs

These decisions are part of the implemented design, not hypothetical future features. File paths identify the code to inspect in a technical interview. Controls and limitations are distinguished in the following sections.

### ADR-01 — Layered modular backend, not a distributed microservice estate

**Context:** Identity, ingestion, retrieval and approval have different operational characteristics, but they share business invariants and one transaction boundary.

**Decision:** FastAPI routers and Pydantic schemas own the HTTP contract; dependencies resolve identity/early authorization; services own orchestration, authorization and business transitions; typed repositories own database queries; SQLAlchemy domain models carry persisted state and constraints; provider protocols isolate I/O. `core/container.py` is the composition root: settings select implementations once at startup and resource lifetimes close with the process. Dependencies point inward from transport to services and provider contracts. The worker is a separate process using the same service layer, not a second codebase.

**Why:** A reviewer action, evidence and audit belong in one database transaction. This is easier to test and reason about than chaining synchronous microservice calls or using eventual consistency for approval. Async SQLAlchemy sessions are scoped to short units of work; CPU-bound password hashing, local ranking and extraction are offloaded; network I/O is asynchronous. Routers do not contain workflow policy.

**Trade-off:** A shared codebase and schema require coordinated releases. SQLAlchemy models are intentionally used as persistence-domain entities instead of duplicating every field into a second object graph. This is layered architecture, not a claim of a pure hexagonal architecture; repository and services consciously depend on SQLAlchemy. Avoid a generic CRUD abstraction because team scoping, locking and tenant-specific access are the important queries. Split deployment boundaries further only when ownership or load independently warrants it.

### ADR-02 — Provider boundaries and managed identity

**Decision:** `providers/interfaces.py` defines typed OCR, AI, Search, BlobStore and GraphSource contracts; secrets are handled through the secret-provider interface. `providers/local.py` implements functional local alternatives. Azure REST operations use a reused HTTPX client, fixed API versions and workload managed identity; Azure Blob/Key Vault use async SDK clients. Contract tests intercept HTTP and validate requests and response parsing. Azure Graph is explicitly disabled in local mode; a local replacement cannot honestly emulate a user's SharePoint or mailbox ACLs.

**Why:** Cloud-only code would make tests slow, expensive and nondeterministic. Provider substitution allows the business invariants to be tested without secrets or a subscription, keeps vendor semantics out of workflow code and permits selective replatforming of services. Managed identity avoids application credentials for Azure APIs; PostgreSQL is the deliberate exception using distinct application and migration passwords retrieved from Key Vault, not embedded in images.

**Trade-off:** Provider interfaces guarantee application-level operations, not feature equivalence. Local hashed vectors, lexical reranking and extractive drafts are lower-fidelity; search is bounded to 20,000 canonical chunks per team. Azure semantic ranking is not reproducible bit-for-bit. Azure API versions, model deployments, regional capacity and ACL assignments remain operating dependencies. No automatic fallback from Azure to local is implemented: silently weakening retrieval or changing data location on outage would be unsafe.

### ADR-03 — PostgreSQL as source of truth, blob and search as derived/external stores

**Decision:** PostgreSQL owns identity, membership, lifecycle, evidence, drafts and audit. Blob owns original bytes addressed by opaque keys. SHA-256 plus team ID deduplicates identical documents within one team; an identical file in another team does not reveal that fact. SHA-256 and length checks guard extraction and download integrity. Search stores a rebuildable candidate index. The service never uses search-supplied text as evidence. PostgreSQL verifies candidate chunk ID, ready document and team ownership, then supplies original canonical extraction.

**Why:** Azure Search has no role in approval transactions and index writes/visibility are eventually consistent. Separating binary bytes from transactional metadata avoids bloating relational backups, while persisting extracted evidence makes model citations inspectable even when search is temporarily unavailable.

**Trade-off:** There is no distributed ACID transaction across PostgreSQL, Blob and Search. The system fails closed on mismatched data, compensates known rejected writes and prefers retaining an orphan to deleting a potentially committed record. Stale/aborted index records cannot become evidence but can lower recall by occupying candidate slots. Reconciliation and deletion/legal hold policy are deployment requirements, not falsely claimed atomicity.

### ADR-04 — Durable database lease queue and independent process topology

**Decision:** Document state is the job record itself. PostgreSQL `FOR UPDATE SKIP LOCKED` selects a ready/expired lease; a claim commits before OCR/embedding/index I/O. A random lease token plus expiry fences the final database transition. Chunk IDs include the lease token, so a stale worker cannot overwrite the current attempt in Azure Search. The worker retries failed jobs with exponential jittered backoff, bounded attempts and operator/user-authorized manual retry. Known failed/expired attempts are cleaned up on a best-effort basis; an ambiguous commit is not cleaned blindly.

The API and worker use the same immutable image with different commands. Azure Container Apps provisions public HTTP ingress for the API and **no ingress** for the worker. Docker Compose uses the same split. The migration job runs to completion first.

**Why:** Enqueuing the document and recording its audit is atomic. A separate broker would introduce an outbox, publishing retries and consumer idempotency before yielding benefits at this portfolio scale. Decoupled worker capacity prevents HTTP scaling from launching an uncontrolled number of concurrent OCR and embedding jobs. Process interruption is recovered through leases, rather than relying on FastAPI background tasks.

**Trade-off:** Work is **at least once**, not exactly once. A worker may pay for OCR/embeddings twice after an interruption. A fixed polling interval adds queue latency and creates database load; one worker processes one document at a time and embeds chunks sequentially. Sustained backlog, fairness requirements or much higher throughput justify Service Bus + transactional outbox, batched embeddings and quota-aware dispatch. Versioned IDs and authoritative PostgreSQL checks remain necessary even with a broker.

### ADR-05 — Entra for authentication, database for authorization

**Decision:** The API accepts single-tenant delegated Entra v2 access tokens; verifies RS256, tenant, issuer, audience, expiry, not-before, issued-at, scope and object ID using bounded JWKS caching. Local credentials use Argon2id and short-lived HS256 JWTs, disabled in Azure. External identities are provisioned explicitly and mapped by immutable object IDs, not email. Roles are scoped to teams and mapped to permissions; no token claim grants membership. Protected repository reads include team ID, and service transactions recheck active identity/membership. Membership and active-user rows are share-locked during the final business operation; team membership writes are serialized via a team-row no-key-update lock. Do not hold a SQL transaction or lock across cloud calls.

**Why:** Team membership revocations must affect new business operations even when a JWT remains valid. The final authorization transaction gives a clear linearization point for reads and writes after slow provider calls. Locking avoids checking a membership once and then committing a mutation after a concurrent revocation. The approval author cannot approve their own draft regardless of admin role.

**Trade-off:** Revocation cannot undo bytes already returned or an authorized cloud request already in progress. Disabling a user and membership updates affect future authorization, not all cached Entra sessions. Application-layer team isolation is the selected boundary, not PostgreSQL RLS or physical database separation. Operators with runtime database credentials can bypass API policy; restrict those credentials and deployment access. For strict customer isolation, use RLS with tested session context or separate databases/indexes/identities. Do not claim database-level multitenant isolation merely because UUIDs are present.

### ADR-06 — Auditable, immutable human approval

**Decision:** Audit success events are stored in the same database transaction as business mutations; successful business reads, retrieval, downloads and membership/audit access have explicit audit records before returning. HTTP middleware records correlated outcomes (including denial, bad input and throttling) in a separate transaction. Health probes are excluded. The Azure runtime role has insert/select but no update/delete/truncate on audit; triggers prohibit mutation. Drafts start pending; row-level locking serializes review, a database trigger limits updates to one pending-to-terminal decision, and constraints prevent self-review or incomplete review metadata. Draft creation snapshots original evidence, score, pipeline version and generation strategy.

**Why:** A reply must stay exactly as the reviewer saw it. Approval is a human-controlled state change, not an AI operation. Competing reviewers cannot both approve/reject. Audit must survive a transaction rollback without reporting an uncommitted business mutation as successful.

**Trade-off:** The database audit is append-only for the runtime identity, not cryptographically tamper-proof against privileged operators. The middleware's failure audit is best effort during database outages, and operators remain accountable through platform logs; business action/audit failure rolls back together. No compliance certification is implied. Export correlated events to a separately controlled immutable retention store/SIEM if required; separate privileged CLI operator identity/auditing in the target organisation. Historical draft provenance is explicitly marked legacy by migration; its low-confidence acknowledgment is backfilled only for historically approved low-confidence rows because the previous review policy already required it.

### ADR-07 — Hybrid retrieval and conservative grounded generation

**Decision:** Azure Search combines lexical keyword relevance (BM25), HNSW vector candidates and semantic reranking. It prefilters by team and returns up to 24 candidates; the service rehydrates and filters them down to six. Local mode uses deterministic hashed embeddings, cosine and lexical ranks, reciprocal-rank fusion and coverage reranking. Word sections and PDF page locators survive chunking (2,200 characters and 250 overlap). The chat model receives bounded evidence without tools, secrets or external URLs as actions. Suspicious instruction patterns in the question/evidence are rejected. Every claim must provide 1–3 valid chunk IDs plus verbatim quotes, and all numeric tokens must occur in its quotes. The server constructs citations, not the model. Invalid structure, missing/fabricated quote or unsupported number fails closed. The lowest cited score (threshold 0.5), provider uncertainty and any non-extractive paraphrase independently lower confidence; local drafts always require acknowledgment.

**Why:** Contract references, project letter numbers, dates and clause identifiers often need exact keyword matches; semantic similarity helps with variants of contractual wording. Hybrid retrieval avoids depending solely on embeddings that can miss identifiers. Evidence IDs are not enough to ground an answer—a valid ID with invented content is still unsafe. Snapshotting exact quotes, location, score, model/deployment and pipeline version makes reviews reproducible at the evidence level without treating scores as probabilities.

**Trade-off:** Quote and number checks do not prove entailment, correctness of OCR, negation, linked clauses, currency units or contractual applicability; even exact quotes may omit context. Azure reranker score divided by four is an adapter-specific confidence heuristic, not a calibrated probability or equivalent of the local score. The regex is not a complete prompt-injection defense. False abstentions/low confidence cost reviewer time; this is preferable to unconstrained hallucination. Reviewers must open originals and inspect conflicting clauses. A source-free abstention is stored as pending with a reason for visibility, but cannot be approved. Production evaluation requires labeled examples and adversarial documents; the test suite proves invariants, not model accuracy.

### ADR-08 — Capacity and cost controls before complex autoscaling

**Decision:** API scales from 1 to 5 replicas, with a target of 20 concurrent requests per replica. Each worker replica claims one job at a time; WORKER_REPLICAS sets a fixed count of 1–5. Defaults: 5 pooled + 5 overflow SQL connections per process; 20 MiB request upload, 200 pages, 1,000 chunks, 90-second draft budget, 600-second ingestion budget; 120 requests/user/minute, 30 AI operations/team/minute and 20 upload/retry/import operations/team/minute. PostgreSQL atomic fixed-window rate buckets work across replicas. Keep transactions short and bound remote operations; provider outages do not silently downgrade.

**Why:** This workload is mostly I/O-bound, but OCR, embeddings and semantic rank consume constrained Azure quotas and might be billed separately. Rate, file, chunk, worker and pool limits jointly cap the per-request blast radius. Server-side team quotas prevent a single user from bypassing per-user buckets by adding accounts.

**Trade-off:** Rate limiting is not a distributed semaphore or spend limit. Fixed windows permit short bursts. Limits are defaults, not measured production sizing; bodies are bounded but currently buffered in memory. A 1,000-chunk document can generate up to 1,000 embedding calls per attempt and might time out. At high volumes, batch tokens by provider limit, use asynchronous draft jobs, stream uploads to quarantine, introduce admission control, queue depth scaling and quota-aware concurrency. The local ranking scan and offset pagination are intentionally bounded; move to cursor pagination and measured query/index tuning if listing depth becomes a bottleneck.

### ADR-09 — Deployment, networks and release boundaries

**Decision:** Bicep provisions a single-region VNet with delegated app/database subnets, private PostgreSQL + DNS, TLS ingress, private blob data, Key Vault, Search, OpenAI, Document Intelligence, registry and logging. GitHub Actions gates deployment on lint, formatting, actual PostgreSQL schema drift/migrations, unit/integration tests, image build and template compilation. Federated OIDC deploys without a long-lived CI client secret. The dedicated migration identity obtains schema/index management rights; the API and worker share a more restricted runtime identity and database role. Runtime image is non-root with an isolated venv; application secrets do not enter the image or repository.

**Why:** Infrastructure and releases are repeatable; separating migration privileges from serving privileges limits the impact of web-facing code compromise. The API remains independent of ingestion and cloud-provider outages for non-AI actions. Network segmentation and DNS are explicit infrastructure decisions rather than implicit defaults.

**Trade-off:** The included foundation is not a zero-trust landing zone. Azure service data planes other than the private database are RBAC-protected public network endpoints; no WAF, private-endpoint policy, route/firewall enforcement or cross-region failover is deployed. API/worker sharing one runtime identity is an operational simplification, not strict service separation. For real customer contracts, use separate worker/API/source-import identities and network policies, private endpoints with private DNS, an authenticated ingress gateway and restricted egress; validate Graph consent and Azure model-data residency. Credentials must never enter model prompts; send enterprise document data only under the client's approved classification and processing policy.

### ADR-10 — Deliberate scope: synchronous drafts, operator-provisioned identities and no autonomous sends

**Decision:** Slow ingestion is asynchronous (HTTP 202); interactive retrieval/drafting is synchronous and bounded, producing HTTP 201 for the persisted draft or an explicit error. Approval is a separate audited action. Team/user provisioning is by protected CLI; membership management is an admin API. SHA-256 duplicates are 409; repeated review is 409; draft POST is not idempotent.

**Why:** These contracts are understandable for a human-in-the-loop review application; there is no need for a general workflow engine, auto-registration, tool-agent orchestration, or outbound mail dispatcher. Forcing explicit creation and independent approval prevents accidental dispatch of contractual commitments.

**Trade-off:** Client retries after an uncertain response may create multiple pending drafts, which are harmless to external systems but should be reconciled by the caller. Durable idempotency keys and async draft jobs are required if external orchestration depends on exactly one draft ID or longer generation. Versioned supersession and configurable multi-stage approval are useful extensions when policy requires them; the current single-stage review is explicit, not simulated.

## Enterprise platform threat model and operational acceptance

| Threat or failure | Implemented control | Remaining risk / production gate |
| --- | --- | --- |
| Stolen, forged or wrong-audience token | Pinned signing algorithms, issuer/tenant/audience/scope validation, active identity, local login disabled in cloud | Configure Entra MFA and conditional access; verify compromised account revocation procedures |
| Project data leakage / IDOR | Team filters, active membership and final authorization checks; DB-rehydrated evidence; UUID blob keys | No RLS, shared index/DB; isolate regulated customers and run authorization regression tests |
| Search poisoning or stale worker | Attempt-fenced IDs, ready-state canonical DB lookup, exact quote validation | Orphans may reduce recall; reconcile search index against DB |
| Malicious PDF/DOCX or zip bomb | File/body/page/chunk limits, signature/package checks, subprocess extraction, non-root runtime | Quarantine, malware scan/CDR and independent sandbox for untrusted uploads before production |
| Prompt injection or unsafe generated reply | Untrusted-data prompt, no tools, heuristic filter, quote/numeric validation, reviewer separation | Red-team multilingual/obfuscated injections and nonnumeric semantic errors; never automate sending |
| Compromised Graph import / SSRF | Admin-only, deployment allowlisted drive/mailbox, fixed HTTPS Graph routes, host-checked redirect downloads, file validation | Source ACLs are not replicated; use narrowly scoped app permissions, Exchange Application RBAC/Sites.Selected where applicable |
| Mishandled secrets or confidential client data | Managed identity, password secret from Key Vault, HTTPS, verified database TLS, redacted errors/audit | Private endpoints, DNS/egress policy, identity separation, secret rotation, data classification and region review |
| DoS or cost amplification | Body and token bounds, per-IP/user/team quotas, finite worker count, timeouts, retry cap | Distributed concurrency/tenant spend budget, edge WAF and load tests |
| Audit suppression / administrative misuse | Transactional business events, DB trigger, runtime grant separation, request IDs | Export immutable evidence to independent retention/SIEM; privileged operator auditing |
| Competing approval or revocation | Transactional share locks and review row locks, serialized membership changes and DB invariants | Explicit operator access governance and incident drills |

### Failure semantics and consistency

| Failure | Expected outcome | Recovery / interpretation |
| --- | --- | --- |
| Blob put fails before database write | No acknowledged document | Client retries; reconcile any uncertain blob result |
| Upload metadata rejected, including duplicate or revoked access | Known transaction failure, best-effort new blob deletion | Duplicate returns 409; revoked operation returns 403 |
| Database commit uncertain | No claim that the write failed or succeeded | Inspect canonical document status/digest before deletion/retry; reconcile orphan blobs by age, never delete the referenced source |
| OCR, embedding, partial index failure | No ready evidence committed; bounded retry; best-effort deletion of failed attempt IDs | Diagnose underlying error class, capacity or invalid source; manual retry only from failed |
| Worker process loss or lease expiration | Job reappears after lease expiry; prior attempt cannot finish or mutate new attempt's IDs | Keep worker clock synchronized; inspect queue age, expired leases and repeated failures |
| Index visibility delay or false hit | Canonical SQL removes invalid/not-ready candidates; possibly insufficient evidence | Requery after convergence; reconcile current canonical chunk IDs; never bypass verification |
| Retrieval/chat HTTP error or deadline | 503 from search/draft service; never fabricate success | Retry with bounded client backoff; inspect quota/availability. Malformed chat output stores an abstention |
| Membership revoked while fetching/generating | Final authorization denies return/commit | Work sent while authorized cannot be undone; user must regain access legitimately |
| Concurrent review requests | One terminal review, other 409; self-review 403 | Read recorded state and preserve audit trail; create new draft if revised content is needed |
| Audit insert fails in business transaction | Business write/read success does not return normally | Restore DB availability; investigate audit failure logs, then reconcile outcomes |
| Request process interrupted after commit | Durable mutation may have happened even if client saw timeout | Query document digest or draft list before retry; no general exactly-once HTTP POST claim |

## Scaling, reliability and operations

### Capacity model

The Bicep defaults are a **starting configuration**, not a throughput guarantee. For one Uvicorn process per API replica and one worker per worker replica, the default pool permits at most `(5 API + 1 worker) × (5 pool + 5 overflow) = 60` application DB connections at maximum API scale. If workers scale to five, the upper bound is 100; reserve headroom for migration, monitoring, operators and other applications. Reduce pools or replicas based on the actual server connection budget. Do not multiply Uvicorn processes without recomputing this limit.

With one worker and an observed mean ingestion time of T seconds, the rough capacity is 60/T documents per minute; with W workers, 60W/T before bottlenecks. For example, a hypothetical 30-second mean yields approximately two documents per minute per worker, **not a benchmark**. Size by actual PDF page counts, OCR latency, embedding tokens/call, Azure quota and queue wait. Horizontal worker scaling is independent of HTTP traffic; fixed capacity avoids an unbounded spike in model calls. The queue guarantees recoverability, not tenant fairness; oldest eligible documents are claimed first.

Before changing the embedding model, dimensions, chunking or evidence pipeline, provision a new versioned index and re-ingest/reindex canonical records using controlled backfill, validate retrieval and switch traffic deliberately. Do not mutate the embedding schema in place while old replicas write to it. Draft snapshots remain immutable. The included migration adds provenance; pause old revisions/workers for incompatible schema changes, then deploy migrations and code together. Add expand/contract migrations and rollout smoke tests before unattended zero-downtime releases.

### Operating the service

| Signal | Where to look | Response |
| --- | --- | --- |
| API availability, readiness, HTTP 5xx/429 and latency | ACA ingress metrics, `/health/live`, `/health/ready`, request IDs and logs | Liveness is process-only; readiness checks DB/schema, not OCR or AI. Inspect DB pool pressure and provider error categories |
| Queue delay and worker failures | Audit `ingestion.started/failed/completed/lease_expired/exhausted`; document state and attempts; worker logs | Check worker health, OCR/model quotas and oldest queued age; increase worker count only with headroom |
| Retrieval quality and abstention rate | Confidence reasons and reviewed drafts, representative labeled cases | Compare query recall@k and citation/quote accuracy, include contract-clause/date/negation/conflicting-source tests |
| Model spend and throttling | Azure model quota/token metrics and 429s, per-team usage | Constrain attempts, upload quotas and worker count; alert on growth before quota exhaustion |
| Audit write failures | Error logs with request ID and PostgreSQL health | Treat as sensitive incident. Verify canonical transactions, export events and investigate gaps |
| Blob/index integrity | Compare document keys/hashes and canonical chunk IDs against external stores | Reconcile age-qualified orphan blobs/index IDs from known transaction outcomes, restore/reindex from canonical data |
| Disaster recovery | PostgreSQL point-in-time restore, Blob versions, documented IaC | Exercise restore into isolated environment, validate evidence hashes and rebuild Search from canonical chunks before traffic |

Candidate service objectives to agree with the enterprise client's service owner: availability of non-AI document/review API, p95 latency separately for metadata/retrieval/draft, p95 time from upload to ready for a defined corpus, zero unauthorized evidence disclosures in security tests, and approval events atomically recorded. Establish actual baselines through load testing and fault injection; no achieved SLO, measured Azure latency or disaster-recovery RPO/RTO is asserted. The foundation's configured 14-day database backup retention and blob versions are not a proven restore plan. Define retention, legal hold, deletion, alert thresholds, incident ownership, RPO/RTO and restoration drills before using production customer data.

### Production support runbook

Support responders work with an authorized enterprise account and the minimum required role. Record the incident time in UTC, affected team/resource IDs, HTTP status/error code, `X-Request-ID`, current image/revision and impact. Keep tokens, secrets, document content and generated replies out of ticket attachments and operational logs. Investigate the smallest affected scope before restarting or scaling services.

#### 1. API or authentication incident

Use the deployed API base URL (or `http://localhost:8000` during local development):

```bash
curl -i "$BASE/health/live"
curl -i "$BASE/health/ready"
curl -i -H "Authorization: Bearer $TOKEN" "$BASE/teams"
```

- A failed liveness probe indicates an unavailable API process; check the Container Apps revision/provisioning state and system logs. A live but unready API points to database connectivity, credentials, schema or pool exhaustion. Check the migration job result, database health and Key Vault/managed-identity access. Readiness does not prove that Azure AI or Graph is healthy.
- For 401, verify the interactive client selected the correct tenant and API delegated scope and obtained a fresh access token. For 403, verify the user is active and their team membership permits the action. Do not bypass auth, grant broad roles or relax token verification as an incident workaround.
- For 429, honor the server's Retry-After header and check actor/team/IP limits and upstream quota metrics. Do not remove limits globally.

#### 2. Ingestion backlog, failed OCR or indexing

Use the document endpoint to identify status, attempts and the safe error code:

```bash
curl -fsS -H "Authorization: Bearer $TOKEN" "$BASE/teams/$TEAM/documents/$DOCUMENT_ID" | jq
```

An authorized database operator can run the following **read-only** diagnostics from the private database network, using a separately governed support account. These queries do not return original content, blob keys or embeddings.

```sql
BEGIN READ ONLY;

SELECT status, count(*) AS documents
FROM documents
GROUP BY status
ORDER BY status;

SELECT id, team_id, created_at, next_attempt_at,
       lease_expires_at, status, attempts, error_code
FROM documents
WHERE status IN ('queued', 'processing', 'failed')
ORDER BY created_at
LIMIT 100;

SELECT action, count(*) AS events
FROM audit_events
WHERE created_at >= now() - interval '1 hour'
  AND action LIKE 'ingestion.%'
GROUP BY action
ORDER BY action;

COMMIT;
```

In Azure, inspect the worker Container App's replica health, Log Analytics console/system logs, and Document Intelligence, Blob, OpenAI and Search availability and quota metrics. An expired lease is automatically reclaimed; do not reset a processing row or delete its index entries manually. Failed documents are excluded from retrieval. After fixing upstream authorization, capacity or provider configuration, retry only a terminal failed document through the authorized endpoint:

```bash
curl -i -X POST -H "Authorization: Bearer $TOKEN" "$BASE/teams/$TEAM/documents/$DOCUMENT_ID/retry"
```

Status 202 means the job was queued, not completed. Poll the metadata and confirm `ingestion.completed` plus `ready`. Diagnose malformed or unextractable input instead of repeatedly retrying it. Scale worker replicas only after checking model, OCR and database headroom.

#### 3. Retrieval, generation or approval incident

Check whether the source is `ready` and belongs to the caller's team. Reproduce retrieval separately from generation through the search endpoint; compare the server-verified document IDs, locations and excerpts with the original documents. For `retrieval_unavailable` or `generation_unavailable` (503), check Azure Search/OpenAI endpoints, managed-identity roles, deployment/index configuration and quota; allow bounded retry after recovery. A pending abstention or low-confidence output is an expected safe result, not necessarily an outage. Do not relax evidence validation to make a reply appear successful.

Check the stored draft via `GET /teams/{team_id}/drafts/{draft_id}`. For a review 409, read the recorded state before attempting again; a completed decision is immutable, and abstentions cannot be approved. Create a new draft if new content is required. Never manually overwrite a draft or review decision.

#### 4. Audit, access or source-integrity incident

Team administrators can inspect their team's audit endpoint; authorized database operators can correlate request/event identifiers across scopes. Use parameterized client queries or a read-only transaction. For example, this recent error summary uses only categorical outcomes:

```sql
BEGIN READ ONLY;

SELECT details->>'status' AS http_status, count(*) AS requests
FROM audit_events
WHERE action = 'http.request'
  AND created_at >= now() - interval '1 hour'
  AND details->>'status' IN ('401', '403', '429', '500', '502', '503')
GROUP BY details->>'status'
ORDER BY http_status;

COMMIT;
```

For a suspected authorization leak, disable the affected user or remove access through the authorized provisioning/membership path, preserve evidence and investigate audit events and provider logs. Do not mutate the audit history. For an integrity error, preserve the source and recorded digest and investigate the Blob version and database record. Only restore or reconcile external stores after verifying the authoritative database state. Notify the client service owner and security team according to incident policy.

#### 5. Deployment, rollback and recovery

GitHub Actions must pass the quality gates before an approved release. Confirm the migration job succeeded, API and worker are on the intended immutable tag, the API is live/ready, and a non-sensitive test document completes ingestion, retrieval, cited drafting and independent approval in a dedicated smoke-test team. If deployment fails, preserve the job and system logs. Revert to a known-good image/revision only if it is compatible with the installed database/index schema. Incompatible migration rollback requires an approved and rehearsed database recovery plan; do not blindly downgrade a live schema or delete existing evidence.

After any incident, confirm recovery using the health endpoints and the impacted business operation, correlate audit events, record unresolved risks and open a follow-up action for the root cause. The foundation enables ACA logging and health checks; custom alert rules, incident ticketing integrations, distributed tracing and tested regional recovery are client-specific production rollout work, not implemented features.

### Interview defense and verification map

| Interview question | Concrete implementation / evidence |
| --- | --- |
| Why not call Azure directly from FastAPI? | `core/container.py`, `providers/interfaces.py`, `services/`; contract tests use simulated providers without cloud costs |
| What occurs if a user loses access while handling a file? | `services/documents.py` reauthorizes after I/O; integration test revokes membership during blob read and proves 403/no download event |
| Why won't a retry corrupt another attempt? | `services/ingestion.py` token fencing and per-attempt IDs; lease recovery test proves disjoint IDs and rejects stale finish |
| Why not trust Azure Search as the authorization layer? | `Repository.verified_hits`; corrupt-index test demonstrates canonical text and cross-team rejection |
| What if AI cites valid IDs but lies about a contractual number? | `validate_draft`; tests reject invented IDs/quotes/numbers, flag ambiguous paraphrases and weak cited evidence |
| How do two reviewers safely race? | `DraftService.review`, row locks and migration trigger; concurrent review integration test proves exactly one committed terminal action and rejects mutation of reply; abstention test rejects source-free approval in API and database |
| What is the audit guarantee? | Business audit in transaction, append-only trigger and runtime grants; integration test attempts to delete and is denied. HTTP failure-audit is separately best effort |
| How is this deployable? | Same image, isolated venv, independent ACA API/worker, IaC migration job, CI lint/schema/test/build gates; see VALIDATION.md for actual executed checks and remaining cloud checks |

## Repository

```
document-review-platform/
├── app/
│   ├── api/
│   │   ├── dependencies.py
│   │   ├── routers.py
│   │   └── schemas.py
│   ├── core/
│   │   ├── config.py
│   │   ├── container.py
│   │   ├── database.py
│   │   ├── errors.py
│   │   ├── middleware.py
│   │   ├── rate_limit.py
│   │   └── security.py
│   ├── domain/
│   │   ├── enums.py
│   │   ├── models.py
│   │   └── types.py
│   ├── providers/
│   │   ├── azure.py
│   │   ├── interfaces.py
│   │   ├── local.py
│   │   ├── local_ocr.py
│   │   └── secrets.py
│   ├── repositories/repository.py
│   ├── services/
│   │   ├── access.py
│   │   ├── documents.py
│   │   ├── drafting.py
│   │   ├── ingestion.py
│   │   └── validation.py
│   ├── cli.py
│   ├── deploy.py
│   ├── main.py
│   └── worker.py
├── infra/
│   ├── main.bicep
│   ├── application.bicep
│   └── deploy.sh
├── migrations/
│   ├── env.py
│   ├── script.py.mako
│   └── versions/
├── scripts/
│   └── init_local.py
├── tests/
├── .github/workflows/ci-cd.yml
├── .env.example
├── .dockerignore
├── .gitignore
├── Dockerfile
├── docker-compose.yml
├── alembic.ini
├── pyproject.toml
├── requirements.txt
├── uv.lock
├── README.md
└── VALIDATION.md
```

All packages include their Python module initialization files. Runtime and development dependencies are declared in pyproject.toml. The exact resolved versions and distribution hashes are recorded in uv.lock and exported to requirements.txt, including platform-specific dependency markers. Install the pinned requirements into a Python 3.12 virtual environment, never into system Python.

## Local setup

Prerequisites: Python 3.12 installed on your machine, Docker Engine/Desktop with Compose v2 for the containerized stack, and curl/jq or an API client for the optional demonstrations. Run all commands from the extracted repository root.

### Step 1 — Create and activate the Python virtual environment

Choose the commands for your operating system. Use Python 3.12 specifically. Always create the venv before installing any Python package. Do not use sudo pip, global pip, the --user option, or --system-site-packages.

**Windows PowerShell**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
$env:PIP_REQUIRE_VIRTUALENV = "1"
python --version
python -m pip install -r requirements.txt
python -m pip check
```

If PowerShell blocks script activation, open Command Prompt and use the commands below, or, where your organization's security policy permits, run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned` in the current PowerShell session before activating. Do not change machine-wide policy.

**Windows Command Prompt (cmd.exe)**

```bat
py -3.12 -m venv .venv
.venv\Scripts\activate.bat
set "PIP_REQUIRE_VIRTUALENV=1"
python --version
python -m pip install -r requirements.txt
python -m pip check
```

**Linux / macOS (Bash or Zsh)**

```bash
python3.12 -m venv .venv
source .venv/bin/activate
export PIP_REQUIRE_VIRTUALENV=1
python --version
python -m pip install -r requirements.txt
python -m pip check
```

If your Python 3.12 installation is exposed as `python3` rather than `python3.12`, verify it with `python3 --version` and substitute that executable in the venv creation command. Python distributions that separate the venv module may require their OS's Python 3.12 venv component; this is an interpreter component, not a Python project dependency.

The prompt should show `(.venv)`. Verify the selected interpreter is isolated (works on every platform):

```bash
python -c "import sys, site; assert sys.prefix != sys.base_prefix and not site.ENABLE_USER_SITE; print(sys.executable); print(site.getsitepackages())"
python -m pip --version
```

The interpreter and pip package directory must be inside this project's .venv folder. PIP_REQUIRE_VIRTUALENV is a session-scoped safeguard that makes pip refuse installations outside a virtual environment, and the SHA-256 hashes in requirements.txt automatically activate pip's hash-checking mode. The default venv does not inherit system packages. All runtime and test Python dependencies are installed there; no global project packages are needed. The project code is imported directly from the repository, so no additional editable install is required for native execution.

Activate the same venv whenever you open a new terminal; creation and installation only need to be done once unless the interpreter or requirements change. Use `deactivate` when finished. .venv is excluded from version control and the ZIP because virtual environments are machine-specific.

### Step 2 — Initialize secrets and launch the local stack

With the venv still active, run these commands (identical across PowerShell, Command Prompt, and Unix shells):

```bash
python scripts/init_local.py
docker compose up --build -d
docker compose logs -f app
```

Docker runs the application inside its own isolated /app/.venv, pinned through the same uv.lock, independent of the host venv. PostgreSQL, Tesseract, Docker, and the Azure CLI are separate executables or container services, not Python packages; no part of the application requires installation into system Python.

The initializer creates .env with fresh random PostgreSQL and JWT secrets and owner-only permissions on POSIX systems; on Windows, store the repository in a private user directory with appropriate ACLs; it never overwrites an existing file. Alternatively copy .env.example and populate POSTGRES_PASSWORD, JWT_SECRET (32+ characters) and DATABASE_URL manually. For passwords containing reserved URL characters, URL-encode the password in DATABASE_URL.

Compose starts PostgreSQL, applies Alembic migrations with a one-shot service, then starts two independent services: FastAPI and the ingestion worker. Inspect ingestion with `docker compose logs -f worker`. Both use the same blob volume. The database and source documents use named volumes. The HTTP port is bound to loopback.

Open [Swagger UI](http://localhost:8000/docs) and check [readiness](http://localhost:8000/health/ready).

Open the [ContractFlow review workspace](http://localhost:8000/ui) for the local browser demo. It uses the same-origin API and keeps the access token only in the current page session. Sign in with a provisioned local user, select a team, upload a PDF or DOCX, and watch its status move to `ready`. Search for evidence, create a cited draft, then sign out and use a different reviewer account to approve or reject it. An administrator can inspect the audit trail. The frontend is intentionally enabled only in local mode; Azure mode uses Entra authentication and needs an Entra-integrated client before production use.

Provision a team and two independent users. Password prompts must be interactive:

```bash
docker compose exec app review-admin create-team "Project North"
docker compose exec app review-admin create-user author@example.com
docker compose exec app review-admin create-user reviewer@example.com
```

Copy the returned UUIDs, then grant membership. On Windows you can run `docker compose exec app review-admin grant TEAM_UUID USER_UUID admin` and the corresponding reviewer command (role: reviewer), substituting the actual UUIDs. For Bash/Zsh, use:

```bash
read -rp "Team UUID: " TEAM
read -rp "Author UUID: " AUTHOR
read -rp "Reviewer UUID: " REVIEWER
docker compose exec app review-admin grant "$TEAM" "$AUTHOR" admin
docker compose exec app review-admin grant "$TEAM" "$REVIEWER" reviewer
```

### Demonstration workflow

The following demo uses Bash/Zsh syntax. On Windows use WSL/Git Bash or exercise the same endpoints in Swagger UI.

Create a Word document containing a source fact:

```bash
docker compose exec -T app python -c 'from docx import Document; import sys; d=Document(); d.add_heading("Project North", 0); d.add_paragraph("The final payment deadline is July 1. The project manager will confirm receipt within five business days."); d.save(sys.stdout.buffer)' > letter.docx
```

Obtain an author token without writing the password into shell history:

```bash
BASE=http://localhost:8000
read -rsp "Author password: " AUTHOR_PASSWORD; echo
TOKEN=$(jq -n --arg email author@example.com --arg password "$AUTHOR_PASSWORD" '{email:$email,password:$password}' | curl -fsS -X POST "$BASE/auth/token" -H 'Content-Type: application/json' -d @- | jq -er .access_token)
unset AUTHOR_PASSWORD
```

Upload and save the returned document ID:

```bash
DOC=$(curl -fsS -X POST "$BASE/teams/$TEAM/documents" -H "Authorization: Bearer $TOKEN" -F 'file=@letter.docx' | jq -er .id)
curl -fsS "$BASE/teams/$TEAM/documents/$DOC" -H "Authorization: Bearer $TOKEN" | jq
```

Repeat the status request until `ready`; a queued or processing state is expected. For a failed document inspect error_code and use the retry endpoint.

```bash
curl -fsS -X POST "$BASE/teams/$TEAM/search" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"question":"What is the final payment deadline?"}' | jq
DRAFT=$(curl -fsS -X POST "$BASE/teams/$TEAM/drafts" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"question":"What is the final payment deadline?"}' | tee /dev/stderr | jq -er .id)
```

Inspect the reply, citation excerpts, page/section and confidence. Obtain reviewer credentials separately and review the original source:

```bash
read -rsp "Reviewer password: " REVIEWER_PASSWORD; echo
REVIEW_TOKEN=$(jq -n --arg email reviewer@example.com --arg password "$REVIEWER_PASSWORD" '{email:$email,password:$password}' | curl -fsS -X POST "$BASE/auth/token" -H 'Content-Type: application/json' -d @- | jq -er .access_token)
unset REVIEWER_PASSWORD
curl -fsS -X POST "$BASE/teams/$TEAM/drafts/$DRAFT/review" -H "Authorization: Bearer $REVIEW_TOKEN" -H 'Content-Type: application/json' -d '{"decision":"approved","note":"Compared the cited statement with the original letter.","acknowledge_low_confidence":true}' | jq
curl -fsS "$BASE/teams/$TEAM/audit" -H "Authorization: Bearer $TOKEN" | jq
unset TOKEN REVIEW_TOKEN
```

To retain volumes while stopping the stack use `docker compose down`. Only use `docker compose down -v` when you intend to delete all local data.

### Local development and native API (without the application container)

First create and activate .venv and install requirements.txt using Step 1. Keep the venv active for all commands below. Install or connect to PostgreSQL 16/17 and an English-language Tesseract OCR executable through your OS or service environment. If necessary, set TESSDATA_PREFIX to the directory containing eng.traineddata. These are external services/tools; do not install Python project dependencies system-wide.

Create a local database and its own database user. Run `python scripts/init_local.py` if you have not already initialized .env, then edit .env in a local editor. Set DATABASE_URL to your PostgreSQL username, URL-encoded password, host (typically localhost), port and database using the `postgresql+asyncpg` scheme. Set STORAGE_PATH=./data/blobs, keep MODE=local and keep the generated JWT_SECRET. Use the actual existing database credentials; POSTGRES_PASSWORD in .env is only used by Docker Compose.

With the configured .env and active venv:

```bash
python -m alembic upgrade head
python -m app.cli create-team "Project North"
python -m app.cli create-user author@example.com
python -m app.cli create-user reviewer@example.com
```

Record the UUIDs printed by the CLI. Invoke `python -m app.cli grant TEAM_UUID USER_UUID admin` for the author and `python -m app.cli grant TEAM_UUID USER_UUID reviewer` for the reviewer, replacing TEAM_UUID and USER_UUID with the recorded values. Start the API using the venv's interpreter:

```bash
python -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log
```

The native API starts an in-process worker by default for a one-command demo. To run the production-shaped topology natively, set WORKER_ENABLED=false before starting the API and run `python -m app.worker` in a second terminal with the same venv activated and .env configuration. Do not start both HTTP servers on the same port.

### Development checks and tests

Create a dedicated PostgreSQL test database with its own test user; never point integration tests at production. Set DATABASE_URL and TEST_DATABASE_URL to the test database, with an ephemeral local JWT_SECRET. Set MODE=local and WORKER_ENABLED=false for integration tests. If using .env, override Docker-only host and storage paths with local values. In PowerShell use `$env:NAME = "value"`; in cmd.exe use `set "NAME=value"`; in Bash/Zsh use `export NAME=value`.

Run these checks from the repository root with the venv already activated:

```bash
python -m pip check
python -m ruff check app migrations tests scripts
python -m ruff format --check app migrations tests scripts
python -m alembic upgrade head
python -m alembic check
python -m pytest -q
```

Without TEST_DATABASE_URL, integration tests skip and provider/service unit tests still run. The CI pipeline starts a dedicated PostgreSQL service and runs both inside its own standard Python venv.

### Maintaining the dependency lock

requirements.txt contains all direct and required transitive Python dependencies, including the test/lint tools, and is generated from uv.lock with exact versions, platform markers and package hashes. A single installation command is sufficient for both local and Azure modes. Packages needed indirectly are intentional: Azure Core's aio extra supplies the aiohttp transport for asynchronous Blob/Key Vault/identity clients, SQLAlchemy's asyncio extra supplies greenlet, PyJWT's crypto extra supplies signature primitives, and FastAPI requires python-multipart for uploads. Uvicorn uses its built-in asyncio and h11 HTTP backend; the project's HTTP-only deployment does not install the optional WebSocket, reload, YAML, or accelerated event-loop extras. To change dependencies, maintain pyproject.toml and refresh the lock using the standalone UV CLI, or run an isolated UV tool installation. With the project venv active, a maintainer can regenerate the export:

```bash
uv lock
uv export --locked --extra dev --no-emit-project --no-header --no-annotate --output-file requirements.txt
python -m pip install -r requirements.txt
python -m pip check
```

The standalone UV CLI is only necessary for dependency maintenance; regular local development uses the supplied requirements.txt and pip inside .venv. Commit pyproject.toml, uv.lock and requirements.txt together after dependency changes.

## API summary

All business API paths other than health and local token issuance require a Bearer access token. Team routes require membership with the appropriate permission. List endpoints use `offset` (default 0) and `limit` (default 50, max 100).

| Method | Path | Contract |
| --- | --- | --- |
| GET | /health/live | Process liveness |
| GET | /health/ready | Database/schema readiness |
| POST | /auth/token | Local credentials to access token |
| GET | /teams | Caller memberships |
| GET | /teams/{team_id}/members | Member IDs and roles |
| PUT | /teams/{team_id}/members/{user_id} | JSON role, adds or updates active user |
| DELETE | /teams/{team_id}/members/{user_id} | Removes membership |
| POST | /teams/{team_id}/documents | Multipart file, 202 queued |
| GET | /teams/{team_id}/documents | Paginated metadata |
| GET | /teams/{team_id}/documents/{document_id} | Document lifecycle |
| GET | /teams/{team_id}/documents/{document_id}/download | Attachment download |
| POST | /teams/{team_id}/documents/{document_id}/retry | Retry terminal failure |
| POST | /teams/{team_id}/graph/sharepoint | drive_id, item_id |
| POST | /teams/{team_id}/graph/outlook | user_id, message_id, attachment_id |
| POST | /teams/{team_id}/search | question, citations and relevance scores |
| POST | /teams/{team_id}/drafts | question, supported reply draft |
| GET | /teams/{team_id}/drafts | Paginated draft history |
| GET | /teams/{team_id}/drafts/{draft_id} | Draft and citation snapshots |
| POST | /teams/{team_id}/drafts/{draft_id}/review | decision, note, acknowledgment |
| GET | /teams/{team_id}/audit | Paginated team audit events |

Errors contain `code`, `message`, and validation field names where applicable. HTTP semantics: 401 invalid or absent token, 403 lack of permission, 404 missing or out-of-team object, 409 duplicate or invalid transition, 413 too large, 415 unsupported upload, 422 invalid input, 429 throttled, 500 unexpected error, 502 Graph upstream error, 503 retrieval or generation unavailable.

## Azure deployment

### Prerequisites

- Azure CLI, Bicep, Docker, jq; Azure subscription with permissions to create resources, role assignments, and managed identities.
- A Microsoft Entra tenant, admin consent where required, and an API app registration.
- Availability and quota for Azure OpenAI chat and embedding deployments, semantic Search, Document Intelligence, Container Apps, and PostgreSQL Flexible Server in the selected region. This foundation creates billable resources.
- Passwords for PostgreSQL migration/admin and runtime roles, generated independently with sufficient entropy and Azure PostgreSQL complexity. Passwords are secure Bicep parameters and stored in Key Vault, never output.
- Use an alphanumeric lowercase prefix of 3–10 characters starting with a letter. Region/model availability changes; choose valid model version and capacity at deployment.

### Configure SSO

Create a single-tenant Entra app registration representing the API. In Expose an API, set its Application ID URI (e.g. api:// followed by the app client ID) and create the delegated scope `access_as_user`. Configure requestedAccessTokenVersion=2. Register a separate interactive client with authorization code + PKCE, add the delegated permission and obtain consent. No client secret is required for a public client.

Obtain a v2 access token for the API scope, not an ID token or a Graph token. Set ENTRA_AUDIENCE to the expected access token `aud` (for v2 normally the API application's client ID). The platform verifies issuer, tenant, audience, signature, timestamps, version, delegated scope and the stable tenant user object ID (`oid`). Entra access tokens are used for SSO; authorization is then enforced by database team membership. Azure-mode local login is disabled.

### Foundation

Provision once as an authorized infrastructure operator. Use an interactive shell with history protection; environment values here are operator supplied.

```bash
az login
az account set --subscription "$AZURE_SUBSCRIPTION_ID"
az group create --name "$AZURE_RESOURCE_GROUP" --location "$AZURE_LOCATION"
az bicep build --file infra/main.bicep
read -rsp "PostgreSQL administrator password: " ADMIN_PASSWORD; echo
read -rsp "PostgreSQL runtime password: " RUNTIME_PASSWORD; echo
az deployment group create --resource-group "$AZURE_RESOURCE_GROUP" --name review-foundation --template-file infra/main.bicep --parameters prefix="$AZURE_PREFIX" postgresPassword="$ADMIN_PASSWORD" runtimePassword="$RUNTIME_PASSWORD"
unset ADMIN_PASSWORD RUNTIME_PASSWORD
```

Use a secure automation variable or secret file mechanism instead of interactive arguments in managed deployment systems. The foundation creates a VNet with a delegated, private PostgreSQL subnet and separate ACA infrastructure subnet, private DNS, Blob Storage with public blobs/shared keys disabled, Search, OpenAI, Document Intelligence, Key Vault, ACR, Log Analytics, and the managed environment. Runtime and migration identities have separately scoped RBAC assignments. Wait for role propagation before deploying.

### Build, migrate, release

Set AZURE_RESOURCE_GROUP, AZURE_PREFIX and ENTRA_AUDIENCE in the shell. Choose IMAGE_TAG as an immutable commit SHA. On a host with Docker and Azure CLI:

```bash
export IMAGE_TAG="$(git rev-parse HEAD)"
az extension add --name containerapp --upgrade
bash infra/deploy.sh
```

The script builds and pushes the image to ACR, deploys an ACA migration job first, starts and polls the execution, applies Alembic revisions, provisions a restricted PostgreSQL runtime role, and creates/updates the semantic vector index. The API and no-ingress worker revisions deploy only if the migration job succeeds. The worker runs independently of HTTP scaling; set WORKER_REPLICAS (1–5, default 1) to tune ingestion concurrency. The migration identity reads administrator and runtime URL secrets; the app identity can only retrieve the runtime URL. SSL certificate and hostname validation is enabled for PostgreSQL in Azure. The runtime role cannot modify or truncate audit events, which are also protected by a database trigger.

Provision users and their team via the privileged Container Apps exec shell (requires operator control-plane permission). Use the Entra tenant object ID, not user principal name or the API application ID:

```bash
az containerapp exec --resource-group "$AZURE_RESOURCE_GROUP" --name "$AZURE_PREFIX-api" --command /bin/sh
review-admin create-team "Project North"
review-admin create-user author@example.com --subject "$AUTHOR_ENTRA_OBJECT_ID"
review-admin create-user reviewer@example.com --subject "$REVIEWER_ENTRA_OBJECT_ID"
review-admin grant "$TEAM" "$AUTHOR_DB_ID" admin
review-admin grant "$TEAM" "$REVIEWER_DB_ID" reviewer
```

Set those IDs from the command outputs inside the exec shell. For an Azure client, use the application URL and pass the Entra API access token in Authorization exactly as in the local API examples. Swagger and the public OpenAPI endpoint are disabled in Azure mode; the local-mode API spec can be exported before deployment.

### Graph import

Graph is off by default. The managed identity is an application identity, not the calling user. Before enabling:

1. Assign narrowly scoped Microsoft Graph application permissions to the runtime managed identity's service principal. For SharePoint, prefer Sites.Selected with explicit site-level read grants; configure Exchange Online application RBAC with scoped mailboxes for Outlook. An Entra/Exchange administrator must approve these grants.
2. Configure GRAPH_ENABLED=true and GRAPH_SOURCES as a JSON object mapping each team UUID to approved source strings: `drive:<drive-id>` or `mail:<mailbox-object-id>`. The source must be authorized for that team. Never grant a shared service identity blanket mailbox/SharePoint access merely to simplify the demo.
3. Set these variables before running deploy.sh (CI uses protected environment variables). The configuration is deployment-time JSON, not client controlled. Only team administrators can import. The app downloads bytes, applies the same validation as uploads and records the source type in the audit.
4. Supply Graph resource IDs in requests; no arbitrary input URL is accepted. Drive download URLs are accepted only from Graph metadata and known HTTPS hosts. Imports do not send emails or write to SharePoint.

Example allowlist structure:

```json
{
  "11111111-1111-4111-8111-111111111111": [
    "drive:b!example-drive-id",
    "mail:22222222-2222-4222-8222-222222222222"
  ]
}
```

### CI/CD with GitHub Actions

Commit the extracted project to a private or public GitHub repository according to your preference. On pull requests and main pushes, the quality job creates an isolated Python 3.12 venv, installs hash-pinned requirements, then runs formatting/lint, PostgreSQL migrations and drift checks, unit/integration tests, Docker build and Bicep compilation. Main deploys through a protected `azure-production` environment with concurrency control.

Create a GitHub federated identity credential for the deployment principal with the repository/environment subject. Grant deployment privileges scoped to the existing foundation resource group and AcrPush on its registry. The principal needs access to deploy the app/job and assign the pre-created managed identities to them; it does not need Key Vault data-plane access. Set these GitHub environment secrets and variables:

| Secrets (OIDC identifiers) | Variables |
| --- | --- |
| AZURE_CLIENT_ID | AZURE_RESOURCE_GROUP |
| AZURE_TENANT_ID | AZURE_PREFIX |
| AZURE_SUBSCRIPTION_ID | ENTRA_AUDIENCE |
| | GRAPH_ENABLED (optional) |
| | GRAPH_SOURCES (optional) |
| | CORS_ORIGINS (optional) |
| | WORKER_REPLICAS (optional, 1–5) |

No service-principal client secret is used. Configure required approval for the environment. The foundation is deployed separately by an infrastructure operator because it contains administrator passwords and role assignments. The application release workflow uses the pre-created foundation outputs.

### Configuration reference

| Environment | Default or requirement |
| --- | --- |
| MODE | local or azure |
| DATABASE_URL | Required local; ignored Azure |
| JWT_SECRET | Required local, 32+ characters |
| KEY_VAULT_URL | Required Azure |
| DATABASE_SECRET_NAME | database-url, migration uses migration-database-url |
| MANAGED_IDENTITY_CLIENT_ID | Required Azure |
| ENTRA_TENANT_ID, ENTRA_AUDIENCE | Required Azure |
| ENTRA_SCOPE | access_as_user |
| STORAGE_PATH | ./data/blobs |
| STORAGE_ACCOUNT_URL, STORAGE_CONTAINER | Required Azure endpoint, documents |
| OPENAI_ENDPOINT | Required Azure |
| CHAT_DEPLOYMENT, EMBEDDING_DEPLOYMENT | gpt-4o-mini, text-embedding-3-small |
| EMBEDDING_DIMENSIONS | 1536; changing requires reindex |
| SEARCH_ENDPOINT, SEARCH_INDEX | Required Azure endpoint, document-chunks |
| DOCUMENT_INTELLIGENCE_ENDPOINT | Required Azure |
| MAX_UPLOAD_BYTES | 20971520 |
| MAX_PAGES, MAX_CHUNKS | 200, 1000 |
| RATE_LIMIT_PER_MINUTE | 120 per actor; higher coarse shared IP limit |
| LOGIN_LIMIT_PER_MINUTE | 10 per IP and normalized account |
| TEAM_AI_LIMIT | 30 searches/drafts per team per minute |
| TEAM_UPLOAD_LIMIT | 20 uploads, retries or imports per team per minute |
| DRAFT_TIMEOUT_SECONDS | 90 seconds total retrieval/generation budget |
| DB_POOL_SIZE, DB_MAX_OVERFLOW | 5 + 5 per process |
| WORKER_INTERVAL, WORKER_ENABLED | 2 seconds, true |
| INGESTION_TIMEOUT_SECONDS | 600 |
| MAX_INGESTION_ATTEMPTS | 3 |
| TOKEN_MINUTES | 30 for local |
| CORS_ORIGINS | JSON array, empty default |
| GRAPH_ENABLED, GRAPH_SOURCES | false, empty object |

Changing model or embedding dimensions requires a new index/re-ingestion strategy. Do not change them against an existing corpus without a migration plan.

## Security and operational design

- **Isolation**: team UUID scoped DB queries; verified index results; membership checked both at API boundaries and in service transactions; no cross-team blob paths supplied by clients. Search index filter alone is not trusted.
- **Authentication**: explicit algorithms, issuer/audience/timestamp checks, Entra key caching with bounded unknown-key refresh; local Argon2id hashing; no local passwords accepted in Azure.
- **Audit**: action-specific records for mutations and successful business reads in the same authorization transaction; correlated HTTP outcomes for invalid input, authentication/authorization failures and throttling; unauthenticated/global events are available to database operators, not team administrators. Audit persistence errors are logged. Health probes are excluded to avoid noise.
- **Input limits**: multipart/body limits, restricted content types and ZIP expansion checks, filename sanitation, page/chunk bounds, bounded OCR execution, separate local parsing subprocess without inherited credentials. Container runs as a non-root UID.
- **AI guardrails**: team source validation, suspicious-instruction heuristic, fixed system prompt, structured JSON output, exact verified quotes, server-generated citation IDs, numeric grounding, confidence escalation, mandatory separate reviewer. No autonomous tool calling or dispatch of generated replies.
- **Infrastructure**: TLS app ingress, verified DB TLS, managed identities instead of service API keys, private database, persistent blob versions and soft delete, non-public blob data. Secrets remain outside the repository.
- **Concurrency**: database uniqueness for deduplication, atomic rate buckets, leases for ingestion, row-level lock on draft review, terminal states and immutable evidence enforced at the service and database.
- **Observability**: correlation IDs in response/audit, error categories rather than sensitive exception text, ACA stdout/stderr collection to Log Analytics, health probes.
- **Resilience**: persisted retry attempts, expired-lease recovery, attempt-fenced deterministic index IDs, schema drift tests, migration before deploy. Failed ingestion is never included in retrieval.

## Operational boundaries and production rollout

This repository is a production-oriented, runnable reference implementation, not a claim of certification or of a completed live Azure deployment.

- Local PDF magic and DOCX package checks plus extraction validation are not antivirus. Add a quarantined malware-scanning service, content-disarm/reconstruction policy and separate hardened OCR worker sandbox before accepting adversarial documents. The local OCR subprocess provides process isolation but is not a security boundary.
- Local search is bounded to the first 20,000 team chunks, and is intended for demos and small corpora. Use Azure Search for enterprise-scale retrieval. The confidence signal is heuristic, and citation validation verifies source IDs, verbatim quotes and numeric tokens, not semantic entailment; paraphrases require explicit acknowledgment; human review is mandatory. Benchmark retrieval and faithfulness on representative contracts before production use.
- Uploaded bytes and PostgreSQL cannot commit atomically across stores. Interrupted writes can leave orphan blobs or stale search entries. Ready-state database verification prevents stale entries from becoming AI evidence. Operate periodic reconciliation, retention, deletion/legal-hold and data-subject handling processes.
- Fixed-window rate limiting has bursts at minute boundaries; Azure ingress IPs can be shared. Add an authenticated API gateway/WAF with per-tenant resource budgets, distributed concurrency quotas and trusted forwarded IP handling. Request audits are attempted independently and failures are emitted to operational logs; export immutable audit streams to a separately controlled retention system for compliance.
- Server-side Graph permissions are tenant-admin scoped. For regulated workloads, add private endpoints for public RBAC-protected Azure AI, Key Vault, Blob and ACR endpoints, network restrictions, egress controls, region/data-residency review for model deployment SKU, backup/restore tests, disaster recovery, alerts and secret rotation. The infrastructure deploys a single-region baseline with private database networking, not a complete regulated landing zone.
- The application uses an operator-created user/team model; no public signup or UI is included. It provides backend APIs, an interactive local OpenAPI UI, and privileged provisioning CLI. No automatic email delivery is implemented by design.
- Cloud contract payloads use pinned GA API versions. Validate model availability, cloud quotas and live adapter behavior in your own subscription. GitHub Actions provides the build/deployment gate; a live Azure subscription is required to verify service integration.
- PyMuPDF is AGPL/commercial dual-licensed. Review licensing obligations for your intended distribution or commercial deployment; obtain a commercial license or use a compatible licensed PDF parser if necessary.

## Azure reference documentation

- [Entra access tokens and claims](https://learn.microsoft.com/en-us/entra/identity-platform/access-tokens)
- [Azure Search hybrid query](https://learn.microsoft.com/en-us/azure/search/hybrid-search-how-to-query)
- [Azure Search RBAC](https://learn.microsoft.com/en-us/azure/search/search-security-rbac)
- [Document Intelligence REST analyze](https://learn.microsoft.com/en-us/rest/api/aiservices/document-models/analyze-document?view=rest-aiservices-v4.0)
- [Azure OpenAI REST reference](https://learn.microsoft.com/en-us/azure/ai-services/openai/reference)
- [Azure Container Apps jobs](https://learn.microsoft.com/en-us/azure/container-apps/jobs)
- [GitHub Actions Azure OIDC](https://learn.microsoft.com/en-us/azure/developer/github/connect-from-azure-openid-connect)
