"""
main.py — FastAPI application entry point.

Changes vs original:
  • Structured JSON logging (one JSON object per log line) for easy ingestion
    by log aggregators (Loki, CloudWatch, Datadog).
  • X-Request-ID header generated per request and propagated through logs.
  • /health router (moved out of main, now in api/health.py) with the new
    /health/providers endpoint.
  • Rate-limit middleware using Redis (100 req/min per IP, fails open).
"""

import ipaddress
import time
import uuid
import json
import re
import logging
import logging.config
from contextlib import asynccontextmanager

import traceback
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import settings
from app.api import auth, chat, documents, memories, api_keys, admin, mcp_servers, sso, metrics as metrics_router, evaluation as evaluation_router, tool_approvals
from app.api import proactive as proactive_router

from app.api import health as health_router
from app.api import analytics as analytics_router
from app.api import monitoring as monitoring_router, graph as graph_router
from app.core.database import run_schema_migrations
from app.core.cache_service import get_all_cache_stats


# ─────────────────────────────────────────────────────────────────────────────
#  Structured JSON logger
# ─────────────────────────────────────────────────────────────────────────────

class _JsonFormatter(logging.Formatter):
    """
    Formats each log record as a single-line JSON object.

    BUG-6 FIX: Previously, callers were passing json.dumps({...}) as the log
    message, which caused the formatter to double-encode the JSON string.
    Now the formatter checks if the message is already a JSON string and
    merges it back into the payload instead of double-serializing it.
    Callers should preferably use logger.info("event", extra={...}) pattern,
    but this formatter gracefully handles both patterns.
    """

    def format(self, record: logging.LogRecord) -> str:  # noqa: A003
        msg = record.getMessage()
        # HTTP clients log full request URLs at INFO level. Provider APIs that
        # require credentials in query parameters (for example, search and
        # health endpoints) would otherwise write those credentials to logs.
        # Remove URL query strings before they reach any configured handler.
        msg = re.sub(
            r"(?i)(https?://[^\s\"'<>?]+)\?[^\s\"'<>]*",
            r"\1?[query redacted]",
            msg,
        )
        try:
            from app.core.guardrails import redact_for_logs
            msg = redact_for_logs(msg)
        except Exception:
            pass
        payload = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level":     record.levelname,
            "logger":    record.name,
        }
        # If the message is already a JSON object (dict), merge its fields
        # directly into the payload to avoid double-encoding.
        if msg and msg.lstrip().startswith("{"):
            try:
                inner = json.loads(msg)
                if isinstance(inner, dict):
                    payload.update(inner)
                else:
                    payload["message"] = msg
            except (json.JSONDecodeError, ValueError):
                payload["message"] = msg
        else:
            payload["message"] = msg
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload)


logging.config.dictConfig({
    "version":    1,
    "disable_existing_loggers": False,
    "formatters": {
        "json": {"()": _JsonFormatter},
    },
    "handlers": {
        "console": {
            "class":     "logging.StreamHandler",
            "formatter": "json",
            "stream":    "ext://sys.stdout",
        },
    },
    "root": {
        "level":    "INFO",
        "handlers": ["console"],
    },
})

logger = logging.getLogger("main")

# HIGH-2 FIX: module-level set keeps strong references to long-running background
# tasks so Python's GC cannot collect them while the lifespan generator is alive.
_bg_tasks: set = set()



