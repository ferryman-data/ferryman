import json
import uuid

from fastapi import HTTPException
from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from dataroute import cloud
from dataroute.api.cloud_credentials import can_attach
from dataroute.api.connection_access import check_access_roles
from dataroute.api.principal import Principal
from dataroute.connectors.registry import get_registry
from dataroute.connectors.validation import (
    apply_namespace,
    apply_read_options,
    effective_namespace,
    effective_target,
    validate_connector_config,
)
from dataroute.db.models.cloud_credential import CloudCredential
from dataroute.db.models.destination_config import DestinationConfig
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.secret import Secret
from dataroute.db.models.source_config import SourceConfig
from dataroute.errors import PipelineConfigError
from dataroute.secrets import check_sign_in, db_then_env_resolver, resolve_connection, secret_fields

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


def _settings(config: dict, config_schema: dict) -> dict:
    # The declared non-secret fields (connectors ignore anything else). Unset, null and ""
    # are the same setting: the SPA omits empty optionals on save.
    declared = set(config_schema.get("properties", {})) - secret_fields(config_schema)
    return {k: v for k, v in config.items() if k in declared and v not in (None, "")}


def _store_secrets(
    config: dict, config_schema: dict, tenant_id, fernet, session, existing: dict | None = None
) -> dict:
    # Replace x-secret plaintext values with kv:<secret-id-hex>; the ciphertext lives in
    # the secrets table. A kv: value is accepted only as this connection's own unchanged
    # ref: a client-chosen ref would let anyone point a connection at a secret they
    # cannot read. The ref is kept only while every other setting is unchanged, or
    # whoever can edit the connection repoints host (or sslmode, driver, ...) and the
    # stored secret is sent wherever they chose.
    secrets = secret_fields(config_schema)
    settings_changed = existing is not None and (
        _settings(config, config_schema) != _settings(existing, config_schema)
    )
    out = dict(config)
    for name in secrets:
        val = out.get(name)
        if not isinstance(val, str) or not val:
            continue
        if val.startswith("kv:"):
            if existing is None or existing.get(name) != val:
                raise HTTPException(
                    status_code=400,
                    detail=f"{name}: a secret reference cannot be set directly; enter the value",
                )
            if settings_changed:
                raise HTTPException(
                    status_code=400,
                    detail=f"{name}: re-enter the value; connection settings changed",
                )
            continue
        secret = Secret(tenant_id=tenant_id, name=name, ciphertext=fernet.encrypt(val.encode()))
        session.add(secret)
        session.flush()
        out[name] = f"kv:{secret.id.hex}"
    return out


def _secret_refs(config: dict) -> set[uuid.UUID]:
    refs = set()
    for value in config.values():
        if isinstance(value, str) and value.startswith("kv:"):
            try:
                refs.add(uuid.UUID(value[len("kv:"):]))
            except ValueError:
                pass  # a legacy kv:<name> env reference, not a secrets row
    return refs


def _drop_unreferenced_secrets(session, tenant_id, candidates: set[uuid.UUID]) -> None:
    # A secret leaves a connection when its password is replaced or the connection is
    # deleted; without this the ciphertext stayed decryptable forever. Rows written before
    # refs were tied to one connection may be shared, so keep any still referenced.
    if not candidates:
        return
    session.flush()
    in_use = set()
    for model in _MODELS.values():
        for config in session.scalars(select(model.config).where(model.tenant_id == tenant_id)):
            in_use |= _secret_refs(config)
    orphaned = candidates - in_use
    if orphaned:
        session.execute(
            sa_delete(Secret).where(Secret.tenant_id == tenant_id, Secret.id.in_(orphaned))
        )


def _serialize(row, role: str, credential: CloudCredential | None = None) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "role": role,
        "connector": row.connector,
        "config": row.config,
        "access_roles": row.access_roles,
        "cloud_credential": (
            {"id": str(credential.id), "name": credential.name, "provider": credential.provider}
            if credential is not None else None
        ),
    }


