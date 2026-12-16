from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    mode: Literal["local", "azure"] = "local"
    database_url: SecretStr | None = None
    database_secret_name: str = "database-url"
    key_vault_url: str = ""
    managed_identity_client_id: str = ""
    jwt_secret: SecretStr | None = None
    entra_tenant_id: str = ""
    entra_audience: str = ""
    entra_scope: str = "access_as_user"
    storage_path: Path = Path("./data/blobs")
    storage_account_url: str = ""
    storage_container: str = "documents"
    openai_endpoint: str = ""
    chat_deployment: str = "gpt-4o-mini"
    embedding_deployment: str = "text-embedding-3-small"
    embedding_dimensions: int = Field(default=1536, ge=32, le=3072)
    search_endpoint: str = ""
    search_index: str = "document-chunks"
    document_intelligence_endpoint: str = ""
    graph_enabled: bool = False
    graph_sources: dict[str, list[str]] = Field(default_factory=dict)
    max_upload_bytes: int = Field(default=20 * 1024 * 1024, ge=1024, le=50_000_000)
    max_pages: int = Field(default=200, ge=1, le=500)
    max_chunks: int = Field(default=1000, ge=1, le=5000)
    rate_limit_per_minute: int = Field(default=120, ge=1)
    team_ai_limit: int = Field(default=30, ge=1)
    team_upload_limit: int = Field(default=20, ge=1)
    draft_timeout_seconds: int = Field(default=90, ge=5, le=180)
    db_pool_size: int = Field(default=5, ge=1, le=20)
    db_max_overflow: int = Field(default=5, ge=0, le=20)
    login_limit_per_minute: int = Field(default=10, ge=1)
    worker_interval: float = Field(default=2.0, ge=0.1)
    worker_enabled: bool = True
    ingestion_timeout_seconds: int = Field(default=600, ge=30, le=1800)
    max_ingestion_attempts: int = Field(default=3, ge=1, le=10)
    token_minutes: int = Field(default=30, ge=5, le=60)
    cors_origins: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_configuration(self) -> "Settings":
        if self.mode == "local":
            if self.database_url is None or self.jwt_secret is None:
                raise ValueError("Local mode needs DATABASE_URL and JWT_SECRET")
            if len(self.jwt_secret.get_secret_value()) < 32:
                raise ValueError("JWT_SECRET must contain at least 32 characters")
        else:
            required = [
                self.key_vault_url,
                self.managed_identity_client_id,
                self.entra_tenant_id,
                self.entra_audience,
                self.storage_account_url,
                self.openai_endpoint,
                self.search_endpoint,
                self.document_intelligence_endpoint,
            ]
            if not all(required):
                raise ValueError("Azure provider configuration is incomplete")
            for value in (
                self.key_vault_url,
                self.storage_account_url,
                self.openai_endpoint,
                self.search_endpoint,
                self.document_intelligence_endpoint,
            ):
                parsed = urlparse(value)
                if parsed.scheme != "https" or not parsed.hostname:
                    raise ValueError("Azure endpoints must use HTTPS")
            if "*" in self.cors_origins:
                raise ValueError("Wildcard CORS is not allowed")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
