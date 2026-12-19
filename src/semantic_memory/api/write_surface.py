"""HTTP governed-write gate for the Option B clean-break surface."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from semantic_memory.config import Settings, get_settings
from semantic_memory.schemas.errors import ErrorEnvelope

# Independent MutationRunner governed HTTP writes. Learning and TimeEvent
# routes stay open: those domains already execute through prepare/commit.
GOVERNED_HTTP_WRITE_PATHS: frozenset[str] = frozenset(
    {
        "/v1/entities",
        "/v1/entities/merge",
        "/v1/entities/aliases",
        "/v1/statements",
        "/v1/statements/supersede",
        "/v1/statements/correct",
        "/v1/statements/retract",
        "/v1/statements/answer-identity-clarification",
        "/v1/memory-quality/repair-supersession",
        "/v1/batches/assert",
        "/v1/sources/ensure",
        "/v1/sources/content",
        "/v1/evidence",
        "/v1/proposals/apply",
    }
)


class HttpGovernedWriteGateMiddleware(BaseHTTPMiddleware):
    """Refuse legacy governed HTTP writes when HTTP_WRITE_SURFACE=option_b."""

    def __init__(self, app: object, settings: Settings | None = None) -> None:
        super().__init__(app)  # type: ignore[arg-type]
        self._settings = settings

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        settings = self._settings or get_settings()
        if settings.http_write_surface != "option_b":
            return await call_next(request)
        if request.method.upper() != "POST":
            return await call_next(request)
        path = request.url.path.rstrip("/") or "/"
        if path not in GOVERNED_HTTP_WRITE_PATHS:
            return await call_next(request)
        body = ErrorEnvelope(
            error_code="LEGACY_WRITE_DISABLED",
            message=(
                "Governed HTTP writes are disabled on the Option B surface. "
                "Use POST /v1/execution-plans/prepare, "
                "POST /v1/execution-plans/commit, and "
                "POST /v1/execution-plans/discard."
            ),
            details={
                "path": path,
                "prepare": "/v1/execution-plans/prepare",
                "commit": "/v1/execution-plans/commit",
                "discard": "/v1/execution-plans/discard",
            },
            retryable=False,
        )
        return JSONResponse(status_code=409, content=body.model_dump(mode="json"))
