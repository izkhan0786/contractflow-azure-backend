import os
import secrets
from pathlib import Path


def main() -> None:
    password = secrets.token_hex(24)
    jwt = secrets.token_urlsafe(48)
    values = {
        "MODE": "local",
        "POSTGRES_DB": "review",
        "POSTGRES_USER": "review",
        "POSTGRES_PASSWORD": password,
        "DATABASE_URL": f"postgresql+asyncpg://review:{password}@postgres:5432/review",
        "JWT_SECRET": jwt,
        "STORAGE_PATH": "/data/blobs",
        "MAX_UPLOAD_BYTES": "20971520",
        "WORKER_ENABLED": "true",
        "CORS_ORIGINS": "[]",
        "GRAPH_ENABLED": "false",
        "GRAPH_SOURCES": "{}",
    }
    path = Path(".env")
    if path.exists():
        raise SystemExit(".env already exists; refusing to overwrite")
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
    ) as file:
        file.writelines(f"{key}={value}\n" for key, value in values.items())
    print("Created .env with random local credentials")


if __name__ == "__main__":
    main()
