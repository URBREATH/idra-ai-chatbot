import asyncio
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import FileResponse
from pydantic_settings import BaseSettings
from pydantic import BaseModel
from dotenv import load_dotenv
from datetime import datetime, timedelta, timezone
import logging
import structlog

import httpx
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from starlette.middleware.cors import CORSMiddleware
from app.mongodb.client import get_database
from app.chat.dto.models import ChatRequest, ChatResponse, SourceReference
from app.observability import otel

load_dotenv()

structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        otel.trace_context_processor,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.JSONRenderer(),
    ],
    wrapper_class=structlog.stdlib.BoundLogger,
    context_class=dict,
    logger_factory=structlog.stdlib.LoggerFactory(),
)
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper())
logger = structlog.get_logger(__name__)

class Settings(BaseSettings):
    port: int = int(os.getenv("PORT", 3000))
    mongo_uri: str = os.getenv("MONGODB_URI", "mongodb://localhost:27017")
    chroma_host: str = os.getenv("CHROMA_HOST", "localhost")
    chroma_port: int = int(os.getenv("CHROMA_PORT", 8000))
    ollama_host: str = os.getenv("OLLAMA_HOST", "localhost")
    ollama_port: int = int(os.getenv("OLLAMA_PORT", 11434))
    jwt_secret: str = os.getenv("JWT_SECRET", "change-me")
    default_tenant_id: str = os.getenv("DEFAULT_TENANT_ID", "default-tenant")

settings = Settings()

from .ingestion.service import get_ingestion_status, ingest_tenant
from .ingestion.jobs import enqueue_ingestion_job, has_active_job
from .ingestion.sources import uses_mysql
from .auth import UserContext, get_current_user, require_admin_user, validate_auth_configuration
from .chat.controllers.chat_controller import router as chat_router
from .conversation import repositories as conversation_repositories
from .observability import tracing

@asynccontextmanager
async def lifespan(_: FastAPI):
    # Fail fast if a production-only auth mode is not configured.
    validate_auth_configuration()
    validate_cors_configuration()

    # Bootstrap traces/metrics/logs before any request is served.
    otel.setup()
    otel.instrument_libraries()
    logger.info("observability_ready", otel_enabled=otel.enabled(),
                traces_enabled=otel.tracing_enabled(),
                langfuse_enabled=tracing.enabled())

    # Initialize MongoDB indexes during application startup.
    logger.info("Initializing conversation history indexes...")
    await conversation_repositories.initialize_conversation_indexes()
    logger.info("Conversation indexes initialized successfully")

    # TTL index for chat_feedback collection (90-day retention, GDPR).
    try:
        db = get_database()
        await db["chat_feedback"].create_index("expiresAt", expireAfterSeconds=0)
        logger.info("chat_feedback TTL index initialized")
    except Exception as exc:
        logger.warning("chat_feedback index init failed", error=str(exc))

    # Optional preload of the CPU-bound cross-encoder, so the first query does
    # not pay the model-loading cost. Enable with RERANKER_PRELOAD=true.
    if os.getenv("RERANKER_PRELOAD", "false").strip().lower() in ("1", "true", "yes", "on"):
        try:
            from .common.utils.reranker_encoder import preload_cross_encoder

            loaded = await asyncio.to_thread(preload_cross_encoder)
            logger.info("reranker_preloaded", loaded=loaded)
        except Exception as exc:
            logger.warning("reranker_preload_failed", error=str(exc))

    yield

    # Close the shared HTTP connection pool.
    try:
        from .ollama.client import close_http_client

        await close_http_client()
    except Exception as exc:
        logger.warning("http_client_close_failed", error=str(exc))

    # Export the spans still buffered before the process exits.
    tracing.shutdown()


app = FastAPI(
    title="European Metadata RAG Platform",
    version="1.0.0",
    lifespan=lifespan,
)

def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _cors_config() -> tuple[list[str], bool]:
    """Parse CORS settings. An empty list means same-origin only."""
    raw = os.getenv("CORS_ORIGINS", "")
    origins = [origin.strip().rstrip("/") for origin in raw.split(",") if origin.strip()]
    credentials = _env_bool("CORS_ALLOW_CREDENTIALS", True)
    return origins, credentials