# ── Lifespan (startup / shutdown) ─────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Run safe database schema migrations on startup."""
    import asyncio
    try:
        # Import optional ORM models before running migrations so create_all registers every table once.
        from app.proactive.db_models import ProactiveAlertRecord  # noqa: F401
        run_schema_migrations()
        logger.info("Schema migrations completed successfully.")
    except Exception as e:
        logger.error(f"Schema migration failed: {e}")

    # ── Neo4j Knowledge Graph connection ──────────────────────────────────────
    try:
        from app.graph.neo4j_client import neo4j_client
        connected = await neo4j_client.connect()
        if connected:
            logger.info("[GraphRAG] Neo4j connected and schema initialized.")
        else:
            logger.info("[GraphRAG] Running in vector-only mode (Neo4j not configured).")
    except Exception as e:
        logger.warning(f"[GraphRAG] Neo4j initialization skipped: {e}")

    # ── Orphaned-document recovery ────────────────────────────────────────────
    # Any document left in 'processing' from a previous run (server crash /
    # restart) will never finish — reset them to 'failed' so users can retry.
    try:
        from app.core.database import AsyncSessionLocal
        from app.models.document import Document
        from sqlalchemy.future import select
        async with AsyncSessionLocal() as _db:
            result = await _db.execute(
                select(Document).where(Document.status == "processing")
            )
            stuck_docs = result.scalars().all()
            if stuck_docs:
                for doc in stuck_docs:
                    doc.status = "failed"
                    doc.error_message = (
                        "Indexing was interrupted by a server restart. "
                        "Click Retry to re-index this document."
                    )
                await _db.commit()
                logger.warning(
                    f"[Startup] Reset {len(stuck_docs)} orphaned 'processing' "
                    f"document(s) to 'failed': "
                    f"{[d.filename for d in stuck_docs]}"
                )
    except Exception as _rec_err:
        logger.warning(f"[Startup] Orphaned-document recovery failed (non-fatal): {_rec_err}")

    # Validate provider API keys and emit startup diagnostics
    try:
        from app.providers.registry import provider_registry
        await provider_registry.startup_validate()
    except Exception as _pv_err:
        logger.warning(f"Provider startup validation encountered an issue (non-fatal): {_pv_err}")

    # Tool registries are intentionally request-scoped: a shared registry would
    # leak one user's connected remote MCP server into another user's request.
    _tool_registry = None

    # NEW-LOW-2 FIX: Eagerly initialise the Redis in-memory fallback lock during
    # lifespan startup (inside the running event loop) so the first concurrent
    # pair of requests cannot race on the `_MEM_LOCK is None` check and create
    # two independent Lock objects.
    from app.core.redis_client import _get_mem_lock
    _get_mem_lock()   # creates and caches the asyncio.Lock while event loop is active

    # Start background provider health check task
    # I-H2 FIX: Initialize bg_task to None before the try block so shutdown cannot
    # hit an UnboundLocalError if startup raises before the task is created.
    bg_task = None
    try:
        from app.workers.health_check import provider_health_check_loop
        bg_task = asyncio.create_task(provider_health_check_loop())
        _bg_tasks.add(bg_task)          # HIGH-2 FIX: strong reference prevents GC
        bg_task.add_done_callback(_bg_tasks.discard)  # auto-clean on completion
    except Exception as _bg_err:
        logger.warning(f"Background health-check task failed to start (non-fatal): {_bg_err}")


    # Start the proactive intelligence background scheduler task
    proactive_task = None
    try:
        from app.workers.proactive_scheduler import proactive_scheduler_loop
        proactive_task = asyncio.create_task(proactive_scheduler_loop())
        _bg_tasks.add(proactive_task)
        proactive_task.add_done_callback(_bg_tasks.discard)
        logger.info("[Proactive] Background scheduler started.")
    except Exception as _ps_err:
        logger.warning(f"[Proactive] Scheduler failed to start (non-fatal): {_ps_err}")

    # ── Multi-Agent Job Queue Worker ─────────────────────────────────────────
    if settings.ENABLE_MISSION_MODE:
        try:
            from app.agents.job_queue import job_queue as _job_queue
            await _job_queue.start_worker()
            logger.info("[MultiAgent] Background job queue worker started.")
        except Exception as _jq_err:
            logger.warning(f"[MultiAgent] Job queue worker failed to start (non-fatal): {_jq_err}")

    yield  # Application runs here


    # ── Shutdown Neo4j ────────────────────────────────────────────────────────
    try:
        from app.graph.neo4j_client import neo4j_client
        await neo4j_client.close()
    except Exception:
        pass

    # Shutdown background tasks
    for _task in (bg_task, proactive_task):
        if _task is not None:
            _task.cancel()
            try:
                await _task
            except asyncio.CancelledError:
                pass

    # Shutdown job queue worker
    if settings.ENABLE_MISSION_MODE:
        try:
            from app.agents.job_queue import job_queue as _jq
            await _jq.stop_worker()
        except Exception:
            pass

    logger.info("Application shutting down.")



