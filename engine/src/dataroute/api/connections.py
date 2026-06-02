import uuid

from fastapi import HTTPException
from sqlalchemy import select

from dataroute.connectors.registry import get_registry
from dataroute.connectors.validation import validate_connector_config
from dataroute.db.models.destination_config import DestinationConfig
from dataroute.db.models.secret import Secret
from dataroute.db.models.source_config import SourceConfig
from dataroute.errors import PipelineConfigError

_MODELS = {"source": SourceConfig, "destination": DestinationConfig}


def _connector_for(role: str, connector: str):
    registry = get_registry()
    getter = {"source": registry.get_source, "destination": registry.get_destination}.get(role)
    if getter is None:
        raise HTTPException(status_code=400, detail=f"Invalid role: {role}")
    try:
        return getter(connector)
    except KeyError:
        raise HTTPException(status_code=400, detail=f"Unknown {role} connector: {connector}")


def _store_secrets(config: dict, config_schema: dict, tenant_id, fernet, session) -> dict:
    # Replace x-secret plaintext values with kv:<secret-id-hex>; the ciphertext lives in
    # the secrets table. Already-referenced (kv:) values pass through untouched.
    secret_props = {
        name for name, prop in config_schema.get("properties", {}).items()
        if prop.get("x-secret")
    }
    out = dict(config)
    for name in secret_props:
        val = out.get(name)
        if isinstance(val, str) and val and not val.startswith("kv:"):
            secret = Secret(tenant_id=tenant_id, name=name, ciphertext=fernet.encrypt(val.encode()))
            session.add(secret)
            session.flush()
            out[name] = f"kv:{secret.id.hex}"
    return out


def _serialize(row, role: str) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "role": role,
        "connector": row.connector,
        "config": row.config,
    }


def create_connection(session, fernet, tenant_id, payload) -> dict:
    connector = _connector_for(payload.role, payload.connector)
    try:
        validate_connector_config(connector, payload.config)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    stored = _store_secrets(payload.config, connector.config_schema, tenant_id, fernet, session)
    model = _MODELS[payload.role]
    row = model(
        id=uuid.uuid4(), tenant_id=tenant_id, name=payload.name,
        connector=payload.connector, config=stored,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return _serialize(row, payload.role)


def list_connections(session, tenant_id) -> list[dict]:
    out = []
    for role, model in _MODELS.items():
        for row in session.scalars(select(model).where(model.tenant_id == tenant_id)):
            out.append(_serialize(row, role))
    return out


def get_connection(session, tenant_id, conn_id) -> dict:
    for role, model in _MODELS.items():
        row = session.get(model, conn_id)
        if row is not None and row.tenant_id == tenant_id:
            return _serialize(row, role)
    raise HTTPException(status_code=404, detail="Connection not found")


def delete_connection(session, tenant_id, conn_id) -> None:
    for model in _MODELS.values():
        row = session.get(model, conn_id)
        if row is not None and row.tenant_id == tenant_id:
            session.delete(row)
            session.commit()
            return
    raise HTTPException(status_code=404, detail="Connection not found")