def validate_cors_configuration() -> None:
    """Reject the insecure ``*`` + credentials combination at startup."""
    origins, credentials = _cors_config()
    if "*" in origins and credentials:
        raise RuntimeError(
            "CORS_ORIGINS='*' cannot be combined with CORS_ALLOW_CREDENTIALS=true. "
            "List the allowed origins explicitly or disable credentials."
        )
    if not origins:
        logger.warning(
            "CORS_ORIGINS is empty: cross-origin browser requests will be rejected "
            "(same-origin only). Set the portal domains in production."
        )


allow_origins, allow_credentials = _cors_config()

app.add_middleware(
    CORSMiddleware,
    allow_origins=allow_origins,
    allow_credentials=allow_credentials,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Tenant-Id", "X-Requested-With"],
)


@app.middleware("http")
async def otel_http_middleware(request: Request, call_next):
    """OTel SERVER span + W3C trace context propagation for every request."""
    otel.setup()
    if not otel.tracing_enabled():
        return await call_next(request)

    excluded = {p.strip() for p in os.getenv("OTEL_HTTP_EXCLUDE_PATHS", "").split(",") if p.strip()}
    if request.url.path in excluded:
        return await call_next(request)

    from opentelemetry import trace as otel_trace
    from opentelemetry.trace import SpanKind

    parent_context = otel.extract_context(request.headers)
    attributes = {
        "http.request.method": request.method,
        "url.path": request.url.path,
        "url.scheme": request.url.scheme,
        "server.address": request.url.hostname,
        "server.port": request.url.port,
        "user_agent.original": request.headers.get("user-agent"),
        "client.address": request.client.host if request.client else None,
    }
    tracer = otel_trace.get_tracer("idra.http", otel.service_version())
    with tracer.start_as_current_span(
        f"HTTP {request.method}", context=parent_context, kind=SpanKind.SERVER,
        attributes={k: v for k, v in attributes.items() if v is not None},
    ) as span:
        status_code = 500
        started = time.perf_counter()
        try:
            response = await call_next(request)
            status_code = response.status_code
            route = request.scope.get("route")
            otel.set_attributes(span, {"http.route": getattr(route, "path", request.url.path)})
            otel.set_http_status(span, status_code)
            for key, value in otel.trace_headers().items():
                response.headers[key] = value
            return response
        except Exception as exc:
            otel.record_exception(span, exc)
            raise
        finally:
            route = request.scope.get("route")
            otel.record_http_request(
                request.method, getattr(route, "path", request.url.path),
                status_code, time.perf_counter() - started,
            )


app.include_router(chat_router)

_FRONTEND_PATH = Path(__file__).parent / "static" / "index.html"


@app.get("/", include_in_schema=False)
async def frontend():
    return FileResponse(_FRONTEND_PATH)

# ---------------------------------------------------------------------------
# In-memory metrics counters (M9 - Monitoring)
# ---------------------------------------------------------------------------
_metrics: dict[str, int] = {
    "chat_requests": 0,
    "feedback_positive": 0,
    "feedback_negative": 0,
    "ingestion_runs": 0,
}

# Metrics are shared across workers through MongoDB ("memory" for tests/dev).
METRICS_BACKEND = os.getenv("METRICS_BACKEND", "mongo").strip().lower()


async def _inc_metric(name: str, amount: int = 1) -> None:
    _metrics[name] = _metrics.get(name, 0) + amount
    if METRICS_BACKEND != "mongo":
        return
    try:
        db = get_database()
        await db["app_metrics"].update_one(
            {"_id": name}, {"$inc": {"value": amount}}, upsert=True
        )
    except Exception:
        logger.debug("metric persist failed", exc_info=True)


async def _get_metrics() -> dict[str, int]:
    counters = dict(_metrics)
    if METRICS_BACKEND != "mongo":
        return counters
    try:
        db = get_database()
        docs = await db["app_metrics"].find({}).to_list(length=None)
        for doc in docs:
            counters[str(doc["_id"])] = int(doc.get("value", 0))
    except Exception:
        logger.debug("metrics read failed", exc_info=True)
    return counters

