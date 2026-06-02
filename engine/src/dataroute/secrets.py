import os
import re
import uuid
from typing import Protocol

from dataroute.db.models.secret import Secret
from dataroute.errors import PipelineConfigError

_KV_PREFIX = "kv:"
_NON_ALNUM = re.compile(r"[^A-Z0-9]")


def _env_var_name(key: str) -> str:
    return "DATAROUTE_SECRET_" + _NON_ALNUM.sub("_", key.upper())


class SecretResolver(Protocol):
    def resolve(self, key: str) -> str: ...


class EnvSecretResolver:
    def resolve(self, key: str) -> str:
        var = _env_var_name(key)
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

    def resolve(self, key: str) -> str:
        try:
            secret_id = uuid.UUID(key)
        except ValueError:
            raise PipelineConfigError(
                f"Secret reference '{_KV_PREFIX}{key}' is not a valid secret id"
            )
        secret = self._session.get(Secret, secret_id)
        if secret is None:
            raise PipelineConfigError(
                f"Secret reference '{_KV_PREFIX}{key}' is unresolved: no secret with that id"
            )
        return self._fernet.decrypt(secret.ciphertext).decode()


class ChainedSecretResolver:
    # Tries each resolver in order, returning the first success. Lets API-created
    # kv:<uuid-hex> refs resolve via the DB while legacy kv:<name> refs fall back to env.
    def __init__(self, *resolvers: SecretResolver) -> None:
        self._resolvers = resolvers

    def resolve(self, key: str) -> str:
        last_error = None
        for resolver in self._resolvers:
            try:
                return resolver.resolve(key)
            except PipelineConfigError as exc:
                last_error = exc
        raise last_error or PipelineConfigError(
            f"Secret reference '{_KV_PREFIX}{key}' is unresolved"
        )


def build_secret_resolver(session, secret_key: str | None) -> SecretResolver:
    # DbSecretResolver (if a key is configured) with an env fallback; else env only.
    if secret_key:
        from cryptography.fernet import Fernet

        return ChainedSecretResolver(
            DbSecretResolver(session, Fernet(secret_key)), EnvSecretResolver()
        )
    return EnvSecretResolver()


def resolve_config(config: dict, resolver: SecretResolver) -> dict:
    return _resolve(config, resolver)


def _resolve(value: object, resolver: SecretResolver) -> object:
    if isinstance(value, dict):
        return {k: _resolve(v, resolver) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, resolver) for v in value]
    if isinstance(value, str) and value.startswith(_KV_PREFIX):
        return resolver.resolve(value[len(_KV_PREFIX):])
    return value
