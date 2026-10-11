import os
import re
import uuid
from typing import Protocol

from cryptography.fernet import InvalidToken

from dataroute.db.models.secret import Secret
from dataroute.errors import PipelineConfigError

_KV_PREFIX = "kv:"
_NON_ALNUM = re.compile(r"[^A-Z0-9]")
# Settings.secret_key (the Fernet key for the `secrets` table) is read from this variable,
# which is also where kv:key would point.
_RESERVED_ENV_VARS = frozenset({"DATAROUTE_SECRET_KEY"})


def _env_var_name(key: str) -> str:
    return "DATAROUTE_SECRET_" + _NON_ALNUM.sub("_", key.upper())


class UndecryptableSecretError(PipelineConfigError):
    pass


class SecretResolver(Protocol):
    def resolve(self, key: str, tenant_id: uuid.UUID) -> str: ...


class EnvSecretResolver:
    # Env secrets are deployment-wide, so tenant_id does not scope them.
    def resolve(self, key: str, tenant_id: uuid.UUID) -> str:
        var = _env_var_name(key)
        if var in _RESERVED_ENV_VARS:
            raise PipelineConfigError(
                f"Secret reference '{_KV_PREFIX}{key}' names the reserved variable {var}"
            )
        try:
            return os.environ[var]
        except KeyError:
            raise PipelineConfigError(
                f"Secret reference '{_KV_PREFIX}{key}' is unresolved: env var {var} is not set"
            )


class DbSecretResolver:
    # Resolves kv:<secret-id-hex> against the encrypted `secrets` table. `fernet` is a
    # cryptography.fernet.Fernet built from the deployment's secret key.
    def __init__(self, session, fernet) -> None:
        self._session = session
        self._fernet = fernet

    def resolve(self, key: str, tenant_id: uuid.UUID) -> str:
        try:
            secret_id = uuid.UUID(key)
        except ValueError:
            raise PipelineConfigError(
                f"Secret reference '{_KV_PREFIX}{key}' is not a valid secret id"
            )
        secret = self._session.get(Secret, secret_id)
        # Another tenant's secret is reported exactly like a missing one.
        if secret is None or secret.tenant_id != tenant_id:
            raise PipelineConfigError(
                f"Secret reference '{_KV_PREFIX}{key}' is unresolved: no secret with that id"
            )
        try:
            return self._fernet.decrypt(secret.ciphertext).decode()
        except InvalidToken:
            # Written under another key (DATAROUTE_SECRET_KEY changed). Retrying can't help;
            # the secret has to be re-entered.
            raise UndecryptableSecretError(
                f"Secret reference '{_KV_PREFIX}{key}' cannot be decrypted with the current "
                f"secret key; re-enter it on the connection"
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
        raise last_error or PipelineConfigError(
            f"Secret reference '{_KV_PREFIX}{key}' is unresolved"
        )


def db_then_env_resolver(session, fernet) -> SecretResolver:
    # The one resolution policy for runs and for the API's /test, /streams and /schema, so
    # a connection that runs also tests.
    return ChainedSecretResolver(DbSecretResolver(session, fernet), EnvSecretResolver())


def build_secret_resolver(session, secret_key: str | None) -> SecretResolver:
    # DbSecretResolver (if a key is configured) with an env fallback; else env only.
    if secret_key:
        from cryptography.fernet import Fernet

        return db_then_env_resolver(session, Fernet(secret_key))
    return EnvSecretResolver()


def secret_fields(config_schema) -> set[str]:
    if not isinstance(config_schema, dict):
        return set()
    return {
        name for name, prop in config_schema.get("properties", {}).items()
        if isinstance(prop, dict) and prop.get("x-secret")
    }


def resolve_config(
    config: dict, resolver: SecretResolver, *, config_schema, tenant_id: uuid.UUID
) -> dict:
    # Only x-secret fields are resolved. A ref resolved into any other field (host, user)
    # comes back as plaintext in driver errors, which the API and run history return.
    out = dict(config)
    for name in secret_fields(config_schema):
        value = out.get(name)
        if isinstance(value, str) and value.startswith(_KV_PREFIX):
            out[name] = resolver.resolve(value[len(_KV_PREFIX):], tenant_id)
    return out