@app.get("/health")
async def health(response: Response):
    chroma_url = f"http://{settings.chroma_host}:{settings.chroma_port}/api/v2/heartbeat"
    ollama_url = f"http://{settings.ollama_host}:{settings.ollama_port}/api/tags"

    def _ping_mongo():
        client = None
        try:
            client = MongoClient(settings.mongo_uri, serverSelectionTimeoutMS=2000)
            client.admin.command("ping")   # no-op: verifica che il server risponda
            return "UP"
        except PyMongoError:
            return "DOWN"
        finally:
            if client is not None:
                client.close()

    async def _check(url, headers=None):
        try:
            async with httpx.AsyncClient(timeout=3.0) as http:
                r = await http.get(url, headers=headers)
            return "UP" if r.status_code == 200 else "DOWN"
        except httpx.HTTPError:
            return "DOWN"

    from app.ollama.client import is_external_api_enabled, get_api_base, _auth_headers
    if is_external_api_enabled():
        ollama_url = f"{get_api_base()}/models"
        ollama_headers = _auth_headers()
    else:
        ollama_url = f"http://{settings.ollama_host}:{settings.ollama_port}/api/tags"
        ollama_headers = None

    mongo  = await asyncio.to_thread(_ping_mongo)
    chroma = await _check(chroma_url)
    ollama = await _check(ollama_url, headers=ollama_headers)

    checks = {"mongo": mongo, "chroma": chroma, "ollama": ollama}
    if uses_mysql():
        from app.mysql.client import ping_sync as _ping_mysql
        checks["mysql"] = "UP" if await asyncio.to_thread(_ping_mysql) else "DOWN"

    everything_up = all(s == "UP" for s in checks.values())
    if not everything_up:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    # Observability is reported but never makes the service unhealthy.
    if tracing.enabled():
        lf_url = os.getenv("LANGFUSE_BASE_URL", "").rstrip("/") + "/api/public/health"
        checks["langfuse"] = await _check(lf_url)
    else:
        checks["langfuse"] = "DISABLED"

    return {
        "status": "UP" if everything_up else "UNREACHABLE",
        **checks,
    }

class IngestionRunRequest(BaseModel):
    fullReindex: bool = False
    # False (default): start in background and return immediately; poll
    # /admin/ingestion/status. True: wait for the end and return the result.
    wait: bool = False

class IngestionStatusResponse(BaseModel):
    running: bool
    processed: int
    remaining: int
    last_ingestion: str | None = None
    start_time: str | None = None
    sources: list[str] = []
    last_result: dict | None = None
    last_error: str | None = None

async def _missing_models() -> list[str]:
    """Models required by the ingestion that Ollama does not have. Without this
    check a missing enrichment model fails silently (404 on every entity) and
    the whole catalogue gets indexed without synonyms."""
    from app.ollama.client import list_models
    required = [os.getenv("OLLAMA_EMBEDDING_MODEL", "mxbai-embed-large")]
    if os.getenv("ENABLE_ENRICHMENT", "true").strip().lower() in ("1", "true", "yes", "on"):
        required.append(os.getenv("OLLAMA_ENRICHMENT_MODEL", "mistral:7b"))
    try:
        available = set(await list_models())
    except Exception as exc:
        return [f"ollama unreachable ({exc})"]
    available |= {m.removesuffix(":latest") for m in available}
    return [m for m in required if m not in available and m.removesuffix(":latest") not in available]

@app.post("/admin/ingestion/run")
async def run_ingestion(
    request: IngestionRunRequest,
    tenant_id: str = "default-tenant",
    _: UserContext = Depends(require_admin_user),
):
    current_status = await get_ingestion_status()
    if current_status.running:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ingestion already running")

    try:
        active_job = await has_active_job()
    except Exception:
        active_job = False
    if active_job:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="Ingestion already queued or running")

    missing = await _missing_models()
    if missing:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail=f"Ollama models not available: {', '.join(missing)}")

    if request.wait:
        await _inc_metric("ingestion_runs")
        result = await ingest_tenant(tenant_id, full_reindex=request.fullReindex)
        return {"status": "completed", "result": result}

    try:
        job_id = await enqueue_ingestion_job(tenant_id, request.fullReindex)
    except Exception as exc:
        logger.warning("ingestion_enqueue_failed", error=str(exc))
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Ingestion queue unavailable")
    if job_id is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="Ingestion already queued or running")

    await _inc_metric("ingestion_runs")
    return {"status": "started", "job_id": job_id, "tenant_id": tenant_id,
            "fullReindex": request.fullReindex, "sources": current_status.sources}


