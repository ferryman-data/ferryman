from cryptography.fernet import Fernet
from fastapi import FastAPI
from sqlalchemy import Engine
from starlette.middleware.sessions import SessionMiddleware

from dataroute.api.routes.auth import router as auth_router
from dataroute.api.routes.catalog import router as catalog_router
from dataroute.api.routes.connections import router as connections_router
from dataroute.api.routes.pipelines import router as pipelines_router
from dataroute.api.routes.runs import router as runs_router
from dataroute.api.routes.users import router as users_router
from dataroute.config import Settings
from dataroute.db.session import build_engine, build_session_factory


def create_app(
    engine: Engine | None = None,
    session_secret: str | None = None,
    secret_key: str | None = None,
) -> FastAPI:
    settings = Settings()
    if engine is None:
        engine = build_engine(settings.db_url)
    key = secret_key or settings.secret_key

    app = FastAPI(title="DataRoute API", version="0.1.0")
    app.state.session_factory = build_session_factory(engine)
    app.state.fernet = Fernet(key) if key else None  # secret store; None until configured
    app.add_middleware(
        SessionMiddleware, secret_key=session_secret or settings.api_session_secret
    )
    app.include_router(auth_router)
    app.include_router(catalog_router)
    app.include_router(connections_router)
    app.include_router(pipelines_router)
    app.include_router(runs_router)
    app.include_router(users_router)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    return app