def _with_credential(session, row, role: str) -> dict:
    credential = session.get(CloudCredential, row.cloud_credential_id) if row.cloud_credential_id else None
    return _serialize(row, role, credential)


def _cloud_sign_in(session, actor: Principal, connector, config: dict, credential_id, *, changed: bool):
    # The credential a connection is to sign in with, checked: one of this organization's, of a
    # cloud the connector can sign in to, and allowed to send its token where the config points.
    # Giving it to a connection, or repointing a connection that has it, sends a token wherever
    # the config says, so it takes the right to use the credential (changed), as a password's
    # re-entry does. Without one, what a password sign-in needs (check_sign_in).
    try:
        check_sign_in(connector, config, by_cloud=credential_id is not None)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if credential_id is None:
        return None
    credential = session.get(CloudCredential, credential_id)
    if credential is None or credential.tenant_id != actor.tenant_id:
        raise HTTPException(status_code=400, detail="Unknown cloud credential")
    problem = cloud.sign_in_problem(connector.cloud_database, credential.provider, config)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    if changed and not can_attach(actor, credential.access_roles):
        raise HTTPException(
            status_code=403, detail=f"You don't have access to the cloud credential '{credential.name}'"
        )
    return credential


def create_connection(session, fernet, actor: Principal, payload) -> dict:
    tenant_id = actor.tenant_id
    connector = _connector_for(payload.role, payload.connector)
    try:
        validate_connector_config(connector, payload.config)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    credential = _cloud_sign_in(
        session, actor, connector, payload.config, payload.cloud_credential_id, changed=True
    )
    stored = _store_secrets(payload.config, connector.config_schema, tenant_id, fernet, session)
    model = _MODELS[payload.role]
    row = model(
        id=uuid.uuid4(), tenant_id=tenant_id, name=payload.name,
        connector=payload.connector, config=stored,
        access_roles=check_access_roles(session, tenant_id, payload.access_roles),
        cloud_credential_id=credential.id if credential else None,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return _serialize(row, payload.role, credential)


def list_connections(session, tenant_id) -> list[dict]:
    credentials = {
        c.id: c for c in session.scalars(select(CloudCredential).where(CloudCredential.tenant_id == tenant_id))
    }
    out = []
    for role, model in _MODELS.items():
        for row in session.scalars(select(model).where(model.tenant_id == tenant_id)):
            out.append(_serialize(row, role, credentials.get(row.cloud_credential_id)))
    return out


def _find_row(session, tenant_id, conn_id):
    for role, model in _MODELS.items():
        row = session.get(model, conn_id)
        if row is not None and row.tenant_id == tenant_id:
            return row, role
    raise HTTPException(status_code=404, detail="Connection not found")


def get_connection(session, tenant_id, conn_id) -> dict:
    row, role = _find_row(session, tenant_id, conn_id)
    return _with_credential(session, row, role)


def update_connection(session, fernet, actor: Principal, conn_id, payload) -> dict:
    # Role and connector are immutable; only name + config change. Secret fields kept as their
    # existing kv: ref pass straight through _store_secrets; a new plaintext value is re-encrypted.
    tenant_id = actor.tenant_id
    row, role = _find_row(session, tenant_id, conn_id)
    connector = _connector_for(role, row.connector)
    secrets = secret_fields(connector.config_schema)
    # Omitted keeps the credential; an explicit null goes back to a password.
    credential_id = (
        payload.cloud_credential_id if "cloud_credential_id" in payload.model_fields_set
        else row.cloud_credential_id
    )
    if credential_id is None:
        # An omitted secret field means "keep the stored one" (it was deleted). It is merged as
        # the stored ref, so _store_secrets still demands re-entry if any setting changed.
        config = {**{k: v for k, v in row.config.items() if k in secrets}, **payload.config}
    else:
        # A stored password sent back unchanged is dropped: the credential replaces it.
        config = {k: v for k, v in payload.config.items() if not (k in secrets and v == row.config.get(k))}
    try:
        validate_connector_config(connector, config)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    changed = credential_id != row.cloud_credential_id or (
        _settings(config, connector.config_schema) != _settings(row.config, connector.config_schema)
    )
    credential = _cloud_sign_in(session, actor, connector, config, credential_id, changed=changed)
    stored = _store_secrets(
        config, connector.config_schema, tenant_id, fernet, session, existing=row.config
    )
    replaced = _secret_refs(row.config) - _secret_refs(stored)
    row.name = payload.name
    row.config = stored
    row.cloud_credential_id = credential.id if credential else None
    if "access_roles" in payload.model_fields_set:
        row.access_roles = check_access_roles(session, tenant_id, payload.access_roles)
    _drop_unreferenced_secrets(session, tenant_id, replaced)
    session.commit()
    session.refresh(row)
    return _serialize(row, role, credential)


def _pipelines_using(session, role: str, conn_id) -> list[str]:
    column = Pipeline.source_config_id if role == "source" else Pipeline.destination_config_id
    return list(session.scalars(select(Pipeline.name).where(column == conn_id)))


def delete_connection(session, tenant_id, conn_id) -> None:
    # Pipelines reference connections by foreign key, so a delete would otherwise surface
    # as a raw 500 from the database.
    row, role = _find_row(session, tenant_id, conn_id)
    in_use = _pipelines_using(session, role, row.id)
    if in_use:
        raise HTTPException(
            status_code=409,
            detail=f"Used by pipelines: {', '.join(sorted(in_use))}. "
            f"Delete or repoint them first.",
        )
    refs = _secret_refs(row.config)
    try:
        session.delete(row)
        _drop_unreferenced_secrets(session, tenant_id, refs)
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status_code=409, detail="A pipeline now uses this connection; it was not deleted."
        )