@app.get("/admin/ingestion/status")
async def get_ingestion_status_endpoint(_: UserContext = Depends(require_admin_user)):
    status = await get_ingestion_status()
    return IngestionStatusResponse(
        running=status.running,
        processed=status.processed,
        remaining=status.remaining,
        last_ingestion=status.last_ingestion.isoformat() if status.last_ingestion else None,
        start_time=status.start_time.isoformat() if status.start_time else None,
        sources=status.sources,
        last_result=status.last_result,
        last_error=status.last_error,
    )

class UserProfileResponse(BaseModel):
    id: str
    roles: list[str]
    tenantId: str

@app.get("/users/me")
async def get_user_profile(
    x_tenant_id: str | None = Header(default=None),
    user: UserContext = Depends(get_current_user),
):
    from .common.guards.tenant_guard import resolve_tenant

    return UserProfileResponse(
        id=user.user_id,
        roles=user.roles,
        tenantId=user.tenant_id or resolve_tenant(x_tenant_id),
    )

class FeedbackRequest(BaseModel):
    conversationId: str
    rating: str
    # Langfuse trace of the rated answer (ChatResponse.traceId). Without it the
    # feedback is attached to the whole conversation (Langfuse session).
    traceId: str | None = None
    comment: str | None = None

@app.post("/chat/feedback")
async def submit_feedback(
    request: FeedbackRequest,
    x_tenant_id: str | None = Header(default=None),
    user: UserContext = Depends(get_current_user),
):
    """
    Record user feedback on a chat answer.
    Increments in-memory counters (exposed via /metrics), persists the rating
    to MongoDB with a 90-day TTL for GDPR compliance, and sends it to Langfuse
    as the `user_feedback` score (1 = positive, 0 = negative).
    """
    from .common.guards.tenant_guard import resolve_tenant

    if request.rating not in ("positive", "negative"):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="rating must be 'positive' or 'negative'")
    if request.rating == "positive":
        await _inc_metric("feedback_positive")
    else:
        await _inc_metric("feedback_negative")
    logger.info("feedback_received", conversation_id=request.conversationId, rating=request.rating,
                trace_id=request.traceId, user_id=user.user_id, auth_method=user.auth_method)

    # Persist to MongoDB (collection: chat_feedback, TTL: 90 days)
    try:
        db = get_database()
        now = datetime.now(timezone.utc)
        await db["chat_feedback"].insert_one({
            "conversationId": request.conversationId,
            "traceId": request.traceId,
            "rating": request.rating,
            "comment": request.comment,
            "userId": user.user_id,
            "tenantId": user.tenant_id or resolve_tenant(x_tenant_id),
            "createdAt": now,
            "expiresAt": now + timedelta(days=90),
        })
    except Exception as exc:
        # Non-blocking: in-memory counter already updated; just log the failure.
        logger.warning("feedback_persist_failed", error=str(exc))

    sent = tracing.create_score(
        "user_feedback", request.rating == "positive",
        trace_id=request.traceId or None,
        session_id=None if request.traceId else request.conversationId,
        comment=(request.comment or None) and request.comment[:1000],
    )
    return {"status": "received", "langfuse": sent}


@app.get("/metrics")
async def get_metrics(_: UserContext = Depends(require_admin_user)):
    """Expose application counters shared across workers (M9 - Monitoring)."""
    ingestion_status = await get_ingestion_status()
    counters = await _get_metrics()
    return {
        **counters,
        "ingestion_running": ingestion_status.running,
        "ingestion_processed": ingestion_status.processed,
        "last_ingestion": ingestion_status.last_ingestion.isoformat() if ingestion_status.last_ingestion else None,
    }
