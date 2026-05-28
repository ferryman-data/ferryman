# DataRoute Pipeline Engine — Design Spec

**Date:** 2026-05-28
**Scope:** Pipeline Engine v1 (batch only; streaming deferred)
**Status:** Approved for implementation planning

---

## 1. Overview

DataRoute is an open source ELT platform. The Pipeline Engine is the core execution layer responsible for extracting data from sources, loading it raw to a staging area at the destination, and merging it into the final destination table. The engine is designed to run on Kubernetes (Azure Kubernetes Service) and uses an RDBMS-backed queue — no message broker required.

Streaming pipeline support is explicitly out of scope for v1. The design reserves extension points for streaming without implementing them.

---

## 2. Core Principles

- **Pure ELT**: the engine moves data raw, no in-flight transformation. Transformation happens at the destination using native tooling (SQL, dbt, etc.).
- **Correctness over performance**: deduplication, two-phase execution, and consistency guarantees take priority over throughput optimisations.
- **DB as coordination layer**: the config RDBMS is the queue, the audit log, and the concurrency lock. No external message broker.
- **Plugin-ready from day one**: connectors use a defined base class interface. The delivery mechanism (in-repo vs installed package) is wiring, not API.
- **RDBMS-agnostic**: all config DB access goes through SQLAlchemy ORM. Default is Azure Database for PostgreSQL (Flexible Server); swappable to Azure SQL or others via connection string.
- **Azure-forward infrastructure**: AKS, Azure Container Registry, Azure Key Vault, Azure Monitor / App Insights.

---

## 3. Infrastructure

| Component | Azure Service |
|---|---|
| Container orchestration | Azure Kubernetes Service (AKS) |
| Container registry | Azure Container Registry (ACR) |
| Config database | Azure Database for PostgreSQL – Flexible Server (default) |
| Secrets | Azure Key Vault |
| Observability | Azure Monitor + Application Insights |

The config DB backend is swappable via connection string. The engine never writes raw SQL — all access is through the SQLAlchemy ORM. The claim mechanism (`run_claims` table) uses standard INSERT/unique-constraint semantics compatible with any RDBMS.

---

## 4. Python Tooling

- Package manager: `uv` (not pip)
- Project config: `pyproject.toml`
- Lockfile: `uv.lock`
- Commands: `uv run`, `uv add`, `uv sync`

---

## 5. Connector System

### 5.1 Registry

Connectors are Python modules auto-discovered at startup from:

```
connectors/sources/       # one module per source platform
connectors/destinations/  # one module per destination platform
```

Connectors are **platform-specific, not cloud-generic**. A `postgres` connector works against any PostgreSQL instance. An `azure_sql` connector is a separate connector for Azure SQL Database. One connector per platform.

**Plugin-ready path (future):** connectors register via Python entry points:
```
dataroute.sources = postgres = dataroute_connector_postgres:PostgresSource
```
The registry discovers these alongside built-in connectors at startup — no engine changes required.

### 5.2 BaseSource

```python
class BaseSource(ABC):
    name: str                              # "postgres", "azure_sql"
    version: str                           # "1.0.0"
    supports_batch: bool = True
    supports_streaming: bool = False       # reserved, not exercised in v1
    supported_strategies: list[ReadStrategy]
    config_schema: dict                    # JSON Schema, x-secret marks secret fields

    @abstractmethod
    def connect(self, config: dict) -> None: ...

    @abstractmethod
    def discover(self) -> SourceSchema: ...

    @abstractmethod
    def extract(self, stream: str, state: dict | None) -> Iterator[Record]: ...

    @abstractmethod
    def close(self) -> None: ...
```

### 5.3 BaseDestination

```python
class BaseDestination(ABC):
    name: str
    version: str
    supported_write_modes: list[WriteMode]
    config_schema: dict                    # JSON Schema, x-secret marks secret fields

    @abstractmethod
    def connect(self, config: dict) -> None: ...

    @abstractmethod
    def prepare_staging_table(
        self, pipeline_id: str, stream: str, current_schema: SourceSchema
    ) -> None:
        """
        Ensure staging table exists and is ready.
        Truncates if schema matches existing table.
        Drops and recreates if schema has changed.
        """

    @abstractmethod
    def write_staging(self, staging_table: str, records: Iterator[Record]) -> None: ...

    @abstractmethod
    def merge_to_final(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        write_mode: WriteMode,
        delete_strategy: DeleteStrategy,
    ) -> WriteResult: ...

    @abstractmethod
    def cleanup_stale_staging_tables(self, active_run_ids: list[str]) -> int: ...

    @abstractmethod
    def close(self) -> None: ...
```

