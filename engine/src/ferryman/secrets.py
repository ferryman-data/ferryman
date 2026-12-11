import os
import re
import uuid
from typing import Protocol

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from ferryman import cloud, secret_stores
from ferryman.connectors.registry import get_registry
from ferryman.connectors.validation import settings_for
from ferryman.db.models.cloud_credential import CloudCredential
from ferryman.db.models.secret import Secret
from ferryman.errors import PipelineConfigError

Keys = Fernet | MultiFernet

_KV_PREFIX = "kv:"
_NON_ALNUM = re.compile(r"[^A-Z0-9]")
# Settings.secret_key (the Fernet key for the `secrets` table) is read from this variable,
# which is also where kv:key would point.
_RESERVED_ENV_VARS = frozenset({"FERRYMAN_SECRET_KEY"})


def _env_var_name(key: str) -> str:
    return "FERRYMAN_SECRET_" + _NON_ALNUM.sub("_", key.upper())


class UndecryptableSecretError(PipelineConfigError):
    pass


class SecretResolver(Protocol):
    def resolve(self, key: str, tenant_id: uuid.UUID) -> str: ...


class EnvSecretResolver:
    # Env secrets are deployment-wide, so tenant_id does not scope them.
    def resolve(self, key: str, tenant_id: uuid.UUID) -> str:
        var = _env_var_name(key)
        if var in _RESERVED_ENV_VARS:
            raise PipelineConfigError(f"Secret reference '{_KV_PREFIX}{key}' names the reserved variable {var}")
        try:
            return os.environ[var]
        except KeyError:
            raise PipelineConfigError(f"Secret reference '{_KV_PREFIX}{key}' is unresolved: env var {var} is not set")


class DbSecretResolver:
    # Resolves kv:<secret-id-hex> against the encrypted `secrets` table. `fernet` is the
    # deployment's keys from build_fernet (a MultiFernet) or a single Fernet.
    def __init__(self, session, fernet) -> None:
        self._session = session
        self._fernet = fernet

    def resolve(self, key: str, tenant_id: uuid.UUID) -> str:
        try:
            secret_id = uuid.UUID(key)
        except ValueError:
            raise PipelineConfigError(f"Secret reference '{_KV_PREFIX}{key}' is not a valid secret id")
        secret = self._session.get(Secret, secret_id)
        # Another tenant's secret is reported exactly like a missing one.
        if secret is None or secret.tenant_id != tenant_id:
            raise PipelineConfigError(f"Secret reference '{_KV_PREFIX}{key}' is unresolved: no secret with that id")
        try:
            return self._fernet.decrypt(secret.ciphertext).decode()
        except InvalidToken:
            # Written under a key FERRYMAN_SECRET_KEY no longer lists. Retrying can't help:
            # put the old key back in the list, or re-enter the secret.
            raise UndecryptableSecretError(
                f"Secret reference '{_KV_PREFIX}{key}' cannot be decrypted with any key in "
                f"FERRYMAN_SECRET_KEY; re-enter it on the connection"
            )


class ChainedSecretResolver:
    # Tries each resolver in order, returning the first success. Lets API-created
    # kv:<uuid-hex> refs resolve via the DB while legacy kv:<name> refs fall back to env.
    def __init__(self, *resolvers: SecretResolver) -> None:
        self._resolvers = resolvers

    def resolve(self, key: str, tenant_id: uuid.UUID) -> str:
        last_error = None
        for resolver in self._resolvers:
            try:
                return resolver.resolve(key, tenant_id)
            except UndecryptableSecretError:
                # The ref was found; a later resolver's "not set" would hide why it failed.
                raise
            except PipelineConfigError as exc:
                last_error = exc
        raise last_error or PipelineConfigError(f"Secret reference '{_KV_PREFIX}{key}' is unresolved")


def db_then_env_resolver(session, fernet) -> SecretResolver:
    # The one resolution policy for runs and for the API's /test, /streams and /schema, so
    # a connection that runs also tests.
    return ChainedSecretResolver(DbSecretResolver(session, fernet), EnvSecretResolver())


def secret_keys(secret_key: str) -> list[Fernet]:
    # FERRYMAN_SECRET_KEY is a comma-separated list: the first key encrypts, any of them
    # decrypts, which is what lets a key be rotated without losing what it encrypted. The
    # error names the key's position, never the key.
    parts = secret_key.split(",")
    keys = []
    for i, part in enumerate(parts, 1):
        try:
            keys.append(Fernet(part.strip()))
        except (ValueError, TypeError):
            raise ValueError(
                f"FERRYMAN_SECRET_KEY: key {i} of {len(parts)} is not a Fernet key (32 url-safe base64-encoded bytes)"
            ) from None
    return keys


