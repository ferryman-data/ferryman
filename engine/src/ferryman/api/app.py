import time

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from prometheus_client import Counter, Histogram
from sqlalchemy import Engine
from starlette.middleware.sessions import SessionMiddleware

from ferryman import VERSION
from ferryman.api import sso
from ferryman.api.api_keys import presented_key
from ferryman.api.docs_pages import add_docs_pages
from ferryman.api.routes.alerts import router as alerts_router
from ferryman.api.routes.api_keys import router as api_keys_router
from ferryman.api.routes.audit import router as audit_router
from ferryman.api.routes.auth import router as auth_router
from ferryman.api.routes.catalog import router as catalog_router
from ferryman.api.routes.cloud_credentials import router as cloud_credentials_router
from ferryman.api.routes.connections import router as connections_router
from ferryman.api.routes.flow import router as flow_router
from ferryman.api.routes.jobs import router as jobs_router
from ferryman.api.routes.organization import router as organization_router
from ferryman.api.routes.pipelines import router as pipelines_router
from ferryman.api.routes.processes import router as processes_router
from ferryman.api.routes.restarts import router as restarts_router
from ferryman.api.routes.roles import router as roles_router
from ferryman.api.routes.runs import router as runs_router
from ferryman.api.routes.secret_stores import router as secret_stores_router
from ferryman.api.routes.teams import router as teams_router
from ferryman.api.routes.users import router as users_router
from ferryman.api.throttle import CONNECTION_CHECKS_PER_MINUTE, KeyRateLimit, LoginThrottle
from ferryman.config import PUBLISHED_SESSION_SECRETS, Settings
from ferryman.db.session import build_engine, build_session_factory
from ferryman.ops import database_reachable
from ferryman.secrets import build_fernet

# Required on every state-changing request. A cross-site HTML form can't set a custom
# header, and a cross-origin fetch that sets one needs a CORS preflight this API never
# grants, so the session cookie alone can no longer trigger runs or pause pipelines from
# another (same-site) origin.
CSRF_HEADER = "X-Requested-With"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}

# Labelled by the route's template (/pipelines/{pipeline_id}), never the path, so the series
# stay bounded however many pipelines and connections exist.
HTTP_REQUESTS = Counter(
    "ferryman_http_requests",
    "API requests, by method, route template and response status.",
    ["method", "route", "status"],
)
HTTP_SECONDS = Histogram(
    "ferryman_http_request_duration_seconds",
    "API request time, by method and route template.",
    ["method", "route"],
)


def create_app(
    engine: Engine | None = None,
    session_secret: str | None = None,
    secret_key: str | None = None,
) -> FastAPI:
    settings = Settings()
    if engine is None:
        engine = build_engine(settings.db_url)
    key = secret_key or settings.secret_key

    # "Try it out" on the docs pages sends its requests beside the spec: the web image serves the
    # API under /api, and OpenAPI's default server "/" reached the SPA there.
    app = FastAPI(title="Ferryman API", version=VERSION, docs_url=None, redoc_url=None, servers=[{"url": "."}])
    add_docs_pages(app)
    app.state.session_factory = build_session_factory(engine)
    app.state.fernet = build_fernet(key)  # secret store; None until configured
    app.state.login_throttle = LoginThrottle()
    app.state.key_rate_limit = KeyRateLimit(settings.api_key_rate_limit)
    # Checks of a connection before it is saved (#288), per caller: each connects to a host the
    # caller typed.
    app.state.check_rate_limit = KeyRateLimit(CONNECTION_CHECKS_PER_MINUTE)
    app.state.sso = sso.provider_from(settings)
    app.state.password_emails = (
        frozenset(settings.password_sign_in_emails) if settings.password_sign_in_emails is not None else None
    )
    signing_key = session_secret or settings.api_session_secret
    # Settings refuses a published secret from the environment; this is for one passed in.
    published = signing_key in PUBLISHED_SESSION_SECRETS and not settings.allow_published_secrets
    if not signing_key or published:
        raise RuntimeError(
            "Set FERRYMAN_API_SESSION_SECRET to a private random value: session cookies are "
            "signed with it, and anyone who knows it can sign in as any user."
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # FastAPI's default handler echoes each error's `input`: a malformed connection
        # create returned its plaintext password, which proxy and APM logs then captured.
        detail = [{k: e[k] for k in ("loc", "msg", "type") if k in e} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception):
        # Answered outside every middleware below, which add nothing to it: it carries the
        # headers itself. Starlette raises the error on for the log.
        return JSONResponse(status_code=500, content={"detail": "Internal Server Error"}, headers=_SECURITY_HEADERS)

    @app.middleware("http")
    async def require_csrf_header(request: Request, call_next):
        # A request presenting an API key is authenticated by the key alone (deps ignore the
        # cookie then), and a browser can't add one to a cross-site request without the preflight
        # this API never grants. Exactly the key path's own test (api_keys.presented_key): a Basic
        # header, which browsers do re-send cross-site, must not skip this check.
        if (
            request.method not in _SAFE_METHODS
            and CSRF_HEADER not in request.headers
            and presented_key(request.headers.get("authorization")) is None
        ):
            return JSONResponse(status_code=403, content={"detail": f"Missing {CSRF_HEADER} header"})
        return await call_next(request)

    app.add_middleware(
        SessionMiddleware,
        secret_key=signing_key,
        max_age=settings.api_session_max_age_seconds,
        https_only=settings.api_session_https_only,
    )

    # On every answer, a refusal included. A content security policy is the docs pages' own
    # (docs_pages), and the SPA's is the web image's to send.
    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in _SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    # Added last, so it is outermost and also counts what the CSRF check refuses.
    @app.middleware("http")
    async def count_requests(request: Request, call_next):
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = request.scope.get("route")
            template = getattr(route, "path", "unmatched")
            HTTP_REQUESTS.labels(request.method, template, str(status)).inc()
            HTTP_SECONDS.labels(request.method, template).observe(time.perf_counter() - started)

    app.include_router(auth_router)
    app.include_router(catalog_router)
    app.include_router(connections_router)
    app.include_router(pipelines_router)
    app.include_router(runs_router)
    app.include_router(jobs_router)
    app.include_router(flow_router)
    app.include_router(processes_router)
    app.include_router(users_router)
    app.include_router(audit_router)
    app.include_router(roles_router)
    app.include_router(teams_router)
    app.include_router(alerts_router)
    app.include_router(api_keys_router)
    app.include_router(restarts_router)
    app.include_router(organization_router)
    app.include_router(cloud_credentials_router)
    app.include_router(secret_stores_router)

    ready = database_reachable(engine)

    # On the API's own port, so they prove the server that handles requests is serving.
    @app.get("/livez")
    def livez() -> dict:
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz() -> JSONResponse:
        if ready():
            return JSONResponse({"status": "ok"})
        return JSONResponse({"status": "unavailable"}, status_code=503)

    return app