### 5.4 Enums

```python
class ReadStrategy(str, Enum):
    FULL_LOAD        = "FULL_LOAD"
    INCREMENTAL      = "INCREMENTAL"
    CDC              = "CDC"
    CHANGE_TRACKING  = "CHANGE_TRACKING"

class WriteMode(str, Enum):
    APPEND  = "APPEND"    # file destinations
    MERGE   = "MERGE"     # DB destinations: stage + merge
    REPLACE = "REPLACE"   # overwrite destination

class DeleteStrategy(str, Enum):
    HARD_DELETE  = "HARD_DELETE"
    SOFT_DELETE  = "SOFT_DELETE"
    IGNORE       = "IGNORE"

class ScheduleType(str, Enum):
    SLA_DRIVEN     = "SLA_DRIVEN"
    FIXED_INTERVAL = "FIXED_INTERVAL"
    MANUAL         = "MANUAL"

class PipelineStatus(str, Enum):
    ACTIVE   = "ACTIVE"
    PAUSED   = "PAUSED"
    DISABLED = "DISABLED"

class RunStatus(str, Enum):
    QUEUED    = "QUEUED"
    CLAIMED   = "CLAIMED"
    RUNNING   = "RUNNING"
    STAGED    = "STAGED"
    MERGING   = "MERGING"
    SUCCEEDED = "SUCCEEDED"
    FAILED    = "FAILED"
    CANCELLED = "CANCELLED"
```

**Validation rules enforced at API save time:**
- `read_strategy` must be in `source_connector.supported_strategies`
- `write_mode` must be in `destination_connector.supported_write_modes`
- `delete_strategy` of `HARD_DELETE` or `SOFT_DELETE` is rejected when `read_strategy = INCREMENTAL`
- `write_mode = MERGE` is required for `delete_strategy` of `HARD_DELETE` or `SOFT_DELETE`

### 5.5 Secret Fields

Connector `config_schema` uses the `x-secret: true` JSON Schema extension to mark secret fields:

```python
config_schema = {
    "type": "object",
    "properties": {
        "host":     {"type": "string"},
        "port":     {"type": "integer", "default": 5432},
        "database": {"type": "string"},
        "username": {"type": "string"},
        "password": {"type": "string", "x-secret": True}
    },
    "required": ["host", "port", "database", "username", "password"]
}
```

- UI renders `x-secret` fields as Azure Key Vault reference pickers
- API validates that `x-secret` field values are Key Vault key name strings, never plaintext
- Workers resolve Key Vault references at runtime before calling `connector.connect()`
- `source_config` / `destination_config` in the DB stores only Key Vault key names for secret fields

---

## 6. Record Model

```python
@dataclass
class Record:
    stream: str
    data: dict           # raw payload from source
    extracted_at: datetime
    record_key: str      # SHA-256 of canonical sorted PK JSON
    content_hash: str    # SHA-256 of canonical sorted non-PK non-null columns
```

### 6.1 record_key Computation

```python
def compute_record_key(data: dict, pk_columns: list[str]) -> str:
    canonical = {k: data[k] for k in sorted(pk_columns)}
    return hashlib.sha256(
        json.dumps(canonical, sort_keys=True, default=str).encode()
    ).hexdigest()
```

### 6.2 content_hash Computation

```python
def normalize_value(v):
    if isinstance(v, bool):    return "true" if v else "false"
    if isinstance(v, int):     return v
    if isinstance(v, float):   return int(v) if v == int(v) else round(v, 10)
    if isinstance(v, Decimal): return str(v.normalize())
    if isinstance(v, datetime):
        if v.tzinfo is not None: return v.astimezone(timezone.utc).isoformat()
        return v.isoformat()
    if isinstance(v, date):    return v.isoformat()
    return v

def compute_content_hash(data: dict, pk_columns: list[str]) -> str:
    non_pk = {
        k: normalize_value(v)
        for k, v in sorted(data.items())
        if k not in pk_columns and v is not None
    }
    return hashlib.sha256(
        json.dumps(non_pk, sort_keys=True).encode()
    ).hexdigest()
```