def test_connection(session, fernet, tenant_id, conn_id) -> dict:
    info = get_connection(session, tenant_id, conn_id)
    registry = get_registry()
    connector = (
        registry.get_source(info["connector"])
        if info["role"] == "source"
        else registry.get_destination(info["connector"])
    )
    try:
        resolved = resolve_connection(
            info["config"], _credential_id(info), db_then_env_resolver(session, fernet), session,
            connector=connector, tenant_id=tenant_id,
        )
        connector.connect(resolved)
        connector.close()
        return {"ok": True, "error": None}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _credential_id(info: dict):
    credential = info["cloud_credential"]
    return uuid.UUID(credential["id"]) if credential else None


def _connect(session, fernet, tenant_id, info, namespace=None, namespaces_only=False, read_options=None):
    registry = get_registry()
    connector = (
        registry.get_source(info["connector"])
        if info["role"] == "source"
        else registry.get_destination(info["connector"])
    )
    if read_options is not None:
        try:
            apply_read_options(connector, {"options": read_options})
        except PipelineConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    resolved = resolve_connection(
        info["config"], _credential_id(info), db_then_env_resolver(session, fernet), session,
        connector=connector, tenant_id=tenant_id,
    )
    try:
        resolved = apply_namespace(connector, resolved, namespace)
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if namespaces_only and info["role"] == "destination":
        connector.connect_for_namespaces(resolved)
    else:
        connector.connect(resolved)
    return connector


def _connected_source(session, fernet, tenant_id, info, namespace=None, read_options=None):
    if info["role"] != "source":
        raise HTTPException(status_code=400, detail="Only source connections support this")
    return _connect(session, fernet, tenant_id, info, namespace, read_options=read_options)


def _streams_with_pipelines(session, tenant_id, conn_id, info, src, namespace) -> dict:
    wanted = effective_namespace(src, info["config"], namespace)
    key = getattr(src, "namespace_key", None)
    taken = {}
    rows = session.execute(
        select(Pipeline.id, Pipeline.name, Pipeline.stream, Pipeline.read_config)
        .where(Pipeline.tenant_id == tenant_id, Pipeline.source_config_id == conn_id)
        .order_by(Pipeline.name)
    )
    for pid, name, stream, read_config in rows:
        mine = effective_namespace(src, info["config"], (read_config or {}).get("namespace"))
        if key is not None and mine != wanted:
            continue
        taken.setdefault(stream, {"id": str(pid), "name": name})
    return taken


