import ast
import typing
from pathlib import Path

from fastapi.routing import APIRoute
from pydantic import BaseModel

from ferryman.api.app import create_app

_ROUTES = Path(__file__).resolve().parents[2] / "src/ferryman/api/routes"
# Routes that answer with a bare Response (204, 200 + warnings, or a redirect) instead of a body model.
_NO_BODY = {
    ("POST", "/auth/logout"),
    ("PUT", "/me/password"),
    ("GET", "/auth/sso/start"),
    ("GET", "/auth/sso/callback"),
    ("DELETE", "/connections/{conn_id}"),
    ("DELETE", "/pipelines/{pipeline_id}"),
    ("DELETE", "/jobs/{job_id}"),
    ("DELETE", "/users/{user_id}"),
    ("DELETE", "/roles/{role_id}"),
    ("DELETE", "/teams/{team_id}"),
    ("DELETE", "/alerts/channels/{channel_id}"),
    ("DELETE", "/api-keys/{key_id}"),
    ("DELETE", "/cloud-credentials/{credential_id}"),
    ("DELETE", "/secret-stores/{store_id}"),
}


def _is_model(t) -> bool:
    if typing.get_origin(t) is list:
        (t,) = typing.get_args(t)
    return isinstance(t, type) and issubclass(t, BaseModel)


# Plain status answers for the orchestrator, not API resources.
_PROBES = {"/livez", "/readyz"}


def test_every_route_declares_its_response(api_engine):
    # L-32: several routes returned bare dicts with no response_model, so the API's output
    # was whatever the service happened to build. Each route now declares its shape.
    app = create_app(engine=api_engine, session_secret="test-secret")
    missing = [
        (m, r.path)
        for r in app.routes
        if isinstance(r, APIRoute) and r.path not in _PROBES
        for m in r.methods
        if not _is_model(r.response_model) and (m, r.path) not in _NO_BODY
    ]
    assert missing == []


def test_routes_hold_no_queries():
    # L-32: auth queried users and checked passwords in its route while every other
    # resource kept that in its service module (api/<resource>.py).
    offenders = []
    for path in _ROUTES.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in ("sqlalchemy", "ferryman.db.models.user"):
                offenders.append(f"{path.name}: from {node.module} import …")
    assert offenders == []