**Hash normalization rules:**
- Columns are sorted alphabetically
- `None` values are excluded
- Empty string `""` is included (distinct from `None`)
- `bool` is checked before `int` (Python: `bool` is a subclass of `int`)
- Floats with no fractional part normalise to `int` (`1.0` → `1`)
- Datetimes with timezone info are normalised to UTC ISO 8601
- Naive datetimes are hashed as-is (no timezone assumption)

---

## 7. Config DB Schema

All tables include `tenant_id UUID NOT NULL FK → tenants(id)`. A single default tenant is seeded on install.

### 7.1 tenants

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `name` | VARCHAR(255) NOT NULL | |
| `created_at` | TIMESTAMPTZ NOT NULL | |

### 7.2 source_configs

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `tenant_id` | UUID FK → tenants | |
| `name` | VARCHAR(255) NOT NULL | e.g. "Production Postgres" |
| `connector` | VARCHAR(100) NOT NULL | e.g. "postgres" |
| `config` | JSONB NOT NULL | Connection details; secrets as Key Vault refs |
| `created_at` | TIMESTAMPTZ NOT NULL | |
| `updated_at` | TIMESTAMPTZ NOT NULL | |

### 7.3 destination_configs

Same shape as `source_configs`.

### 7.4 pipelines

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `tenant_id` | UUID FK → tenants | |
| `name` | VARCHAR(255) NOT NULL | Unique per tenant |
| `description` | TEXT | |
| `source_config_id` | UUID FK → source_configs NOT NULL | |
| `destination_config_id` | UUID FK → destination_configs NOT NULL | |
| `stream` | VARCHAR(255) NOT NULL | Table or endpoint to extract |
| `read_strategy` | Enum(ReadStrategy) NOT NULL | |
| `primary_key_columns` | JSONB NOT NULL | Non-empty list; enforced at API layer |
| `write_mode` | Enum(WriteMode) NOT NULL | |
| `delete_strategy` | Enum(DeleteStrategy) NOT NULL | |
| `schedule_type` | Enum(ScheduleType) NOT NULL | |
| `schedule_config` | JSONB | Type-specific config (see below) |
| `max_retries` | INT DEFAULT 3 | |
| `retry_delay_seconds` | INT DEFAULT 60 | Exponential backoff base |
| `status` | Enum(PipelineStatus) NOT NULL | ACTIVE \| PAUSED \| DISABLED |
| `active_run_id` | UUID FK → pipeline_runs | NULL when idle; set atomically when run starts |
| `created_at` | TIMESTAMPTZ NOT NULL | |
| `updated_at` | TIMESTAMPTZ NOT NULL | |

**schedule_config examples:**
```json
SLA_DRIVEN:     {"sla_seconds": 3600, "min_interval_seconds": 60}
FIXED_INTERVAL: {"interval_seconds": 3600}
MANUAL:         null
```

### 7.5 pipeline_runs

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `tenant_id` | UUID FK → tenants | |
| `pipeline_id` | UUID FK → pipelines NOT NULL | |
| `status` | Enum(RunStatus) NOT NULL | See below |
| `worker_id` | VARCHAR(255) | Pod hostname; set when worker claims run |
| `attempt` | INT DEFAULT 1 | Incremented on each retry |
| `scheduled_for` | TIMESTAMPTZ | NULL for manual triggers |
| `queued_at` | TIMESTAMPTZ NOT NULL | |
| `started_at` | TIMESTAMPTZ | Set when worker begins RUNNING |
| `staged_at` | TIMESTAMPTZ | Set when extraction completes |
| `completed_at` | TIMESTAMPTZ | Set on terminal status |
| `records_extracted` | BIGINT DEFAULT 0 | |
| `records_written` | BIGINT DEFAULT 0 | |
| `records_skipped` | BIGINT DEFAULT 0 | Dedup hits |
| `error_message` | TEXT | Last error on FAILED runs |
| `checkpoint_data` | JSONB | Reserved; NULL in v1 |

**RunStatus flow:** `QUEUED → CLAIMED → RUNNING → STAGED → MERGING → SUCCEEDED`
Terminal states: `SUCCEEDED`, `FAILED`, `CANCELLED`

