import os
import re
from typing import Protocol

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
