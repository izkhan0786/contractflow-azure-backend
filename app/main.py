import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app.api.routers import router
from app.core.config import get_settings
from app.core.container import build_container
from app.core.errors import AppError
from app.core.middleware import SecurityMiddleware


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    services = await build_container(get_settings())
    app.state.container = services
    worker = (
        asyncio.create_task(services.ingestion.run())
        if services.settings.worker_enabled
        else None
    )
    try:
        yield
    finally:
        if worker is not None:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
        await services.close()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Document Review Platform",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/docs" if settings.mode == "local" else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.mode == "local" else None,
    )

    @app.exception_handler(AppError)
    async def application_error(request: Request, exc: AppError) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else {}
        if exc.status == 429:
            headers["Retry-After"] = "60"
        return JSONResponse(
            {"code": exc.code, "message": exc.message}, exc.status, headers=headers
        )

    @app.exception_handler(RequestValidationError)
    async def invalid_request(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            {
                "code": "validation",
                "message": "Request validation failed",
                "fields": [".".join(map(str, error["loc"])) for error in exc.errors()],
            },
            422,
        )

    app.include_router(router)
    if settings.mode == "local":
        web = Path(__file__).resolve().parent / "web"

        @app.get("/", include_in_schema=False)
        @app.get("/ui", include_in_schema=False)
        async def demo_ui() -> FileResponse:
            return FileResponse(web / "index.html")

        @app.get("/ui/app.js", include_in_schema=False)
        async def demo_script() -> FileResponse:
            return FileResponse(web / "app.js", media_type="text/javascript")

        @app.get("/ui/styles.css", include_in_schema=False)
        async def demo_styles() -> FileResponse:
            return FileResponse(web / "styles.css", media_type="text/css")

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["GET", "POST", "PUT", "DELETE"],
            allow_headers=["Authorization", "Content-Type"],
            expose_headers=["X-Request-ID"],
        )
    app.add_middleware(SecurityMiddleware)
    return app