**Unique constraint:** `(pipeline_id, scheduled_for) WHERE scheduled_for IS NOT NULL` — prevents duplicate scheduled runs; enables multiple idempotent scheduler pods.

### 7.6 run_claims

| Column | Type | Notes |
|---|---|---|
| `run_id` | UUID PK FK → pipeline_runs | Unique constraint is the lock |
| `worker_id` | VARCHAR(255) NOT NULL | Pod hostname |
| `claimed_at` | TIMESTAMPTZ NOT NULL | Used for stale claim detection |

**Claim lifecycle:**
1. Worker attempts `INSERT INTO run_claims (run_id, worker_id, claimed_at)`
2. Unique violation → another worker owns it; try next queued run
3. On SIGTERM: worker deletes its `run_claims` row, resets run to QUEUED, exits
4. On startup: worker deletes any `run_claims` rows matching its `worker_id` (hard crash cleanup)
5. Scheduler fallback: sweeps claims where `claimed_at` is older than a configurable threshold (default 10 min) — handles permanently removed pods

---

## 8. Scheduler Service

Runs as a StatefulSet on AKS — multiple pods for redundancy, no leader election required. All instances are active simultaneously; idempotency is enforced by the `(pipeline_id, scheduled_for)` unique constraint on `pipeline_runs`.

**Scheduler loop (every N seconds, configurable):**

1. Load all ACTIVE pipelines for the tenant
2. For each pipeline: evaluate schedule, attempt INSERT into `pipeline_runs` with `scheduled_for` set; unique violation means already queued — skip silently
3. Sweep `run_claims` for entries where `claimed_at` is older than threshold (default 10 min) — delete stale claims for permanently removed pods; reset associated runs to QUEUED and clear `active_run_id`
4. For FAILED runs where `attempt < max_retries`: INSERT a new QUEUED run with exponential backoff delay applied to `scheduled_for`

---

## 9. Worker Pool

Workers are StatefulSet pods on AKS. Pod hostname is the stable `worker_id` across restarts.

### 9.1 Batch Worker Loop

1. **Claim:** attempt `INSERT INTO run_claims` for the oldest QUEUED batch run. On unique violation, try the next. On success, update `pipeline_runs.status = CLAIMED, worker_id = self`.
2. **Claim `active_run_id`:** `UPDATE pipelines SET active_run_id = :run_id WHERE id = :pipeline_id AND active_run_id IS NULL`. If 0 rows affected, another run is active — release claim and skip.
3. **Prepare:** call `source.connect()`, `destination.connect()`. Validate `read_strategy` compatibility. Call `destination.prepare_staging_table()` (truncates or drop+recreates based on schema check). Call `destination.cleanup_stale_staging_tables()`.
4. **RUNNING:** set `started_at`. Extract records in batches. For each batch: compute `record_key` and `content_hash` in-flight, write to staging table with metadata columns.
5. **STAGED:** set `staged_at`, `records_extracted`. Status → STAGED.
6. **MERGING:** call `destination.merge_to_final()` with `write_mode`, `delete_strategy`, `primary_key_columns`.
7. **SUCCEEDED:** set `completed_at`, `records_written`, `records_skipped`. Truncate staging table. Clear `active_run_id` on pipeline. Delete `run_claims` row.
8. **On any exception:** set status = FAILED, `error_message`. Leave staging as-is (next run start handles cleanup). Clear `active_run_id`. Delete `run_claims` row.

### 9.2 SIGTERM Handler

On receiving SIGTERM:
1. Stop extraction at the next batch boundary
2. Leave staging table as-is regardless of phase (next run start handles cleanup)
3. Reset `pipeline_runs.status = QUEUED` (not FAILED — shutdown is not a failure; do not increment `attempt`)
4. Clear `active_run_id` on pipeline
5. Delete `run_claims` row
6. Exit cleanly within `terminationGracePeriodSeconds` (recommended: 60s)

### 9.3 Startup Self-Cleanup

On pod start (before entering the claim loop):
1. `DELETE FROM run_claims WHERE worker_id = <my hostname>` — releases stale claims from previous crash
2. For any `pipeline_runs` rows with `worker_id = <my hostname>` in a non-terminal status: reset to QUEUED, clear `active_run_id`

---

## 10. Staging Table Design

**Naming:** `_dr_staging_{pipeline_id_no_dashes}` — one persistent staging table per pipeline at the destination.