def list_namespaces_for(session, fernet, tenant_id, conn_id) -> list[str]:
    info = get_connection(session, tenant_id, conn_id)
    src = None
    try:
        src = _connect(session, fernet, tenant_id, info, namespaces_only=True)
        return src.list_namespaces()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not list {_noun(src, info)}: {exc}")
    finally:
        if src is not None:
            try:
                src.close()
            except Exception:
                pass


def create_namespace_for(session, fernet, tenant_id, conn_id, name) -> list[str]:
    info = get_connection(session, tenant_id, conn_id)
    if info["role"] != "destination":
        raise HTTPException(
            status_code=400, detail="Only destination connections can create a namespace"
        )
    dst = None
    try:
        dst = _connect(session, fernet, tenant_id, info, namespaces_only=True)
        if not dst.namespace_creatable:
            raise HTTPException(
                status_code=400, detail=f"{dst.name} cannot create a namespace"
            )
        dst.create_namespace(name)
        return dst.list_namespaces()
    except HTTPException:
        raise
    except PipelineConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=400, detail=f"Could not create {_noun(dst, info)[:-1]} '{name}': {exc}"
        )
    finally:
        if dst is not None:
            try:
                dst.close()
            except Exception:
                pass


def list_targets_for(session, tenant_id, conn_id) -> list[dict]:
    # What the pipelines on a destination connection write, as the executor would work it out,
    # so the wizard never re-derives that rule: it only asks.
    info = get_connection(session, tenant_id, conn_id)
    if info["role"] != "destination":
        raise HTTPException(status_code=400, detail="Only destination connections have targets")
    dst = _connector_for("destination", info["connector"])
    rows = session.execute(
        select(Pipeline.id, Pipeline.name, Pipeline.stream, Pipeline.target_config)
        .where(Pipeline.tenant_id == tenant_id, Pipeline.destination_config_id == conn_id)
        .order_by(Pipeline.name)
    )
    out = []
    for pid, name, stream, target in rows:
        namespace, table = effective_target(dst, info["config"], target, stream)
        out.append({"namespace": namespace, "table": table, "pipeline": {"id": str(pid), "name": name}})
    return out


def _noun(src, info) -> str:
    label = getattr(src, "namespace_label", "") if src is not None else ""
    return f"{label.lower()}s" if label else "namespaces"


def list_streams_for(session, fernet, tenant_id, conn_id, namespace=None) -> dict:
    info = get_connection(session, tenant_id, conn_id)
    src = None
    try:
        src = _connected_source(session, fernet, tenant_id, info, namespace)
        return {
            "streams": src.list_streams(),
            "pipelines": _streams_with_pipelines(session, tenant_id, conn_id, info, src, namespace),
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not list streams: {exc}")
    finally:
        if src is not None:
            try:
                src.close()
            except Exception:
                pass


def get_stream_schema(session, fernet, tenant_id, conn_id, stream, namespace=None, options=None) -> dict:
    # options: the read settings a pipeline would give the source, as JSON text from the query.
    info = get_connection(session, tenant_id, conn_id)
    read_options = None
    if options is not None:
        try:
            read_options = json.loads(options)
        except ValueError:
            raise HTTPException(status_code=400, detail="options must be a JSON object")
    src = None
    try:
        src = _connected_source(session, fernet, tenant_id, info, namespace, read_options)
        schema = src.discover(stream)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not read schema: {exc}")
    finally:
        if src is not None:
            try:
                src.close()
            except Exception:
                pass
    return {
        "stream": schema.stream,
        "columns": schema.columns,
        "not_null": sorted(schema.not_null),
        "primary_key": schema.primary_key,
        "cursor_columns": schema.cursor_columns,
        "read_options": schema.read_options,
    }
