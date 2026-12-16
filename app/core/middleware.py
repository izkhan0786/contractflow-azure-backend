import logging
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import AppError
from app.repositories.repository import Repository

logger = logging.getLogger(__name__)


class SecurityMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        services = scope["app"].state.container
        state = scope.setdefault("state", {})
        request_id = str(uuid4())
        state["request_id"] = request_id
        status = 500
        started = False
        seen = 0
        content_types = [
            value.lower() for key, value in scope["headers"] if key == b"content-type"
        ]
        multipart = any(
            value.startswith(b"multipart/form-data") for value in content_types
        )
        maximum = services.settings.max_upload_bytes + 65536 if multipart else 65536
        path = scope["path"]

        async def limited_receive() -> Message:
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > maximum:
                raise AppError(413, "body_size", "Request body exceeds limit")
            return message

        async def secure_send(message: Message) -> None:
            nonlocal status, started
            if message["type"] == "http.response.start":
                status = message["status"]
                started = True
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "no-referrer"
                headers["Cache-Control"] = "no-store"
                headers["Permissions-Policy"] = (
                    "camera=(), microphone=(), geolocation=()"
                )
                if services.settings.mode == "azure":
                    headers["Strict-Transport-Security"] = "max-age=31536000"
            await send(message)

        try:
            if path not in {"/health/live", "/health/ready"}:
                ip = scope.get("client")
                host = ip[0] if ip else "unknown"
                await services.limiter.check(
                    f"ip:{host}", services.settings.rate_limit_per_minute * 10
                )
            lengths = [
                value for key, value in scope["headers"] if key == b"content-length"
            ]
            if lengths and (
                len(lengths) != 1
                or not lengths[0].isdigit()
                or int(lengths[0]) > maximum
            ):
                raise AppError(413, "body_size", "Request body exceeds limit")
            await self.app(scope, limited_receive, secure_send)
        except AppError as exc:
            if started:
                raise
            response = JSONResponse(
                {"code": exc.code, "message": exc.message},
                status_code=exc.status,
                headers={"Retry-After": "60"} if exc.status == 429 else {},
            )
            await response(scope, receive, secure_send)
        except Exception as exc:
            logger.error(
                "Request failed: %s, request=%s", type(exc).__name__, request_id
            )
            if started:
                raise
            response = JSONResponse(
                {"code": "internal_error", "message": "Request could not be completed"},
                status_code=500,
            )
            await response(scope, receive, secure_send)
        finally:
            if path not in {"/health/live", "/health/ready"}:
                try:
                    route = scope.get("route")
                    async with services.db.transaction() as session:
                        Repository(session).audit(
                            "http.request",
                            state.get("actor_id"),
                            state.get("team_id"),
                            details={
                                "method": scope["method"],
                                "route": getattr(route, "path", "unmatched"),
                                "status": status,
                            },
                            request_id=request_id,
                        )
                except Exception as exc:
                    logger.error(
                        "Audit persistence failed: %s request=%s",
                        type(exc).__name__,
                        request_id,
                    )