**Columns:** all source columns + metadata columns:

| Metadata Column | Type | Notes |
|---|---|---|
| `_record_key` | CHAR(64) NOT NULL | SHA-256 of PK columns |
| `_content_hash` | CHAR(64) NOT NULL | SHA-256 of non-PK non-null columns |
| `_extracted_at` | TIMESTAMPTZ NOT NULL | |
| `_is_deleted` | BOOLEAN NOT NULL DEFAULT false | Set to true for CDC delete events |
| `_deleted_at` | TIMESTAMPTZ | Set during MERGE for deleted records |
| `_deleted_by_run_id` | UUID | Traceability |

**Lifecycle:**

| Event | Action |
|---|---|
| Run start — schema unchanged | TRUNCATE |
| Run start — schema changed | DROP + CREATE |
| First run — table missing | CREATE |
| SUCCEEDED | TRUNCATE (free destination space) |
| FAILED | Leave as-is (next run start handles it) |
| SIGTERM | Leave as-is (next run start handles it) |
| Hard crash | Leave as-is (next run start handles it) |

---

## 11. Merge Behaviour

The MERGE executes staging → final table using:

- **MATCH ON:** `target._record_key = source._record_key`
- **WHEN MATCHED AND `_content_hash` differs:** UPDATE row, reset `_is_deleted = false` if record reappeared
- **WHEN MATCHED AND `_content_hash` same:** no-op (skip, count as `records_skipped`)
- **WHEN NOT MATCHED BY TARGET:** INSERT
- **WHEN NOT MATCHED BY SOURCE (FULL_LOAD only):** apply `delete_strategy`

**DeleteStrategy behaviour:**

| Strategy | Action for missing records |
|---|---|
| `IGNORE` | No action |
| `SOFT_DELETE` | `UPDATE SET _is_deleted = true, _deleted_at = now(), _deleted_by_run_id = :run_id` |
| `HARD_DELETE` | `DELETE FROM final WHERE _record_key NOT IN (SELECT _record_key FROM staging)` |

`HARD_DELETE` and `SOFT_DELETE` are rejected at pipeline save time when `read_strategy = INCREMENTAL` (cannot detect deletions).

---

## 12. Scheduling

CRON scheduling is explicitly excluded from v1. Schedule types:

| Type | Behaviour | `schedule_config` |
|---|---|---|
| `SLA_DRIVEN` | `next_start = last_run_start + (sla_seconds - last_run_duration)`. Starts immediately if SLA already breached. Floor of `min_interval_seconds` prevents rapid re-scheduling on fast-failing runs. | `{"sla_seconds": 3600, "min_interval_seconds": 60}` |
| `FIXED_INTERVAL` | Next run starts `interval_seconds` after previous run completes. | `{"interval_seconds": 3600}` |
| `MANUAL` | No automatic scheduling. | `null` |

SLA breach (run duration ≥ `sla_seconds`) is flagged on the `pipeline_runs` record and surfaced via Azure Monitor alert.

---

## 13. Concurrency Guards

**Double-claim prevention:** `run_claims.run_id` is a primary key. Only one INSERT wins; others get a unique violation and try the next queued run.

**Single active run per pipeline:** `pipelines.active_run_id` is set atomically via `UPDATE ... WHERE active_run_id IS NULL`. If the UPDATE affects 0 rows, a run is already active — reject immediately. Applies to both scheduled and manually triggered runs.

**Duplicate schedule prevention:** unique constraint on `(pipeline_id, scheduled_for) WHERE scheduled_for IS NOT NULL`. Multiple scheduler pods can safely run simultaneously.

---

## 14. Multi-Tenancy

All tables carry `tenant_id UUID NOT NULL FK → tenants(id)`. A single default tenant is seeded on install. Full multi-tenancy (tenant isolation, separate credentials, per-tenant quotas) is deferred but the schema is ready.

---

## 15. Out of Scope for v1

- Streaming pipelines (Event Hubs, Kafka, Kinesis)
- Batch checkpointing (column reserved as `checkpoint_data JSONB`, NULL in v1)
- In-flight data transformation
- CRON scheduling
- K8s Job per run (deferred scaling optimisation)
- Full multi-tenant isolation (schema ready, enforcement deferred)
- Connector plugin packages (entry point discovery deferred; in-repo connectors only)
