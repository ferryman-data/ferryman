# Secret Resolution — Design Spec

**Date:** 2026-05-31
**Status:** Approved (pending implementation plan)

## Goal

Connector configs (`SourceConfig.config` / `DestinationConfig.config`) may store
secret *references* instead of plaintext, e.g. `{"password": "kv:db-password"}`.
The engine must resolve those references to real values just before connecting,
without persisting the resolved values. This is the resolver the `kv:` convention in
the model tests has implied but never had.

## Scope

- **In:** a `kv:`-prefixed reference convention; an environment-variable backend
  behind a small `SecretResolver` abstraction; recursive config resolution applied in
  the executor before `connect()`; missing-secret handling as `CONFIG_ERROR`.
- **Out:** remote secret backends (Vault, AWS/GCP secret managers); secret caching or
  rotation; encrypting secrets at rest in the control-plane DB; resolving secrets in
  the scheduler (it never connects to source/destination systems).

## Reference convention

A config **string** value of the form `kv:<key>` is a secret reference. Any other
value (non-string, or a string without the `kv:` prefix) is a literal and passes
through untouched.

Resolution walks the config recursively: dicts (resolve each value), lists (resolve
each element), strings (substitute if a reference); other scalars pass through. Only
full-string references are resolved — no in-string interpolation (`"host=kv:x"` is a
literal, not a reference).

## Reference → environment variable mapping

`kv:<key>` resolves to the environment variable `DATAROUTE_SECRET_<NORMALIZED_KEY>`,
where `<NORMALIZED_KEY>` is `<key>` uppercased with every non-alphanumeric character
replaced by `_`. Examples:

| reference        | env var                       |
|------------------|-------------------------------|
| `kv:db-password` | `DATAROUTE_SECRET_DB_PASSWORD` |
| `kv:sf.secret`   | `DATAROUTE_SECRET_SF_SECRET`  |

This is consistent with the existing `DATAROUTE_` config prefix and shell/Docker-safe.

**Known limitation:** normalization can collide (`my-secret` and `my.secret` both map
to `DATAROUTE_SECRET_MY_SECRET`). Accepted for v1.

## Prerequisite refactor — shared exception location

`PipelineConfigError` currently lives in `connectors/validation.py`. `secrets.py`
also needs it, and a top-level module importing from `connectors/` is a backwards
dependency. Move `PipelineConfigError` to a neutral `dataroute/errors.py`; update
`connectors/validation.py`, `worker/executor.py`, and `tests/connectors/test_validation.py`
to import it from there. Behavior is unchanged.

## Components — `dataroute/secrets.py`

- `SecretResolver` — a `typing.Protocol` (or ABC) with `resolve(self, key: str) -> str`.
  Keeps call sites backend-agnostic so a future Vault/cloud backend drops in.
- `EnvSecretResolver` — implements `resolve(key)`: builds `DATAROUTE_SECRET_<NORM>`,
  returns `os.environ[...]`, and raises `PipelineConfigError` (from `dataroute/errors.py`)
  if the variable is unset, with a message naming the reference and the env var it
  expected.
- `resolve_config(config: dict, resolver: SecretResolver) -> dict` — returns a new,
  fully-resolved config (does not mutate the input). Recursively substitutes `kv:`
  references via the resolver.

Normalization helper (`kv:<key>` → env var name) lives in this module.

## Executor wiring

In `RunExecutor`, after loading `source_cfg` / `dest_cfg` and before `connect()`:

```
source.connect(resolve_config(source_cfg.config, self._secret_resolver))
destination.connect(resolve_config(dest_cfg.config, self._secret_resolver))
```

- The resolver is injected into `RunExecutor.__init__` (default `EnvSecretResolver()`),
  consistent with how the registry and other collaborators are passed in. The worker
  entry point wires the default.
- Resolution happens inside the executor's `try`, so a missing secret raises
  `PipelineConfigError` → the run terminates as `CONFIG_ERROR` (non-retryable),
  alongside the other pre-flight config failures.
- The resolved config is passed only to `connect()` and never written back to the DB;
  plaintext secrets never leave the run's memory.

## Error handling

- Unresolvable reference (env var unset) → `PipelineConfigError` → `CONFIG_ERROR`.
- A future remote backend may distinguish transient unavailability (→ `FAILED`); out
  of scope now.
- Resolution failures must not leak secret *values* in messages — messages name the
  reference key and expected env var only (there is no value to leak when it's unset).

## Testing (SQLite executor units + pure unit tests; no Docker required)

- `resolve_config`: substitutes a `kv:` reference from the mapped env var; leaves
  literals, non-strings, and nested structures correct; resolves inside nested
  dict/list; missing env var raises `PipelineConfigError`.
- Mapping/normalization: `kv:db-password` → `DATAROUTE_SECRET_DB_PASSWORD`;
  non-alphanumeric → `_`.
- `EnvSecretResolver.resolve` reads the mapped variable (use `monkeypatch.setenv`).
- Executor: a pipeline whose config contains `kv:` references connects with the
  resolved values (assert the value passed to the mock connector's `connect`), and a
  missing secret yields `CONFIG_ERROR` with the claim released.

## Files

- `engine/src/dataroute/errors.py` — new; holds `PipelineConfigError` (moved from
  `connectors/validation.py`)
- `engine/src/dataroute/connectors/validation.py` — import `PipelineConfigError` from
  `dataroute.errors`
- `engine/src/dataroute/secrets.py` — new (`SecretResolver`, `EnvSecretResolver`,
  `resolve_config`, normalization helper)
- `engine/src/dataroute/worker/executor.py` — inject resolver, resolve configs before
  `connect()`
- `engine/src/dataroute/worker/__main__.py` — wire the default `EnvSecretResolver`
- `engine/tests/test_secrets.py` — new (resolver + resolve_config units)
- `engine/tests/worker/test_executor.py` — resolved-connect + missing-secret cases

## Open / deferred

- Remote backends (Vault, AWS Secrets Manager, GCP Secret Manager) via additional
  `SecretResolver` implementations.
- Caching / rotation / TTL.
- Encrypting secret references (or values) at rest in the control-plane DB.