def build_fernet(secret_key: str | None) -> MultiFernet | None:
    if not secret_key:
        return None
    return MultiFernet(secret_keys(secret_key))


def build_secret_resolver(session, secret_key: str | None) -> SecretResolver:
    # DbSecretResolver (if a key is configured) with an env fallback; else env only.
    fernet = build_fernet(secret_key)
    if fernet is not None:
        return db_then_env_resolver(session, fernet)
    return EnvSecretResolver()


def secret_fields(config_schema) -> set[str]:
    if not isinstance(config_schema, dict):
        return set()
    return {
        name
        for name, prop in config_schema.get("properties", {}).items()
        if isinstance(prop, dict) and prop.get("x-secret")
    }


def resolve_config(
    config: dict,
    resolver: SecretResolver,
    *,
    config_schema,
    tenant_id: uuid.UUID,
    stores: secret_stores.Reader | None = None,
) -> dict:
    # Only x-secret fields are resolved. A ref resolved into any other field (host, user)
    # comes back as plaintext in driver errors, which the API and run history return. A field
    # holds a kv: ref to the `secrets` table, or names a secret in a secret store, read now
    # through `stores` and kept nowhere.
    out = dict(config)
    for name in secret_fields(config_schema):
        value = out.get(name)
        in_store = secret_stores.parse(value)
        if in_store is not None:
            if stores is None:
                raise PipelineConfigError(f"{name} names a secret in a secret store, which can't be read here")
            out[name] = stores.read(*in_store)
        elif isinstance(value, str) and value.startswith(_KV_PREFIX):
            out[name] = resolver.resolve(value[len(_KV_PREFIX) :], tenant_id)
    return out


def check_sign_in(connector, config: dict, by_cloud: bool) -> None:
    # A connection signs in with a password or a cloud credential. With a credential, the
    # settings its sign-in replaces (cloud_replaces) are left out; without one, those that aren't
    # secrets are required (Azure SQL's user), which its config_schema can't say on its own.
    replaced = connector.cloud_replaces if connector.cloud_database else ()
    if by_cloud:
        given = [key for key in replaced if config.get(key)]
        if given:
            raise PipelineConfigError(
                "A connection signs in with a password or a cloud credential, not both: with a "
                f"credential, leave out {', '.join(given)}"
            )
        return
    secrets = secret_fields(connector.config_schema)
    missing = [key for key in replaced if key not in secrets and not config.get(key)]
    if missing:
        raise PipelineConfigError(f"{', '.join(missing)} is required to sign in with a password")


def resolve_connection(
    config: dict, cloud_credential_id, resolver: SecretResolver, session, *, connector, tenant_id: uuid.UUID
) -> dict:
    # A connection's config as its connector connects with it, its own secrets resolved (a secret
    # store's read now, secret_stores.Reader); when it
    # signs in with a cloud credential, a token from that cloud is set on the connector instead
    # (connector.cloud_token). The one place either happens, for runs and for the API's connects.
    config = settings_for(connector, config, get_registry())
    out = resolve_config(
        config,
        resolver,
        config_schema=connector.config_schema,
        tenant_id=tenant_id,
        stores=secret_stores.Reader(session, resolver, tenant_id),
    )
    check_sign_in(connector, out, by_cloud=cloud_credential_id is not None)
    if cloud_credential_id is None:
        return out
    credential = session.get(CloudCredential, cloud_credential_id)
    if credential is None or credential.tenant_id != tenant_id:
        raise PipelineConfigError("The connection's cloud credential no longer exists")
    problem = cloud.sign_in_problem(connector.cloud_database, credential.provider, out)
    if problem:
        raise PipelineConfigError(problem)
    secret = resolver.resolve(credential.secret_id.hex, tenant_id)
    # Copied, so a renewal from another thread later in the run never reads through the session.
    database, provider, settings = connector.cloud_database, credential.provider, dict(credential.settings)

    if database == cloud.S3:

        def keys() -> cloud.AwsKeys:
            return cloud.s3_keys(provider, settings, secret, out)

        connector.cloud_keys = keys()
        connector.renew_cloud_keys = keys
        return out

    def sign_in() -> str:
        return cloud.database_token(database, provider, settings, secret, out)

    connector.cloud_token = sign_in()
    connector.renew_cloud_token = sign_in
    return out


def resolve_stored(session, fernet, config: dict, cloud_credential_id, *, connector, tenant_id: uuid.UUID) -> dict:
    # resolve_connection under the API's one policy (db_then_env_resolver).
    resolver = db_then_env_resolver(session, fernet)
    return resolve_connection(config, cloud_credential_id, resolver, session, connector=connector, tenant_id=tenant_id)
