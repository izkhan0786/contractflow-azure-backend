# Validation record

The repository was validated with Python 3.12, the included UV dependency lock, PostgreSQL 17.12, Tesseract English OCR, and Bicep CLI 0.38.5.

| Check | Result |
| --- | --- |
| Dependency resolution and installation | Passed |
| Ruff lint | Passed |
| Ruff format check | Passed |
| Python bytecode compilation | Passed |
| Python source comment token scan | Passed, no code comments |
| PostgreSQL clean upgrade to migration head | Passed |
| Alembic schema drift check | Passed, no new upgrade operations |
| Alembic downgrade to base and re-upgrade | Passed |
| Pytest suite | 27 passed, 0 skipped |
| PDF OCR on an image-only document | Passed |
| Local API upload, retrieval, drafting, review, and audit | Passed |
| Cross-team resource and retrieval access tests | Passed |
| Expired ingestion lease and stale-worker protection | Passed |
| Azure Search, Azure OpenAI, Document Intelligence, and Entra JWT contract tests | Passed with simulated HTTP responses and generated signing keys |
| Bicep foundation and application compilation | Passed, no diagnostics |
| Bash deploy-script syntax | Passed |
| Compose and GitHub workflow YAML parsing | Passed |

The Docker daemon and an authenticated Azure subscription were not available in the validation environment. The Docker image build, hosted GitHub Actions execution, Azure resource deployment, live Graph permissions and live AI provider calls therefore remain to be executed in the target environment. The CI workflow includes Docker build and Bicep compilation. Read the production rollout boundaries in README.md before handling real contract data.

## Virtual-environment update

The pinned requirements export was installed using pip's hash verification in a fresh, standard Python 3.12.16 virtual environment with include-system-site-packages=false. No project dependency was installed into system Python. All installed Python distributions were confirmed to reside inside that virtual environment, and pip check reported no broken requirements.

The requirements export exactly matches uv.lock. Ruff lint, formatting, bytecode compilation, a fresh PostgreSQL migration, schema drift checks and all 27 tests passed in the new isolated environment. The Docker builder's two locked UV sync commands were also verified in a separate, explicitly created runtime-only venv, including the installed review-admin entry point. The updated CI workflow and Compose YAML parsed successfully.

Windows and macOS activation commands are documented, but actual installation and execution were verified on Linux only. The Docker image and hosted GitHub Actions workflow still require execution in their target environments.

## Dependency audit update

A direct-import and installed-distribution metadata audit inspected app, migrations, scripts and tests. All 33 third-party import paths mapped to explicit direct package declarations. A transitive closure check starting from the runtime dependencies plus development extras (including declared dependency extras and platform markers) found no unresolved or unreachable entries in the pinned list: 60 applicable packages on Linux/macOS and 61 on Windows. The Windows-only colorama dependency is required by pytest. The Windows and macOS closure checks modeled platform markers; actual pip installation was tested on Linux.

The audit uncovered the missing Azure Core aio extra, which is required when constructing the real asynchronous Azure Blob and Key Vault SDK clients. The manifest now includes aiohttp and its seven required supporting distributions. Removed five optional Uvicorn standard-extra dependencies not needed by this HTTP-only backend: httptools, uvloop, watchfiles, websockets and PyYAML. Uvicorn uses asyncio and h11 instead. No retained package version changed. Starlette, Azure Core and cryptography are explicitly declared in pyproject.toml where used.

The exact single-command installation process, python -m pip install -r requirements.txt, succeeded in a clean Python 3.12 venv. Every applicable distribution matched its pin, and pip check reported no broken requirements. An added regression test constructed and opened real asynchronous Azure Blob and Key Vault SDK clients without making external service calls. All 28 tests passed, including the PostgreSQL integration suite, and the actual Uvicorn server returned successful liveness and database readiness checks. Ruff lint, formatting, Python compilation, migrations and schema drift checks passed. Live Azure deployment and Windows/macOS execution remain unverified.

The runtime-only locked UV installation used by the Docker builder also passed its import and Azure SDK transport smoke checks, with development tools and the five removed extras absent.

## Senior architecture and integrity update

The latest revision was tested using the previously verified isolated Python 3.12 virtual environment and the unchanged, hash-pinned requirements.txt. No new Python dependency was introduced. The database was a disposable local PostgreSQL 17 instance; real Azure HTTP calls were replaced with contract-test transports.

| Check | Latest result |
| --- | --- |
| Pinned requirements unchanged; pip check | Passed |
| Ruff lint and formatting; bytecode compilation | Passed |
| Python source comment-token audit | Passed, 46 Python files, zero comments |
| Upgrade from previous migration revision; schema drift | Passed |
| Complete downgrade to base, clean re-upgrade and schema drift | Passed |
| Full unit, provider contract and PostgreSQL integration suite | **35 passed, 0 skipped** |
| Duplicate document compensation and verified download | Passed |
| Permission revocation during blob download | Passed; 403, no successful download audit |
| Concurrent admin revocations | Passed; one remaining admin |
| Concurrent draft review | Passed; one terminal decision, other request 409 |
| Completed draft immutability and source-free approval prohibition | Passed in API and database tests |
| Search poisoning / cross-team candidate filtering | Passed; canonical evidence only |
| Lease expiry and attempt-specific index fencing | Passed |
| Fabricated citation, fabricated quote, unsupported number and injection | Passed; fail closed |
| Cited weak result and non-extractive paraphrase | Passed; low confidence flagged |
| Native independent worker startup and graceful SIGTERM shutdown | Passed |
| Updated Bicep foundation and API/worker/migration templates | Compiled successfully with no diagnostics |
| Updated Compose/CI YAML and deployment script | YAML parsed; Bash syntax passed |

The README documents ten architecture decisions, the implemented trust boundaries, trade-offs, failure recovery, capacity assumptions, security gates and interview verification map. Tests do not establish contractual accuracy, achieved SLOs, Azure service availability, regulatory compliance or adversarial prompt-injection resistance. Docker image build and Compose execution, actual GitHub Actions and live Azure/Graph/provider integrations still require validation in their target environments. Windows/macOS execution has not been tested.

## Enterprise client scope clarification

The project has been aligned explicitly to the senior Azure backend role for enterprise document review. The README maps each job requirement to implemented modules and provides incident triage and recovery procedures for authentication, document ingestion, RAG, review, audit and deployment. No unrelated product features or domain-specific automation were added. This change is documentation-only; the tested application, migrations, infrastructure and dependency lock are unchanged. Both read-only SQL diagnostic blocks were executed successfully against the migrated local PostgreSQL database. A complete migration downgrade/re-upgrade, schema drift check and full test suite were repeated: 35 passed, 0 skipped. Live production support procedures remain guidance until exercised in a target Azure subscription.
