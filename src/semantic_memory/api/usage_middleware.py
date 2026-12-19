"""Best-effort HTTP usage telemetry. Failures never block knowledge operations."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from semantic_memory.config import get_settings
from semantic_memory.services.statistics.usage import (
    classify_http_operation,
    correlation_from_http_body,
    explicit_entity_id_from_http,
    http_operation_name,
    record_consumer_request,
    summarize_payload,
)

logger = logging.getLogger(__name__)
_SKIP_PREFIXES = ("/health", "/docs", "/openapi.json", "/redoc")


class UsageTrackingMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        if path.startswith(_SKIP_PREFIXES):
            return await call_next(request)
        started = time.perf_counter()
        request_body = b""
        try:
            request_body = await request.body()
        except Exception:
            request_body = b""
        response = await call_next(request)
        chunks: list[bytes] = []
        async for chunk in response.body_iterator:
            chunks.append(chunk)
        body = b"".join(chunks)
        duration_ms = (time.perf_counter() - started) * 1000
        rebuilt = Response(
            content=body,
            status_code=response.status_code,
            headers=dict(response.headers),
            media_type=response.media_type,
        )
        try:
            payload = None
            if body and "application/json" in response.headers.get("content-type", ""):
                try:
                    payload = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    payload = None
            entity_count, statement_count, empty = summarize_payload(payload)
            outcome = "success"
            if response.status_code >= 500:
                outcome = "error"
            elif response.status_code >= 400:
                outcome = "rejected"
            request_id, trace_id, idempotency_key = correlation_from_http_body(
                request_body,
                request.headers.get("content-type", ""),
            )
            record_consumer_request(
                interface="http",
                operation_name=http_operation_name(request.method, path),
                actor_key=None,
                consumer_key="http-api",
                access_class=classify_http_operation(request.method, path),
                outcome=outcome,
                duration_ms=duration_ms,
                returned_entity_count=entity_count,
                returned_statement_count=statement_count,
                empty_result=empty,
                explicit_entity_id=explicit_entity_id_from_http(request.method, path),
                request_id=request_id,
                trace_id=trace_id,
                idempotency_key=idempotency_key,
                settings=get_settings(),
            )
        except Exception:
            logger.warning("HTTP usage telemetry failed", exc_info=True)
        return rebuilt