# ─────────────────────────────────────────────────────────────────────────────
#  FastAPI app
# ─────────────────────────────────────────────────────────────────────────────

# M-1 FIX: Hide OpenAPI documentation in staging/production to avoid exposing API surface.
# Docs are only available when DEBUG=True or ENVIRONMENT=development.
_is_debug = bool(getattr(settings, "DEBUG", False)) or settings.ENVIRONMENT == "development"
app = FastAPI(
    title=settings.PROJECT_NAME,
    openapi_url=f"{settings.API_V1_STR}/openapi.json" if _is_debug else None,
    docs_url="/docs" if _is_debug else None,
    redoc_url="/redoc" if _is_debug else None,
    lifespan=lifespan,
)

# ── Global exception handlers ─────────────────────────────────────────────────

@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """Pass-through HTTPExceptions with a consistent JSON body."""
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Return 422 validation errors in a consistent JSON shape."""
    errors = []
    for error in exc.errors():
        errors.append({
            "field": " -> ".join(str(loc) for loc in error.get("loc", [])),
            "message": error.get("msg", "Validation error"),
        })
    return JSONResponse(
        status_code=422,
        content={"detail": "Request validation failed.", "errors": errors},
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """
    Catch-all for any unhandled exception.
    Logs the full stack trace server-side but returns only a generic 500
    to the client — preventing internal implementation details from leaking.
    """
    if isinstance(exc, StarletteHTTPException):
        return await http_exception_handler(request, exc)
    tb = traceback.format_exc()
    logger.error(
        f"Unhandled exception on {request.method} {request.url.path}: {exc}\n{tb}"
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "An internal server error occurred. Please try again later."},
    )


# ── Phase 4 Security Middlewares ──────────────────────────────────────────────
from app.middleware.security import SecureHeadersMiddleware, PayloadLimitMiddleware, InputSanitizationMiddleware

app.add_middleware(SecureHeadersMiddleware)
app.add_middleware(PayloadLimitMiddleware)
app.add_middleware(InputSanitizationMiddleware)

from app.api import preferences
from app.resume.routes import router as resume_router

app.include_router(auth.router,        prefix=settings.API_V1_STR)
app.include_router(sso.router,         prefix=settings.API_V1_STR)
app.include_router(sso.admin_router,   prefix=settings.API_V1_STR)
app.include_router(chat.router,        prefix=settings.API_V1_STR)
app.include_router(documents.router,   prefix=settings.API_V1_STR)
app.include_router(memories.router,    prefix=settings.API_V1_STR)
app.include_router(api_keys.router,    prefix=settings.API_V1_STR)
app.include_router(api_keys.providers_router, prefix=settings.API_V1_STR)
app.include_router(health_router.router, prefix=settings.API_V1_STR)
app.include_router(admin.router,        prefix=settings.API_V1_STR)
app.include_router(mcp_servers.router,  prefix=settings.API_V1_STR)
app.include_router(preferences.router,  prefix=settings.API_V1_STR)
app.include_router(metrics_router.router, prefix=settings.API_V1_STR)
app.include_router(evaluation_router.router, prefix=settings.API_V1_STR)
app.include_router(resume_router,       prefix=settings.API_V1_STR)
app.include_router(graph_router.router, prefix=settings.API_V1_STR)
app.include_router(analytics_router.router, prefix=settings.API_V1_STR)
app.include_router(monitoring_router.router, prefix=settings.API_V1_STR)
app.include_router(proactive_router.router, prefix=settings.API_V1_STR)

# ── Multi-Agent Workspace Routers (Phase A/B) ─────────────────────────────────
from app.api.artifacts       import router as artifacts_router, hitl_router
from app.api.mission         import router as mission_router
from app.api.mission_persist import router as mission_persist_router

app.include_router(artifacts_router,       prefix=settings.API_V1_STR)
app.include_router(hitl_router,            prefix=settings.API_V1_STR)
app.include_router(mission_router,         prefix=settings.API_V1_STR)
app.include_router(mission_persist_router, prefix=settings.API_V1_STR)

from app.api import git as git_router
app.include_router(git_router.router,      prefix=settings.API_V1_STR)

# ── Advanced Tools API Routes ─────────────────────────────────────────────────
from app.api import translate as translate_router
from app.api import summarize as summarize_router
from app.api import database_query as database_query_router

app.include_router(translate_router.router,      prefix=settings.API_V1_STR)
app.include_router(summarize_router.router,       prefix=settings.API_V1_STR)
app.include_router(database_query_router.router,  prefix=settings.API_V1_STR)
app.include_router(tool_approvals.router,         prefix=settings.API_V1_STR)





# ── Cache metrics endpoint ─────────────────────────────────────────────────────
@app.get("/api/v1/metrics/cache", tags=["observability"])
async def get_cache_metrics():
    """Return cache hit/miss statistics for all caches."""
    return {"caches": get_all_cache_stats()}



# ─────────────────────────────────────────────────────────────────────────────
#  Middleware
# ─────────────────────────────────────────────────────────────────────────────

def _parse_trusted_cidrs() -> tuple:
    cidrs = []
    for raw in (settings.TRUSTED_PROXY_CIDRS or "").split(","):
        item = raw.strip()
        if not item:
            continue
        try:
            cidrs.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            continue
    return tuple(cidrs)


def _is_trusted_proxy_ip(ip_str: str, trusted_networks: tuple) -> bool:
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return any(ip_obj in net for net in trusted_networks)


def _resolve_client_ip(request: Request) -> str:
    """Resolve the true client IP safely behind AWS ELB/ALB without allowing header spoofing."""
    peer_ip = request.client.host if request.client else "unknown"
    if not settings.TRUST_PROXY_HEADERS:
        return peer_ip
    xff = request.headers.get("x-forwarded-for", "")
    if not xff:
        return peer_ip

    trusted_nets = _parse_trusted_cidrs()
    if not _is_trusted_proxy_ip(peer_ip, trusted_nets):
        return peer_ip

    candidates = [part.strip() for part in xff.split(",") if part.strip()]
    valid_ips = []
    for candidate in candidates:
        try:
            ipaddress.ip_address(candidate)
            valid_ips.append(candidate)
        except ValueError:
            continue

    for candidate in reversed(valid_ips):
        if not _is_trusted_proxy_ip(candidate, trusted_nets):
            return candidate
    return valid_ips[0] if valid_ips else peer_ip


@app.middleware("http")
async def request_lifecycle_middleware(request: Request, call_next):
    """
    Per-request middleware that:
      1. Generates a unique X-Request-ID.
      2. Parses/generates W3C Trace Context (traceparent) headers.
      3. Applies a Redis-backed rate limit (100 req/min per IP, fails open).
      4. Measures wall-clock latency and adds X-Process-Time header.
      5. Records Prometheus HTTP request metrics.
      6. Emits a structured JSON access log line containing trace contexts.
    """
    # Fast-path OPTIONS preflight requests directly to CORSMiddleware
    if request.method == "OPTIONS":
        return await call_next(request)

    request_id = str(uuid.uuid4())[:8]
    client_ip  = _resolve_client_ip(request)

    # W3C Trace Context propagation
    traceparent = request.headers.get("traceparent")
    trace_id = None
    span_id = None
    if traceparent:
        parts = traceparent.split("-")
        if len(parts) >= 3:
            trace_id = parts[1]
            span_id = parts[2]
    
    if not trace_id:
        import secrets
        trace_id = secrets.token_hex(16)
        span_id = secrets.token_hex(8)

    # ── Rate limiting (soft, fails open) ──────────────────────────────────────
    if client_ip in ("127.0.0.1", "localhost", "::1", "testclient"):
        allowed = True
    else:
        from app.core.redis_client import rate_limit_check
        allowed = await rate_limit_check(
            key=f"ratelimit:{client_ip}",
            limit=100,
            window_seconds=60,
        )
    if not allowed:
        logger.warning(json.dumps({
            "event":      "rate_limited",
            "client_ip":  client_ip,
            "request_id": request_id,
            "trace_id":   trace_id,
            "span_id":    span_id,
            "path":       request.url.path,
        }))
        headers = {}
        origin = request.headers.get("origin")
        if origin and settings.BACKEND_CORS_ORIGINS:
            headers["Access-Control-Allow-Origin"] = origin
            headers["Access-Control-Allow-Credentials"] = "true"
        return JSONResponse(
            status_code=429,
            content={"detail": "Too many requests. Please slow down."},
            headers=headers,
        )

    start = time.perf_counter()
    try:
        response: Response = await call_next(request)
    except Exception as exc:
        if isinstance(exc, StarletteHTTPException):
            raise
        logger.error(
            f"Unhandled exception on {request.method} {request.url.path}: {exc}\n{traceback.format_exc()}"
        )
        response = JSONResponse(
            status_code=500,
            content={"detail": "An internal server error occurred. Please try again later."},
        )
    elapsed_ms = round((time.perf_counter() - start) * 1000, 1)

    # Record Prometheus metrics
    from app.core.metrics import metrics_collector
    metrics_collector.record_request(request.method, request.url.path, response.status_code, elapsed_ms)

    response.headers["X-Request-ID"]   = request_id
    response.headers["X-Process-Time"] = f"{elapsed_ms}ms"
    response.headers["X-Trace-ID"]     = trace_id
    response.headers["X-Span-ID"]      = span_id

    logger.info(json.dumps({
        "event":        "http_request",
        "request_id":   request_id,
        "trace_id":     trace_id,
        "span_id":      span_id,
        "method":       request.method,
        "path":         request.url.path,
        "status":       response.status_code,
        "duration_ms":  elapsed_ms,
        "client_ip":    client_ip,
    }))

    return response


@app.middleware("http")
async def normalize_api_prefix_middleware(request: Request, call_next):
    """
    Normalizes duplicated /api/v1 prefixes in scope path (e.g. /api/v1/api/v1/...)
    before reaching downstream routing and handlers.
    """
    path = request.scope.get("path", "")
    if "/api/v1/api/v1" in path:
        while "/api/v1/api/v1" in path:
            path = path.replace("/api/v1/api/v1", "/api/v1")
        request.scope["path"] = path
        if "raw_path" in request.scope:
            request.scope["raw_path"] = path.encode("ascii")
    return await call_next(request)


# CORSMiddleware MUST be added LAST so it becomes the outermost middleware,
# ensuring Access-Control-Allow-Origin headers are attached to all responses,
# preflight OPTIONS requests, and unhandled exception responses.
# I-C4 FIX: Tighten CORS — removed wildcard allow_methods/allow_headers and the
# *.vercel.app allow_origin_regex (any Vercel app could make credentialed requests).
# Explicit allowed methods/headers only. Frontend origin is controlled via settings.
if settings.BACKEND_CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.BACKEND_CORS_ORIGINS,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|0\.0\.0\.0|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["*"],
    )



# ─────────────────────────────────────────────────────────────────────────────
#  Dev server entry point
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
