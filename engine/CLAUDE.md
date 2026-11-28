# Engine, worker, scheduler and API

Rules for `engine/`. The reasons, measurements and incidents behind them are in `docs/decisions/` (named per section); read the relevant file before changing or dropping a rule.

## Commands

```bash
uv sync                                   # install; uv add <pkg> to add one. Never pip.
uv run pytest tests/ -q                   # every test; Docker must be running
uv run ruff check .                       # lint; --fix for what it can fix
uv run ruff format .                      # format; --check in CI
uv run mypy                               # type check src/ferryman
uv run pytest tests/ -q --cov=ferryman    # coverage, by hand: CI does not measure it
uv run ferryman-worker                    # entry points (need a DB): also ferryman-scheduler, ferryman-api
uv run ferryman-rotate-secrets [--check]  # re-encrypt the secrets table under the first FERRYMAN_SECRET_KEY
uv run ferryman export <directory>        # connections and pipelines as files; needs FERRYMAN_URL and FERRYMAN_API_KEY
uv run ferryman plan <directory>          # what applying those files would change; changes nothing
uv run ferryman apply --yes <directory>   # carries the plan out; --allow-restarts, --replace, --prune, --rotate-secrets
./check-files-command.sh                  # the command end to end, from the API image against a running compose stack (FILES_CHECK_PRUNE=1 only on a stack of its own)
uv run alembic upgrade head --sql         # migration SQL without a DB
FERRYMAN_DB_URL=postgresql://... uv run alembic upgrade head
docker build -f Dockerfile.worker -t ferryman-worker:dev .   # also Dockerfile.scheduler, Dockerfile.api

# SQL Server tests need pyodbc and the ODBC driver: run them in the worker image, from the repo root
docker run --rm --user root -v /var/run/docker.sock:/var/run/docker.sock \
  -v "$PWD/engine":/app -w /app -e UV_PROJECT_ENVIRONMENT=/opt/venv \
  -e TESTCONTAINERS_HOST_OVERRIDE=host.docker.internal -e TESTCONTAINERS_RYUK_DISABLED=true \
  ferryman-worker:dev uv run --extra azuresql pytest tests/connectors/test_azure_sql.py tests/connectors/test_azure_sql_destination.py tests/connectors/test_sqlserver.py -v

# Snowflake tests need a real account: its identifier and the user's PEM private key in base64 (or the PEM's body alone)
SNOWFLAKE_TEST_ACCOUNT=orgname-accountname SNOWFLAKE_TEST_PRIVATE_KEY_B64=... \
  uv run pytest tests/connectors/test_snowflake_destination.py tests/connectors/test_destination_contract.py -k snowflake
```

## Code

- `src/` layout: source in `src/ferryman/`, tests in `tests/`.
- Type hints: `X | None`, never `Optional[X]`.
- SQLAlchemy 2.0: `session.scalars(sa.select(...))`, never `session.query(...)`.
- No comments except to explain a non-obvious invariant. No docstrings.
- mypy checks `src/ferryman` (`[tool.mypy]`, default strictness); CI fails on a finding. Where the code knows more than the types say, narrow with `cast`, never `assert` and never a bare `# type: ignore` (one with its code, only where no annotation can say it). An attribute `connect()` sets is `Any` when its driver has no types, else declared with its type and `cast(T, None)` until then. Read an UPDATE's row count through `db.session.rows_changed`.
- ruff lints and formats everything under `engine/` (`[tool.ruff]` in `pyproject.toml`, 120 columns); CI fails on either. A `# noqa` names its rule. What ruff has no rule for (docstrings, `session.query`) is in `tests/test_code_conventions.py`.
- Enums: all in `enums.py`, as `str, enum.Enum`. `TERMINAL_RUN_STATUSES` and `ACTIVE_RUN_STATUSES` live there too. A new `RunStatus` needs no migration.
- Cross-cutting exceptions go in `errors.py` (`PipelineConfigError`), not in a connector module.
- `batch = []` to start a new batch, never `batch.clear()` after `iter(batch)`.
- Config is `Settings` (`config.py`, `FERRYMAN_` prefix). A new field gets a row in `docs/site/configuration.md`. A `DATAROUTE_*` variable is never read, and stops the process (`refuse_old_names`).

## Models and migrations (why: `docs/decisions/engine-data.md`)

- Models live in `db/models/`, using `mapped_column` with explicit `sa.*` types.
- Every new model is imported in `db/models/__init__.py`, which alembic and the tests' `create_all` import; `tests/test_models_registry.py` fails on one that isn't.
- Timestamps take both `default=lambda: datetime.now(timezone.utc)` and `server_default=sa.func.now()`.
- Types are dialect-agnostic (`sa.JSON`, `sa.Uuid`), never `JSONB` or `UUID(as_uuid=True)`.
- Migrations are hand-written and sequential (`0047` next). `tests/connectors/test_migrations.py` fails on any model the migrations don't match.
- `sa.JSON` stores `None` as JSON `null`, which `IS NOT NULL`. Either never write `None` to a JSON column whose nullness is tested (`checkpoint_data`), or declare it `sa.JSON(none_as_null=True)` (`restart_from`).
- SQLite returns naive datetimes from `DateTime(timezone=True)`: normalize before comparing.
- `pipelines.active_run_id` has no FK (circular), and nothing sets, clears or reads it: the one-active-run index is the guard.

## Tests (why: `docs/decisions/testing-ci-branching.md`)

- Every new module has a test file.
- Control-plane tests run on SQLite in-memory via `Base.metadata.create_all`, using the `tests/conftest.py` fixtures (`db_engine`, `session`, `tenant`, `source_config`, `dest_config`). Foreign keys are enforced. With no `relationship()`, add and flush parents first.
- Connector tests use concrete subclasses against real Postgres (the `pg_config` fixture in `tests/connectors/conftest.py`). Anything that needs a row lock (`FOR UPDATE`) or real Postgres belongs under `tests/connectors/`, even when it tests API code.
- Integration tests fail, not skip, when Docker is installed but not answering, unless `FERRYMAN_ALLOW_SKIP_DOCKER=1`.
- A new integration fixture calls `tests/conftest.py:unavailable(kind, reason)`, never `pytest.skip`, with `broken=True` when the dependency is installed but didn't answer.
- Worker and scheduler tests mock only external boundaries (connectors, time). Fake connectors declare `supported_strategies`, `supported_write_modes` and `supported_delete_strategies` (`_make_fake_source`; `tests/worker/conftest.fake_destination`, the one fake destination).
- `RunExecutor` without `heartbeat_interval_seconds` runs no heartbeat thread. Tests that need the thread use a file-backed SQLite engine, because in-memory SQLite gives a second connection an empty database.
- Assert log calls with a mocked `log`, not `caplog`: alembic's `fileConfig` disables existing loggers.
- Metrics are read as before/after deltas of `REGISTRY.get_sample_value`.
- API tests: build clients with the `new_client` fixture, which sends the CSRF header, never `TestClient(...)` by hand; a test of what it adds passes `csrf=False`, `client=(host, port)` or `app=`. Use `base_url="https://testserver"` (cookies are Secure), and assert 401 without login on every route that needs one.
- Wait for the thing you assert on. To assert absence, first wait for the content that would contain it.
- If `test_cdc_drain_deadline_checkpoints_only_what_was_received` fails again, investigate it; never retry or skip it.
- Delta tests run on Azurite 3.37.0 (the `azurite` fixture): 3.35.0 refuses every commit after version 1.
- A store's or a provider's stand-in (`s3_fake.FakeS3`, `FakeStorage`, `test_sso.FakeProvider`) answers as our code expects, so what a request must look like is also tested against someone else's server: S3's on MinIO (`test_s3_minio.py`, the `minio` fixture), Blob Storage's on Azurite (`test_azure_blob_azurite.py`), single sign-on's on Keycloak over HTTPS (`tests/api/test_sso_keycloak.py`). A change to how a request is built, signed or encoded, or to how a token is checked, gets its case there; what only the real service does (an archived file, a hierarchical namespace, another region) stays with the stand-in, and says in the decision record that it is from the reference.
- Every destination passes `tests/connectors/test_destination_contract.py` (#434): a new one gets an adapter there, and where it differs on purpose, a row in its `OUTCOMES` saying how and why, never a skipped case. A rule learned on one destination becomes a case there when it holds for all.
- Every source passes `tests/connectors/test_source_contract.py` (#434), through a real run with a recording destination: a new one gets an adapter there, and where it differs on purpose, a row in its `OUTCOMES`, never a skipped case.

## Connectors (why: `docs/decisions/engine-data.md`)

- The base classes are in `connectors/base.py`. Sources go in `connectors/sources/`, destinations in `connectors/destinations/`, and the registry discovers them. A module that fails to import is logged, skipped and kept in `registry.failed`, which a "connector not found" names and `ferryman_connector_import_failures` counts; two classes under one `name` raise.
- **Connections** (why: `docs/decisions/engine-data.md`):
  - A connection is one `connections` row that is a source, a destination or both (`is_source`, `is_destination`; the API's `roles`). Check a role with `"source" in roles`, never by table.
  - One that is both is validated against `validation.connection_schema`, and each connector gets only its own role's settings (`settings_for`, in `resolve_connection`).
  - A connector's source and destination may differ only in a property's wording (`_ROLE_WORDING`) and `cloud_needs`.
  - A role pipelines use can't be taken away (409); a pipeline never writes the table it reads, through one connection or two to one database (`api/places.assert_not_its_source`).
- **Source contract:**
  - `connect(config)`, `discover(stream) -> SourceSchema`, `extract(stream, state)`, `close()`;
  - optional: `list_streams`, `list_stream_level` (with `browsable_streams`: a source whose streams are folders gives them a level at a time, `GET /connections/{id}/stream-folders`, one delimiter listing per level, never the whole container; the wizard then never asks for `list_streams`), `list_namespaces`, `has_unique_key`, `replica_identity_columns`, `extracted_full_snapshot`, `checkpoint`, `drop_slots`, `stream_place` (the table a stream names as a read finds it: Blob Storage's folder without its slashes), `copied_columns` (set by the executor before `extract()`: the chosen columns the source still has, or None; Postgres, SQL Server and MySQL select only them, Blob Storage types only them), `discovery_summary` (what a run's checkpoint shows of its `discovery` through the API: Blob Storage's files read as `seen_files`, a count; `api/runs._checkpoint_view` shows none for a connector no longer installed), `cdc_prerequisites`/`cdc_prerequisite_problems`, `cancel`.
- **Destination contract:**
  - `prepare_staging_table(..., type_change=) -> SchemaChanges`, `write_staging`, `merge_to_final(..., refill=)`, `apply_changes(..., full_snapshot=, refill=)`, `drop_staging_table`, `cleanup_stale_staging_tables`, `close()`;
  - plus the namespace methods, `connect_for_namespaces`, `target_schema`, `max_name_bytes` (UTF-8 bytes, Postgres) or `max_name_chars` (UTF-16 units, SQL Server, Snowflake) and `cancel`;
  - and the naming hooks: `target_options` (below), `default_table(stream, target_options)` (the table when the pipeline names none, which `validation.effective_target` alone asks), `column_name(name)` (a source column's name in the table, which every length check and every statement uses) and `name_problems(columns)` (names it can't write, `CONFIG_ERROR` at pre-flight and every run, `check_column_names`);
  - and the Catalog's (#214, #449), on a `connect_for_namespaces` instance, metadata only, never a row: `describe_table(namespace, table)`, for a table a pipeline writes (None when it has no such table yet), with the database's own estimates, never a `COUNT(*)`. There is no listing of a destination: which tables the Catalog shows is the control plane's (`targets_on`). A column's type is its database's own name: Postgres's short one (`_short_type`: `varchar(20)`, `timestamptz`), SQL Server's as declared (`_catalog_type`: `numeric` stays `numeric`), Delta's from its own schema (`_delta_type_name`: `array<integer>`), never the engine's canonical names, which stay for DDL. Postgres refuses the control-plane schema holding Ferryman's own tables (`_refuse_catalog_of_ferryman`); Delta opens a table `without_files`.
- Capabilities are declared (`supported_strategies`, `supported_write_modes`, `supported_delete_strategies`) and enforced by `validation.validate_capabilities`. Every connector sets `display_name`, and `database_settings` (the settings that name the database it reaches, with their defaults), which `validation.database_of` alone reads.
- **`config_schema`:**
  - `additionalProperties: false`, the `sslmode` enum and a `port` range;
  - every property has a `title`, and free-text ones have `examples`;
  - `x-secret` marks secrets, and `x-group: credentials`, `x-pair`, `x-width` (`short`: a port, beside its host; `full`: a secret pasted whole) and `x-multiline` (a PEM key) drive layout, with property order as form order;
  - a `description` says what the title doesn't, or is left out;
  - `tests/connectors/test_validation.py` enforces all of this.
- **`read_schema`:** how a source reads a stream, when that is the pipeline's choice (a folder's file format), is its `read_schema`, never its `config_schema`:
  - stored as `read_config.options`, checked and set on the instance (`read_options`) by `validation.apply_read_options` before `connect()`, by the executor, the schema endpoint, create and pre-flight;
  - fixed once the pipeline exists, like its namespace (`api/pipelines.py:_kept_namespace`), except a property marked `x-editable`, which must decide no columns;
  - `x-when` shows a field only while another has that value (or one of a list of them), `x-enum-titles` names each choice;
  - `discover` returns the settings it read with, defaults filled in (`SourceSchema.read_options`).
- **Target options:** a destination's per-pipeline choice beyond where it writes (Snowflake's `names`) is a property of its `target_schema` other than `namespace` and `table`:
  - stored in `target_config` beside them, checked and set on the instance (`target_options`, defaults filled in) by `validation.apply_target_options` before `connect()`, by the executor, create and pre-flight;
  - fixed once the pipeline exists, as its target is;
  - `x-names` marks the naming choice, whose `upper_snake` rule (`connectors/names.py`) the SPA repeats (`web/src/lib/names.ts`), tied by `names.contract.json`, which `tests/connectors/test_names.py` writes.
- `connect()` calls `endpoints.check_endpoint` first. It refuses link-local and unspecified (`0.0.0.0`, `::`) addresses, the cloud platform addresses in `_METADATA`, any of those carried inside an IPv6 address (`_reaches`), and the control-plane server, whose addresses it reads from `FERRYMAN_DB_URL` as the driver does (`_database_hosts`) and never takes as "none" when they don't resolve; destinations may use the control-plane server only under `FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION`, and never its schema. Every connect is bounded by `CONNECT_TIMEOUT_SECONDS`.
- A PostgreSQL connector calls `pg_server.check_server` on every connection it opens, the CDC replication connection too, before sending anything else on it (#336): the server is the control plane's when an advisory lock the connection takes shows in `pg_locks` through Ferryman's own, or when both report one `system_identifier` (a replica, a restored copy). A server that won't give its identifier is judged by the lock alone; a control plane that can't be reached fails the connect, retried. Never decide it from an address, and never open a PostgreSQL connection for a connector without it.
- Connect to the address `check_endpoint` returns (`Endpoint.address`), never to the name again: Postgres passes it as libpq's `hostaddr` beside `host`, and HTTPS goes through `endpoints.PinnedHTTPS` with `NoRedirects` (alert sends) or `endpoints.pinned_pool` (Blob Storage, urllib3, redirects off). An unresolvable host raises `UnresolvedHost` (retryable, not `CONFIG_ERROR`). SQL Server is the documented exception: Azure SQL refuses logins made to an IP address. So are Delta reads and writes, which delta-rs makes itself to `<account>.blob.core.windows.net`, with the endpoint and `use_emulator` set and `skip_signature` when there is no credential (`blob.delta_options`), Cosmos DB, whose SDK connects to `<account>.documents.azure.com` with endpoint discovery off (`azure_cosmos._client`), never a regional host, and Snowflake, whose driver connects to `<account>.snowflakecomputing.com`, the host checked, and uploads to the stage storage Snowflake's answers name.
- `SourceSchema` types are canonical Postgres names (`character varying`, not `varchar`), because they feed the destinations' DDL. They are the source's word and never go into SQL unchecked: the Postgres destination declares one only when the whole string is a built-in type (`_ddl_type`), else `text`; the others build their types from the numbers they parse out. A non-Postgres source translates them (`AzureSqlSource._sqlserver_to_pg_type`), and a non-Postgres destination maps them (`destinations/azure_sql._target_type`).
- A time with more fractional digits than Python keeps (SQL Server's seven) is an `ExactDatetime` or `ExactTime` (`connectors/base.py`): the value cut to microseconds, which compares, sorts and becomes a watermark as before, and its whole ISO 8601 `text`. The SQL Server source names `(7)` in the canonical type and selects such a column as style-121 text (`_read_columns`, `_exact_value`). A destination writes the text only into a column that keeps every digit (`exact_text`), any other the value, cut, never rounded, so a key written before stays the same key. Postgres holds such a type as its default 6 (`_held`).
- **Data loss** (#264, why: `docs/decisions/engine-data.md`): a destination's `lossy_columns(columns, key)` says from its type mapping alone, with no connection, which copied columns it holds less of (`DataLossKind`: a time's digits cut, a numeric rounded past its decimal's scale); `SchemaChanges.data_loss` adds what it found against the table (a SQL Server key column kept narrower, since it can't be altered). A new mapping that loses data adds a case there. Pre-flight returns them; create saves what the request accepts on the pipeline (`data_loss_acknowledged`, with who and when) without reading the source; a run stores what nobody accepted (`data_loss_unacknowledged`), read against the row's acknowledgements under its lock, never the run's copy, and writes as before; `POST /pipelines/{id}/data-loss/acknowledge` accepts exactly that list (409 otherwise). An acceptance covers the column, kind, both types and whether it is in the key (`data_loss.py`), and the audit detail names columns and kinds, never values.
- `pyodbc` is optional and imported inside `connectors/sqlserver.open_connection()`, the one way the SQL Server source and destination connect. `odbc_driver` is an allow-list. Brace-quote every free-text ODBC value (`_braced`).
- A SQL Server cursor's close and cancel never overlap: every statement runs on a `sqlserver.GuardedCursor`, whose close and cancel hold the connector's `_cursor_lock`, which `close()` takes too. pyodbc's `SQLCancel` from the heartbeat's thread and a close from the run's, on one statement handle, crash the process. Cancel a cursor once, never in a loop: unixODBC's `SQLCancel` frees the statement's errors with no lock, while `execute` may be reading them (#459).
- **Folders of files and Delta tables in an object store** (#424): the reading is `folder_source.FolderSource` and the writing `delta_destination.DeltaDestination`, over a store's REST client (`object_store.FileStore`), whatever the store. A store's connector subclasses them with its own connection, sign-in, delta-rs location (`_delta_location`, `_location`) and `store_name`, never a copy of their logic; a store with a change feed adds `file_discovery` to `folder_read_schema`. Azure Blob Storage's are below.
- **Azure Blob Storage** (`AzureBlobSource`, over `FolderSource`):
  - A stream is a folder, subfolders included, or `*` (`WHOLE_CONTAINER`), every folder and the container's top. The pipeline's `file_format` picks its files by extension, else the format most of them have, and `file_name_contains` by name. A `.json` file is one object, one row (`_json_object`). JSON and JSON Lines read with `json_columns: payload` are one `jsonb` column, `payload`, never sampled or typed. A folder with a `_delta_log/` is a Delta table, read only as `delta` (`_is_delta`), and a folder inside one is refused. A folder above one skips the table's files (`_tables`, `_in_table`); a container that is one isn't read whole. Only `list_streams` (`_LIST_LIMIT`), a level of the folder picker (`_LEVEL_LIMIT`) and setting a pipeline up (`_SETUP_NAMES`) are bounded, never a read's. CSV's delimiter, header row, quote and encoding are read options too, never connection settings. CSV is parsed with `strict=True` (`_dialect`): malformed quoting is `CONFIG_ERROR`, never rows read past it.
  - Every row gets `_file`, `_file_row` and `_file_modified_at`. Columns come from the newest `_SAMPLE_FILES`; a file that doesn't fit them is `CONFIG_ERROR` naming it.
  - `INCREMENTAL` follows only `_file_modified_at` (`SourceSchema.cursor_columns`) and reads with `If-Match`.
  - It reads from `_LOOKBACK` (10 minutes) before the newest file read so far under every write mode, less the files already read there, by name and ETag (`_unread`): the checkpoint's `discovery` keeps `newest`, which never moves back, and `seen`, each file with its `Last-Modified` while within `_LOOKBACK` of `newest` (`_seen`, `_place`). Measure both from `newest`, never the executor's watermark (this run's newest row). A file listed late (before a file already read in the read's `(Last-Modified, name)` order, so a tie counts) is read with every file after it in the window, in that order, and a capped run doesn't stop among them, so a key ends with the newer file's row; the feed's cut-off holds back only unread files, and the files already read are taken by their names (HEAD, through `_outside_tables`) when the feed leaves them out; one a replay reads past the cut-off (rewritten since) stays in `seen` but doesn't move `newest`. Never a settle window, and never a set of every file ever read. A run without the record (a restart, a refill) reads past a capped part's position, else from `_LOOKBACK` before the watermark; writes dedup on the key.
  - A folder of files has no change feed: its schema says `cdc=False` (`_schema_of`), so the wizard doesn't offer `CDC`; a Delta table's keeps the default.
  - A Delta table is read through deltalake: a full read with `DeltaTable.scan()`, which handles deletion vectors and column mapping. Its rows carry `_delta_version`, the version read, which is never a cursor. `INCREMENTAL` follows one of the table's own orderable columns (`_orderable`) with `scan(predicate=...)`: the engine's `>=`/`>` rule plus `IS NULL`, the name quoted and the watermark re-rendered as a literal of the column's type (`_cursor_predicate`), never pasted in. Never read a table's files ourselves. `CDC` reads the change data feed (below). A DeltaError is `CONFIG_ERROR`, an OSError a retried `ConnectionError`; neither message may carry a SAS, nor the rows delta-rs previews when one fails a table's checks (`_delta_reason`).
  - A read fetches up to `FERRYMAN_BLOB_READ_CONCURRENCY` files ahead on threads of their own, each whole up to `_PREFETCH_FILE_BYTES` (a larger one streams), and hands their rows on in listing order, never in the order fetches finish (`_fetched`). A capped read checks its cap before waiting on a file's fetch, and no fetching thread outlives the read.
  - The read takes the listing its `discover` made (`_listings`), never a second one.
  - A read's listing goes in ranges at once (`blob._RangeListing`, `startFrom`), as many as its concurrency: a range ends at the next range's first name, matched exactly, never at a name compared in Python's order, and a marker is sent without `startFrom`. A split point is only a guess for balance.
  - `discover` follows `discovery_mode` (`DiscoveryMode`, set by the API): `SAMPLE` for the wizard's schema and `/pipelines/validate` (one page of names, `SourceSchema.sampled` when cut), `SAVED` for the edit form (`pipeline_id` on the schema route: the latest checkpoint's `discovery` columns), and `RUN`, the default, for a run. Only `RUN` keeps its listing for the read. Whole-object JSON lists nothing outside `RUN`; every mode still checks the folder and the feed.
  - **Change feed** (`file_discovery: change_feed`, `connectors/changefeed.py`): an `INCREMENTAL` run finds its candidates in the account's feed, `BlobCreated` from its place's `from` less `_FEED_LOOKBACK` to `lastConsumable`, filtered as a listing's files are, then HEADs each for its properties; never trust the record's own. It takes only files before `min(lastConsumable - _FEED_SETTLE, Storage's time)`, except the files already read that a late file's replay takes (above), and lists the folder instead when there is no place or the feed's earliest segment is after the window.
  - Its place is the checkpoint's `discovery` (`{"from", "columns"}`, beside `seen`; a listing's `from` is when it started, `_Found.listed_at`): the executor sets `discovery_position` before `discover` and saves `discovery_checkpoint()`, and drops it on a restart, a new cursor and a refill. `from` never moves back except to a capped run's last file, or its cut-off when that is earlier. Only the latest checkpoint, in the readers' `(queued_at, id)` order, keeps its `discovery`: a run whose checkpoint is the latest drops `discovery` from the one before it, and one whose isn't saves none, in the SUCCEEDED transaction (`executor._keep_one_discovery`), since nothing reads another copy.
  - A blob in the archive tier (409 `BlobArchived`) is `CONFIG_ERROR` naming it, never retried. A directory of a hierarchical namespace, which List Blobs gives as a blob of no length (`ResourceType`), is never a file (`blob._is_directory`, in every listing and `properties`).
  - Requests share kept-open connections, one per request in flight (`_connection_pool`, `maxsize` the concurrency plus one), and retry connect failures, dropped connections, 408, 429 and 5xx with backoff and `Retry-After` (`_RETRIES`); never a refusal. A body read to its end hands its connection back; one left part-read is closed (`_Body`). A failure names only urllib3's cause, never its `MaxRetryError`, whose text carries the URL and the SAS (`_reaching`).
  - urllib3, pyarrow, deltalake and fastavro are the optional `azureblob` extra: urllib3 for every request, imported when a connection is made; pyarrow and deltalake only for Parquet and Delta, fastavro only for the change feed.
  - The REST client, the SAS and account parsing and delta-rs's sign-in (`delta_options`) live in `connectors/blob.py`, shared by the source and the destination (`destinations/azure_blob.py`, below); `_delta_reason` and `_tables` in `connectors/object_store.py`, for any store.
- **Amazon S3** (`S3Source`, over `FolderSource`, a source only, #424; why: `docs/decisions/engine-data.md`):
  - Path-style requests to `s3.<region>.amazonaws.com`, the one host `check_endpoint` checks and the pool pins, whatever the bucket; the region is checked (`s3.parse_region`) before it becomes a host. Never a host anyone sets, a redirect followed, or another partition's.
  - Every request is signed with Signature Version 4 by botocore's `S3SigV4Auth` (`_S3Service._signed`), over the path and query exactly as sent: quote them once, in `request`, and never let urllib3 or botocore encode them again. No keys means unsigned, for a bucket open to anonymous reads, which must be named on the connection.
  - A connection's own key is `access_key_id` and `secret_access_key`, both `x-secret`: `check_sign_in` requires every non-secret setting a cloud sign-in replaces, and anonymous access needs neither. Half a key is `CONFIG_ERROR` (`parse_keys`), never anonymous, and so is an id that isn't one by its form (`cloud.ACCESS_KEY_ID`), named by neither: it goes into a header, and the HTTP client's refusal of a bad header carries its value.
  - A cloud credential gives keys, not a token: `secrets.resolve_connection` sets `cloud_keys` and `renew_cloud_keys` (`cloud.s3_keys`, `cloud.AwsKeys`) in place of `cloud_token`. A role's keys are renewed five minutes before they expire and once when S3 says they have (`_EXPIRED`); a key of the credential's own never is. delta-rs keeps the keys it opened a table with.
  - A missing bucket, one in another region (301, `PermanentRedirect`) and an archived object (`InvalidObjectState`, named) are `CONFIG_ERROR`; any other refusal is a retried `ConnectionError` naming S3's code, never a key.
  - Listings ask for `encoding-type=url` and decode names with `unquote_plus`; a continuation token is sent back as given. One page of 1,000 after another: `ranges` is Azure's.
  - A Delta table's URI is `s3.delta_uri`, the folder percent-encoded: unencoded, a `#` or `?` in it made delta-rs open the folder before it, another table. A folder with a space or a `%` is `CONFIG_ERROR`, since delta-rs encodes those again and asks for a folder that isn't there. Never build the URI by hand.
  - `delta_options` refuses (`CONFIG_ERROR`) a connection's own key while `AWS_SESSION_TOKEN` is in the environment: delta-rs would send the two together.
  - With no bucket named, `connect`'s probe lists the account's buckets, and a 403 there carries the "set Bucket" hint (`_cant_list`), as `list_namespaces`' does.
  - delta-rs's sign-in is `s3.delta_options`: the region, the endpoint and path-style set so the environment can't move them, `aws_skip_signature` without keys. It is given the keys the REST client holds now (`_S3Service.keys()`), never the ones `connect()` was given. Its reads are tested against `tests/connectors/s3_server.py`, FakeS3 in a process of its own: `load_cdf` holds the interpreter's lock while it waits, so a server on a thread of the test's process never answers it.
  - No change feed: `read_schema` is `folder_read_schema()` without `file_discovery`.
  - botocore is the `aws` extra and urllib3, pyarrow and deltalake the `azureblob` extra; the images install both.
- **Azure Cosmos DB** (`AzureCosmosSource`, NoSQL API, a source only; why: `docs/decisions/engine-data.md`):
  - A stream is a container, the namespace its database. Every row is `_partition_key`, `id`, `_ts`, then the document's top-level properties, Cosmos DB's own `_rid`, `_self`, `_etag` and `_attachments` left out. The key is `_partition_key` and `id` (`id` alone only in a container partitioned by `/id`, `has_unique_key`): `_partition_key` is the JSON array of the partition key paths' values, `{}` for a path the document lacks (`_partition_key()`).
  - `json_columns` (as Blob Storage's): `fields` types the columns from the newest `_SAMPLE_DOCUMENTS` by `_ts`, every discover; a document outside them with another property, or a value that doesn't fit, is `CONFIG_ERROR` naming it. `payload` is each document whole, sampling nothing.
  - The SDK's floats become `Decimal(repr(f))` (`_decimals`) before typing, so `json_values` types and writes them as a JSON file's numbers.
  - `INCREMENTAL` follows only `_ts` (whole seconds) and always reads `>=` the watermark, whatever the write mode; writes dedup on the key. A query has no snapshot, so it reads only `_ts <` the service's time when it began less `_SETTLE_SECONDS` (`_server_second`): a document changed between pages is the next run's, never stamped below the watermark. No CDC and no row cap.
  - `_partition_key` is `json.dumps` of the raw values, never `_json_text`, which drops U+0000 and would merge two keys. Its paths are split by the SDK's own `azure.cosmos._base.ParsePaths` (`_segments`), which keeps a quoted segment holding `/` whole; it is private, so an SDK upgrade that moves it fails the tests.
  - A 404 is `CONFIG_ERROR`; any other refusal a retried `ConnectionError` naming the status, never the key (`_requests`). The client reads the account as it is made, so `connect` signs in there.
  - A cloud credential's token goes through `_Token` (the SDK's `TokenCredential`), renewed through `renew_cloud_token` as Blob Storage's; it is for the account's own audience, falling back to `https://cosmos.azure.com/.default` on `AADSTS500011` as the SDK does (`cloud.cosmos_token`).
  - `azure-cosmos` is the optional `azurecosmos` extra, imported when a connection is made; the API and worker images install it.
- **MySQL / MariaDB** (`MySqlSource`, a source only, #424; why: `docs/decisions/engine-data.md`):
  - A stream is a table or view of the connection's database, or the pipeline's (`namespace_key` `database`). One connector reads both servers; branch on `_maria` only for what one of them lacks.
  - Every connection, the binary log reader's too, is made by `_open`: the driver with `defer_connect` and a socket of ours to `Endpoint.address`, the name kept for the certificate check. Never `pymysql.connect` to the name. The sign-in reads under `CONNECT_TIMEOUT_SECONDS`, lifted once it is done. PyMySQL stays at 1.2 or later, where `preferred` encrypts and a required TLS never falls back.
  - The session is UTC (`SET time_zone`), so a `timestamp` reads as its instant; `datetime` has no zone.
  - Types go through `_mysql_to_pg_type`: `tinyint(1)` is `smallint`, never `boolean`; unsigned `bigint` is `numeric(20,0)`; `char(n)` is `character varying(n)`. A `TIME` outside one day and a zero date are `ServerText`.
  - A value from the binary log becomes the value a query returns (`_Column.logged`, then `read`): a new type gets both, and a case in `test_a_change_carries_each_value_as_a_snapshot_reads_it`.
  - Rows are read with an unbuffered cursor (`SSCursor`), never the driver's default, which reads the whole table first.
  - A refused sign-in (`_ER_ACCESS`) is `CONFIG_ERROR` with the server's words, which name the user and host, never the password. A read that fails on a value the table holds is `_unreadable`, raised `from None`.
  - `cancel` is `KILL QUERY` from a connection of its own, and shuts the log reader's socket.
  - A capped read orders by (cursor, key), NULL cursors first, and resumes with a row comparison; an `ENUM` or `SET` among them is ordered and compared as text (`CAST … AS CHAR`), never one by number and the other by text.
  - `sslmode` is MySQL's five; the verifying two use the host's trust store. No CA on the connection, and no cloud credential.
  - PyMySQL and `mysql-replication` are the optional `mysql` extra, imported when a connection is made; the API and worker images install it. Its tests run on `mysql:8.4` and `mariadb:11.4` containers (`mysql_config`, `mariadb_config`).
- The JSON typing shared by Blob Storage and Cosmos DB (`_json_type`, `_wider`, `_fit`, `_json_text`) lives in `connectors/json_values.py`.
- **Streams and namespaces:**
  - A stream is a bare table name in the connection's namespace. A dot is part of the name; there is no `schema.table`.
  - Never name "schema" outside a connector: namespaces go through `namespace_key`/`namespace_label`/`default_namespace`, and `namespace_separator` joins one to a stream for display (`.`, or `/` for a container), published on the catalog's `namespace` and on `reads_from`/`writes_to`.
  - The pipeline's choice is `read_config.namespace`, applied with `validation.apply_namespace`.
- `stream`, the two connections, `target_config` and `read_config.namespace` can't change on update (400, `pipelines._refuse_a_moved_route` and `_kept_namespace`; sent as stored, they pass). Two pipelines writing the same effective `(namespace, table)` in one database, through one destination connection or several that reach it (`api/places.same_database`), are refused on create and `/pipelines/validate` (409), never at run time; the wizard's taken tables (`/connections/{id}/targets`), the drop-table guard and each connection's opaque `database_key` (`connections._database_key`) follow the same rule. The same goes for `max_name_bytes` and `max_name_chars` (`validation.check_name_lengths`; the copied columns' names too, `check_column_names`, on every run and at pre-flight), and for a table name the destination's `target_schema` refuses (`validation.check_target_table`, its `pattern` explained by `x-pattern-hint`): older pipelines keep running.
- A connection edit locks its row, checks access again on it, and works out what it moves from settings read under that lock, then locks the pipelines it moves before deciding which restart (`_lock_pipelines`; a pipeline edit and a restart request lock the pipeline row too); pipeline create locks both its connections before the route checks access to them (`pipelines.lock_connections`). Before checking that a place is free, create and an edit that moves a destination take `places.lock_database` (a transaction advisory lock on the organization and database): never check `others_writing` for a save without it. One that moves where its pipelines read or write (`places.moved`: another database, compared with `database_of(..., exact=True)`, which folds only the host, or another namespace by the connection's own default) restarts each one that isn't FULL_LOAD from the beginning in the same transaction (`because: connection`, which the restart API won't cancel or replace with a past run), clears every moved pipeline's `columns_not_in_source` and `backfill` and sets its `moved_at`, needs `pipelines:update`, is refused while one has a run in progress, when a moved pipeline would land on a place create refuses, or when a pipeline naming its own namespace could no longer run (`_check_namespaces`), and drops every moved source pipeline's slot on the old database after the commit, best effort, warning only for the CDC ones (`connections._drop_old_slots`; only for a connector that keeps slots, and never for a move within one database, whose next run takes the slot back). Sent `confirmed_restarts`, it is refused unless it restarts exactly those. `PATCH /connections/{id}?dry_run=true` runs every check and returns what it would restart, saving nothing: the SPA asks it before every save.
- Two places in one database are compared only through `places.same_place`, as that database compares names: a connector whose database takes names differing only in case for one table sets `names_ignore_case` (SQL Server), published on the catalog for the wizard.
- **Columns copied** (#210): `read_config.columns` names the columns a pipeline copies, None for every one, a column the source adds later included. It always holds the key and, for `INCREMENTAL`, the cursor (`validation.validate_chosen_columns`, at create, edit, pre-flight and every run); pre-flight refuses a name the source lacks (`chosen_columns_problem`), while a run takes the chosen columns the source still has. The executor stages only those (`_copied`) and drops any other a record carries, so a destination never writes a column left out: its values stay, and a row inserted from then on has none. A column left out is never `no_longer_in_source`. Blob Storage's `json_columns: payload` takes no list.
- `validation.effective_target` is the only place that works out where a pipeline writes, and `effective_source`/`effective_namespace` where it reads. Don't re-derive either.
- **Secrets:**
  - Only `x-secret` fields resolve `kv:` refs (`secrets.resolve_config`).
  - Resolved config is never stored or returned.
  - The API never accepts a client-chosen ref (`api/connections.py:_store_secrets`).
  - Changing any non-secret field requires re-entering every secret.
  - A secret leaving its connection is deleted.
  - `EnvSecretResolver` refuses `FERRYMAN_SECRET_KEY`.
  - `DbSecretResolver` is tenant-scoped: another tenant's secret reads as missing.
  - An undecryptable secret is a `CONFIG_ERROR`, re-raised by the chain, never hidden by a fallback.
  - `FERRYMAN_SECRET_KEY` is a key list: build the cipher only through `secrets.build_fernet`/`secret_keys` (the first key encrypts, any decrypts), never `Fernet(settings.secret_key)`. Build it once at startup so a malformed key stops the process.
  - `Settings` keeps `hide_input_in_errors`: without it a bad setting logged every `FERRYMAN_*` value, secrets included. Its `ValidationError.errors()` still holds the input, so never log that.
  - `ferryman-rotate-secrets` rewrites a row only with a guarded update on the ciphertext it read, so a secret re-entered mid-run keeps its new value.
  - A cloud credential's secret lives in `secrets` and is never returned. It goes only to the fixed Microsoft Entra host or to AWS, never to a host anyone sets, so only a changed client or access key id needs it again (`cloud.identity_changed`), not every setting as on a connection.
- **CDC slot cleanup** names the slots it drops (`drop_slots`), never sweeps by prefix: only those of pipelines in `pipeline_slots` (every pipeline this deployment made, written by create, kept after delete) that no CDC pipeline of any tenant reads (`slots.unused_slots`). Another deployment's slots on the same database look the same, and tenants share databases.

## Writes (why: `docs/decisions/engine-data.md`)

- Every write dedups on the pipeline's primary key with `ON CONFLICT (pk)` (SQL Server and Delta: below):
  - MERGE and CDC upsert;
  - APPEND and REPLACE use `DO NOTHING`.
- No mode may produce a duplicate on a retry. A primary key is required and must be unique and NOT NULL at the source (`validate_source_primary_key`).
- **Staging:**
  - The staging table is `staging_table_name(pipeline_id)`: business columns plus `_dr_extracted_at`, `_dr_operation`, `_dr_absent` and `_dr_seq`.
  - A column is data if and only if it doesn't start with `_dr_`.
  - Staging is always nullable.
- **The final table** holds business columns, `_extracted_at`, and the curated columns its pipeline writes (`curated_columns`, with the run's `run_id`, set by `validation.apply_curated_columns` before `prepare_staging_table`): `_deleted_at` only under `SOFT_DELETE`, and the lineage columns it chose (`lineage_columns`: `_run_id`, `_first_seen_at`). Their names are `base.CURATED`, in the table by `curated_name` (Snowflake's upper case keeps the underscore). One the table already has and the pipeline doesn't write is kept, never written, never in `not_in_source`, and reported in `not_written` (the pipeline's `columns_not_written`). `_run_id` is written wherever `_extracted_at` is; `_first_seen_at` only on insert. A run id goes into a statement only as `uuid.UUID(...)`. Source columns named `_extracted_at` or `_deleted_at`, or starting with `_dr_`, are a `CONFIG_ERROR` whatever the pipeline writes; a lineage name only while it is written (`reserved_columns`). A lineage column the pipeline writes that the table already has as another type (a source's own, copied while it was off) is a `CONFIG_ERROR` from `prepare_staging_table` (`base.refuse_lineage_type`), never altered, dropped or written (#455).
- `write_staging` uses COPY with the hand serializer `_copy_field`; a value COPY refuses is a `PipelineConfigError` naming its column (`_copy_failed_column`), raised `from None`, never Postgres's message, which carries the value:
  - `JsonText` and `ServerText` are written verbatim;
  - a value Python's type can't hold exactly (an infinite or BC date, an interval, a built-in range, a time of `24:00:00`) leaves the Postgres source as `ServerText` (`_register_lossless_types`), never as psycopg2's object;
  - JSON is never decoded and re-encoded;
  - U+0000 is dropped.
- **Schema mirroring:**
  - Add columns and widen compatible types; a narrowed source type keeps the wider column.
  - An incompatible type change follows the pipeline's `type_change` (`TypeChangePolicy`): `STOP` is a `CONFIG_ERROR` naming the fix; `REBUILD` converts in place only when every stored value converts and back unchanged (never into `char(n)` from another type, under `TimeZone` UTC), else renames the column `<col>_before_<yyyymmdd>` (`_kept_name`) and adds it anew.
  - A rebuild's markers are column comments (`_REFILLING`, `_KEPT`; on SQL Server an extended property named `DataRoute`; on Delta the column's metadata key `dataroute`), committed with its DDL, never control-plane state. They keep the product's old name: they are stored on users' tables. A run that finds a refilling column reads in full (`executor._full_read`); the merge fills it where NULL and clears the marker in its own transaction (`_refill`), and a CDC change batch never does.
  - Never rebuild a primary-key column, nor on Postgres one a view, a generated column, a trigger or a policy reads (`_dependent`): a rename would leave it on the old values.
  - `prepare_staging_table` returns `SchemaChanges`; the run records them (`schema_changes`, plus `no_longer_in_source` for a column that just left) and the pipeline its `columns_not_in_source`.
  - Never drop a column or mirror defaults or CHECKs.
  - A PRIMARY KEY from an earlier key that could refuse rows the pipeline's key allows (its columns don't include all the key's, or one that left the key must now take NULL) is dropped in the prepare transaction, before the columns are reconciled, and recorded as `key_replaced`; one a foreign key depends on is a `CONFIG_ERROR` (Postgres and SQL Server `_replace_conflicting_key`; SQL Server checks first, never a failed `ALTER` mid-transaction). Ferryman's own unique index on other columns than the key goes the same way (`_drop_stale_key_index`).
  - Postgres: while a key column of the final table can hold NULL (its primary key replaced), a staged row with no value in one is a `CONFIG_ERROR` before the upsert (`_refuse_null_keys`): the unique index takes any number of NULLs, and `ON CONFLICT` never matches them.
  - A target name held by anything but a table, a deferrable constraint on the key and a partitioned table whose key lacks its partition columns are each a `CONFIG_ERROR` from `prepare_staging_table` (Postgres), never the database's own error retried.
  - NOT NULL follows the source, except on added columns and primary-key columns, never dropped from an identity column, and on a column whose final table has NULLs in it, which waits for a run to fill them.
- **SQL Server destination** (`destinations/azure_sql.py`):
  - Staging is all `nvarchar(max)`, written with `fast_executemany` and every parameter sized unbounded; the merge converts each column with `CONVERT` and an explicit style (`_style`), never typed staging.
  - No T-SQL `MERGE`: an `UPDATE` from the deduped rows (`#dr_latest`), then `INSERT … WHERE NOT EXISTS`, in one transaction.
  - A text key column is `nvarchar(450) COLLATE Latin1_General_100_BIN2` (`_KEY_COLLATION`); a value past a column's length is refused (`_check_lengths`), never cut, and a key past its index (error 1946) is a `CONFIG_ERROR`. A column that joins the key after the table was made takes that form (`_make_key_column`: unbounded text or binary to the key's length, a widened source type, any text to the key collation); one already holding longer values, or changing type otherwise, is a `CONFIG_ERROR`. The old key's drop, the key columns' form and the new unique index are one step with no commit inside it (`_take_key`), before any column is reconciled, since a rebuild commits.
  - A value that doesn't convert names its column (`TRY_CONVERT`), never SQL Server's message, which carries the value; SQL Server reports some failed conversions as a `ProgrammingError` (NaN into `float`, error 8114), handled as a `DataError` is. Every `PipelineConfigError` raised in an `except` is raised `from None`, so the stored traceback doesn't carry the driver's message either.
  - Unicode text holds a code page's, never the reverse (`_is_widening`): an existing `varchar` or `char` column the pipeline copies is widened to `nvarchar` of the longer length (`_unicode_of`, never `nchar`). A key column can't be altered and is kept: its length is checked in bytes (`_check_lengths`) and a character it can't store is refused (`_check_characters`). Into a `varchar`, put the column's collation on the value before `CONVERT` (`_convert`), never only after: the conversion uses its input's code page.
  - The staging lock is `sp_getapplock` with `@LockOwner = 'Session'`, released in `close()`.
  - A failed `ALTER COLUMN` rolls back the whole transaction, savepoints included. Never catch one mid-transaction and carry on: commit first and attempt it alone (`_rebuild`), or raise (`_alter`).
- **Delta destination** (`delta_destination.py`, a Delta table in a container's folder; `destinations/azure_blob.py` on Azure Storage):
  - Staging is a local Delta table in a directory of the run's own under the temp directory, held by an `flock` until the run lets it go; `cleanup_stale_staging_tables` removes only one whose lock it can take (`connectors/local_staging.py`, which Snowflake's files use too). Never stage in the storage account.
  - Values are typed when staged (`_value`): a decimal is rounded to its scale half away from zero, in a context wider than 38 digits (`_WIDE`). A value that doesn't fit names its column, never the value.
  - Each run's write is one commit: `DeltaTable.merge` from the deduped stage (`QueryBuilder`, `ROW_NUMBER`), or one overwrite for `REPLACE`; a change batch's `TRUNCATE` is "delete when not matched by the source" in that commit.
  - `CommitFailedError` (another writer committed first) is FAILED and retried. Catch it before `DeltaError`, its base class, which is `CONFIG_ERROR` (`_writing`).
  - A widening or a rebuild rewrites the whole table in one overwrite, every change of the run in it, streamed through `QueryBuilder`. Never read a table's dataset while writing it: delta-rs nests its runtime and panics.
  - An exception raised inside batches delta-rs consumes comes back as a `DeltaError` with a traceback: feed batches through `_Feed`, which raises the original.
  - Parenthesize every DataFusion condition: it reads `a IS DISTINCT FROM 'x' AND b` as `a IS DISTINCT FROM ('x' AND b)`.
- **Snowflake destination** (`destinations/snowflake.py`, #423; why: `docs/decisions/engine-data.md`):
  - Staging is a temporary table and a temporary stage of the run's session, every column `VARCHAR`: rows go to a JSON Lines file of text values on the worker's disk (`_staged`, by the source column's type), uploaded (`PUT`) every `_SPOOL_BYTES` and copied into the table in one `COPY INTO` when the merge begins (`_flush`); never a round trip per batch. The files wait in a locked directory of the run's own (`local_staging`), which `cleanup_stale_staging_tables` removes once no run holds it; Snowflake's temporary objects go with the session, and `drop_staging_table` drops only what this instance made.
  - A value is staged as a snapshot reads it, whatever CDC carried: an array literal is parsed (`_pg_array`), a `bytea`'s `\x` dropped, and an array or JSON keeps its numbers and documents (`_json`, never `json.dumps(default=str)`). A value past Snowflake's sizes (`_MAX_VARCHAR`, `_MAX_BINARY`) is a `CONFIG_ERROR` naming its column before it is staged.
  - Inserts are a `MERGE … WHEN NOT MATCHED`, never `INSERT … WHERE NOT EXISTS`: no constraint refuses a second row for a key, and only a MERGE waits for another session's on the table.
  - Every write commits through `_commit`, which rolls back a run canceled between statements; `cancel()` takes the same lock, so a cancel comes before the commit or after it. Sessions set `OPT_OUT_ERROR_LOGGING`.
  - A JSON number is written without an exponent (`_plain_numbers`): `PARSE_JSON` makes one with an exponent a DOUBLE. A date or time CDC carries as text inside an array, or in a `timetz` column, is written as a snapshot's (`_clock`), a zoned one in an array in UTC.
  - Reserved names (`_dr_` in any case, the curated columns by the names the table has) are `name_problems`, so pre-flight finds them.
  - The table's declared primary key records that it was checked: one whose declared key isn't the pipeline's is checked for duplicate key values (`CONFIG_ERROR`) and then declared (`_take_key`). Every column but the key's and `_extracted_at` is nullable.
  - A rebuild marks the old column before renaming it and adds the new one with its mark in the same statement, so a run that stops between them is finished by the next (`_kept_for`).
  - The merge converts each column to the table's type (`_convert`) into a temporary table of the run's own (`_dr_latest_<id>`), one row per key by `MAX_BY(..., _dr_seq)`; a value that doesn't convert names its column through the `TRY_` forms, raised `from None`, never Snowflake's message, which carries the value. The merge's statements run in one `BEGIN … COMMIT`; DDL commits by itself, so every schema change happens in `prepare_staging_table`.
  - The session is UTC with `QUOTED_IDENTIFIERS_IGNORE_CASE` off (`connect`), whatever the account says. Every name is quoted (`_qi`), Ferryman's staging columns excepted, which Snowflake holds in upper case.
  - Every `SHOW … IN SCHEMA` names the database (`_in_schema`): `SHOW COLUMNS` refuses a schema alone.
  - A type changes in place only by widening (`_widening`: a longer `VARCHAR`, a `NUMBER`'s precision); `REBUILD` always keeps the old column and adds the new one.
  - `connect` sets `SNOWFLAKE_DISABLE_PLATFORM_DETECTION=true` unless the operator set it: otherwise the driver asks the cloud metadata services what it runs on.
  - `snowflake-connector-python` is the optional `snowflake` extra, imported when a connection is made; the API and worker images install it.
  - A marker is cleared by setting its key to `""` after the commit that filled the column (`set_column_metadata` merges, so `{}` clears nothing).
  - NOT NULL isn't mirrored: key columns are NOT NULL, the rest nullable. One that leaves the key with an edit is made nullable (`drop_column_not_null`, or in a rewrite's schema); one that joins it stays nullable.
  - A staged row with no value in a key column is a `CONFIG_ERROR` before every write, naming the column (`_refuse_null_keys`): `t.k = s.k` never matches NULL, so it was inserted again on every run. The stage is local, so the check always runs.
- `WriteResult` counts are `None` when unknown, never a guessed zero. Skipped is staged less written in both writes: a change batch's is its events less the rows inserted, updated, and removed by a delete event, never less the rows a truncate or a snapshot's absent keys removed. "Updated" means changed: under `MERGE` and in a change batch, a staged row the table already holds with every value the same is never written, and keeps its `_extracted_at` (Postgres `_unchanged`, left out of the upsert, never a `DO UPDATE … WHERE`, which still locks the row; SQL Server and Delta `_differs`). Compare as the column stores it, never as its collation or `=` does: Postgres by text for a type with no default btree ordering and for an interval, by text under `"C"` for anything collatable; SQL Server text by bytes and a `datetimeoffset` with its offset. Three kinds are compared by value on purpose, on every destination: a `numeric` (`1.0` is `1.00`), a float (`0.0` is `-0.0`) and, on Postgres, `jsonb` (`{"a": 1.0}` is `{"a": 1.00}`). A row marked deleted that comes back counts as changed. A Delta merge that changes nothing makes no commit.
- **The strategy matrix** (`validate_capabilities`, mirrored in `api/catalog.py` and the web contract):
  - REPLACE requires FULL_LOAD;
  - HARD_DELETE requires FULL_LOAD or a change read (`enums.CHANGE_READS`: CDC, CHANGE_TRACKING), never INCREMENTAL;
  - SOFT_DELETE requires FULL_LOAD or a change read, and MERGE. A change batch's delete marks a row the table has, never inserts one, and a truncate or a full snapshot marks rather than removes;
  - a change read requires MERGE. Test a change read with `in CHANGE_READS`, never `== CDC`, except for slots.

  Check the matrix before adding a combination.
- **Empty-snapshot guard:** an empty stage under a mode that removes rows, onto a non-empty table, raises FAILED (`_refuse_an_empty_snapshot`): `merge_to_final`'s, and `apply_changes`'s under `full_snapshot`, where a stage of only deletes and truncates is empty too.

## CDC and incremental reads (why: `docs/decisions/engine-cdc-incremental.md`)

- CDC is wal2json format-version 2 with `numeric-data-types-as-string` and a server-side `add-tables` filter (`_wal2json_name` escaping). One slot per pipeline: `dr_slot_<id.hex>`.
- **Delta CDC** (`AzureBlobSource`) reads `load_cdf(since + 1, version)`, its checkpoint `{"version": …}`; the executor passes the whole checkpoint in the CDC state (`checkpoint`).
  - Never on a table with deletion vectors or column mapping, or without its feed on (`_change_feed_problems`): checked at pre-flight (`cdc_prerequisite_problems(stream)`) and on every run.
  - Read the whole range before yielding a row, by version with deletes first, preimages dropped except a key an update moved a row off, which becomes a delete of it (`_left_keys`); changes that can't be read (a DeltaError, a vacuumed file) mean a full read, as a re-snapshot.
- **MySQL and MariaDB CDC** (`MySqlSource._extract_cdc`) reads the binary log by file and position, its checkpoint `{"file", "pos", "server"}`. No slot, and no GTID.
  - Never pass the reader `is_mariadb`: it then ignores the file and position and replays the whole log.
  - Read the log's end before the snapshot, and again before the changes: a run stops at the first commit at or past that end, or after `_CDC_DRAIN_TIMEOUT`. It checkpoints the highest place received, and a place only at a commit or a new file, never inside a transaction.
  - Re-snapshot when the checkpoint has no place, names another server (`_server`), a file `SHOW BINARY LOGS` no longer lists or a position past that file's size (`_replays_from`).
  - Its prerequisites (`cdc_prerequisite_problems`: `log_bin`, `binlog_format = ROW`, `binlog_row_image = FULL`, `binlog_row_metadata = FULL`, no `binlog_row_value_options`, `REPLICATION SLAVE` and `REPLICATION CLIENT`, a table) are refused at pre-flight and on every run. An event without column names is `CONFIG_ERROR`, never rows with guessed names.
  - A `TRUNCATE` is parsed from the logged statement, its comments taken out first (`_truncated`, `_without_comments`); the replication client's id is the pipeline's (`_server_id`).
  - Never pass the reader `only_events`: it matches a class exactly and drops the rest silently (a partial update, a logged `LOAD DATA`). The loop takes every event, and an event it doesn't know saves no place.
  - A place is saved only between transactions (`open_transaction`), never at a statement inside one, and a run is out of time only once past where it began.
  - The reader is `mysql-replication`, which drops what it can't decode: keep `filter_non_implemented_events=False`, and a compressed event (`_COMPRESSED_EVENTS`) is `CONFIG_ERROR` that saves no place. `binlog_transaction_compression` and `log_bin_compress` off are prerequisites too.
  - The reader's `None` is NULL only when its `none_sources` says so (`_logged`): an empty `SET` is `''`, and a date it can't build, a column a row image left out and a partial JSON update are each `CONFIG_ERROR`, never NULL.
  - Never tell a missing column name by the name alone: read the table map's `column_name_flag`.
  - Rows for the table inside an XA transaction, and a statement-logged change that names it outside its string literals (`_DML`, a `WITH` and a logged `LOAD DATA` included, `_loads_into`), are each `CONFIG_ERROR` that saves no place: the first may yet roll back, the second has no rows.
- **SQL Server `CHANGE_TRACKING`** (`AzureSqlSource._extract_changes`), its checkpoint `{"version": …}`:
  - Version check, current version and `CHANGETABLE(CHANGES …)` in one snapshot transaction, begun by hand with autocommit on (with it off the driver has a transaction open already: error 3951); READ COMMITTED and autocommit off set back after. No version, or one below `CHANGE_TRACKING_MIN_VALID_VERSION`, means the paged full read, its version taken first.
  - Its prerequisites (`cdc_prerequisite_problems`) are refused at pre-flight and on every run, each message carrying the T-SQL that fixes it, names filled in. Never run DDL on a source.
  - The pipeline's key is columns of the table's primary key: a delete carries only that.
- **Stopping and checkpoints:**
  - A run stops on its own logical-message marker, never on an idle timeout.
  - It checkpoints the highest position received, never one read up front.
  - Before it reads the slot's position, a drain waits a bounded time for the slot to read inactive (`_wait_for_slot`, `_CDC_SLOT_WAIT`), then carries on regardless: a held slot fails `START_REPLICATION` with the server's `ObjectInUse`, retried, never `CONFIG_ERROR`. Never read `confirmed_flush_lsn` before that wait, and never wait or retry for the slot in a test.
- Re-snapshot whenever the slot can't replay from the checkpoint: no LSN, a missing slot, or `confirmed_flush_lsn` past the checkpoint. Never key this on `lsn is None` alone.
- **Event handling:**
  - A key-changing UPDATE emits a DELETE of the old key first. The key is the pipeline's, passed in the CDC state (`key_columns`), never every column of `identity`, which under `REPLICA IDENTITY FULL` is the whole row.
  - TRUNCATE is a keyless record.
  - Unchanged TOASTed columns are filled at parse time.
- **INCREMENTAL:**
  - The boundary is `>=` for MERGE/REPLACE and `>` for APPEND, reading `(c <op> :w OR c IS NULL)`. Blob Storage is its look-back less the files already read (above).
  - The watermark is serialized and checked before the merge, and saved only on success.
  - A `ServerText` value never becomes a watermark.
  - A watermark the cursor column can't take (its type changed) is a `CONFIG_ERROR` naming its kind (`json_values._kind`), never the value: Postgres `_check_marks` (cast alone to the column's `format_type` before the read, a capped run's position too; a kind the column can't be compared with at the cursor's `DECLARE`, so a view's own failure there stays `_unreadable`), SQL Server `_check_fits` (cast to the column's declared type, `_declared_type`; a capped run's position too), MySQL `_Column.mark` (a capped run's position too), Blob Storage `_watermark_time`, Cosmos DB `_since`, Delta `_cursor_predicate`.
- **Capped runs** (`Pipeline.max_rows_per_run`, INCREMENTAL only, `validate_row_cap`):
  - every capped read is in (cursor, key) order, first run included, and resumes strictly after the last row's (cursor, key), never at the watermark alone;
  - the source gets `row_limit`, `key_columns` and `resume` in its state and returns `resume_position()`; a source that can't stop at a row count says so in `row_cap_problem`;
  - `resume` is used only on the same cursor and key and with no restart pending; a refill read (`_full_read`) is uncapped;
  - a read that doesn't carry on from a checkpoint's `resume`, or restarts from a run that had one (`restart_from.partial_watermark`), reads at the watermark again whatever the write mode (`inclusive`, `partial_watermark`);
  - `Pipeline.backfill` commits with the run's SUCCEEDED, and the run that reads to the end clears it.
- **Restart** (`Pipeline.restart_from`, `restart_id`) replaces the checkpoint until a run succeeds:
  - it is cleared in the SUCCEEDED transaction, guarded on `restart_id`;
  - `from: run` is INCREMENTAL only;
  - an edit that would strand a pending `from: run` restart is refused (409);
  - a connection edit that moves the pipeline sets `from: start` with `because: connection` (above), replacing any pending one; that restart can't be canceled or replaced by `from: run`.

## Execution and concurrency (why: `docs/decisions/engine-execution.md`)

- **Stages:** QUEUED → CLAIMED → RUNNING → STAGED → MERGING → SUCCEEDED.
  - Terminal states: SUCCEEDED, FAILED, CANCELED, CONFIG_ERROR.
  - Extract into staging first; never touch the final table while extracting.
- **Claim and fencing:**
  - A claim is a status-guarded `UPDATE` plus a `RunClaim` insert and a fresh `claim_token`.
  - A connection's `max_concurrent_runs` is enforced in the claim: `run_limits.has_room` locks the run's limited connections in id order, then reads their limits again and counts the runs held through each (`HELD_RUN_STATUSES`), before the `UPDATE`. Never decide a claim on a count or a limit read before that lock. An edit that changes a limit takes the same lock (`api/connections.update_connection`), before it touches a run: a claim holds the lock and then updates its run. The worker's candidates and the scheduler's queue-age gauge take `run_limits.may_start()`, and a run's `waiting_on` reads the same counts (`api/runs._waiting`).
  - A connection that is not ACTIVE holds its pipelines (#484, `connection_state`): the scheduler's pass and `run_limits.may_start()` leave them out, the claim's `UPDATE` carries `~run_is_held()`, `trigger_run` refuses, and the SLA check leaves them out. Never write a pipeline's status for it. A new place that queues or claims a run takes the same condition. `cancel_queued(waiting_only=True)` cancels held queued runs too.
  - A run ended from outside its worker keeps its place until that worker lets go (#478): `cancel_run` and `ClaimHeartbeat.expire` set `releasing_until` and `releasing_token` (the claim ended) in the `UPDATE` that ends it (`run_limits.hold`, the stale-claim threshold, only for a run a worker held). The executor clears them matched on its own claim's token (`run_limits.let_go`), only after both connectors closed without raising, or at once when it finds its run canceled before it opened anything; the worker passes the token it claimed with (`execute(run_id, claim_token)`), and an execution whose row holds another token opens nothing. A new way to end a held run from another thread sets them too. A run still holding (`run_limits.holding`) is never purged, and its pipeline can't be deleted (409).
  - Every executor write to its run is `WHERE id AND claim_token` and an active status (`_set_run`). A mismatch means the claim was lost: write nothing more. Nothing after the SUCCEEDED commit may raise into the run's handlers.
  - Never fence on `worker_id`, and never assign a run's status through the ORM.
- The heartbeat beats from its own thread and connection for the whole of `execute()`. It also enforces the run time limit through `expire()`.
- **Terminal status:**
  - Delete the claim only after a terminal status is committed (`_finish` retries the write).
  - Every writer of a terminal status calls `alerts.record_run_finished` in the same transaction, inside a savepoint.
  - Writers today: `_set_run`, `ClaimHeartbeat.expire`, `reclaim_run`, `api/queued.cancel_queued`, `api/runs.cancel_run`, `jobs._cancel_pipeline_step`.
- **Failure classification:**
  - `PipelineConfigError` means `CONFIG_ERROR`, terminal.
  - Config checks run before `connect()`. The exceptions are the live-source checks in `validation.validate_source_stream` and the destination's `prepare_staging_table`.
  - Any other exception means FAILED, retried: a `BaseException` too (a Rust panic from a connector's library), only `KeyboardInterrupt` and `SystemExit` excepted.
- A run reads one pipeline config: the detached copy made at the start of `execute()`. Never read pipeline config through the session inside it.
- **Stopping and reclaiming:**
  - A reclaim (stale sweep, `startup_cleanup`) goes through `reclaim_run`, is fenced on the token it read, and counts as an attempt.
  - The sweep runs only once the scheduler has reached the database for half the stale threshold without a failed tick (`sweep_grace_seconds`): after an outage every claim is old, and each live worker gets one beat in first.
  - A graceful stop hands the run back to QUEUED without spending an attempt.
  - Cancel clears the token and deletes the claim. The heartbeat that finds its claim gone cancels the connectors' calls (`on_lost`), as a run past its limit does: the executor reads `lost` only between records.
- **Staging lock:**
  - The staging table is guarded by a session advisory lock until `close()` (Delta: a local staging directory per run, under an `flock`).
  - Cleanups go through `_housekeep`, where a failure is logged and never fails the run.
  - A successful run drops its own staging table.
- **Pipeline status:**
  - Transitions are explicit (`api/pipelines.py:_TRANSITIONS`).
  - DISABLED is a hard stop; the worker cancels a run claimed for a disabled pipeline, and one the scheduler queued (`scheduled_for` set) for a paused pipeline.
  - Delete disables and commits before any destination I/O, then rechecks under `FOR UPDATE`.
  - A run the scheduler queued (`scheduled_for` set) that no worker has claimed is canceled by pause, and, while not yet due (a retry waiting out its backoff), by delete, a behavior edit, a restart, a connection move and Run now, in their own transaction, before their "run in progress" check (`api/queued.cancel_queued`), always after locking the pipeline row: pipeline, then runs. Delete cancels in its last step (`_lock_and_recheck`), every one the scheduler queued, due or not: the pipeline is DISABLED by then. A manual run (`scheduled_for` NULL) never is, except one a paused or disabled connection holds, which those same edits, a restart, a move and a delete cancel with the waiting ones (`waiting_only=True`); a pipeline's own pause still leaves it.
- **Scheduler:**
  - Isolate each pipeline and each tick.
  - Derive a run's slot from state every scheduler sees, never from `now`.
  - A `TIME_OF_DAY` slot is `scheduler/times.next_time` after the latest of the pipeline's `created_at`, its `schedule_since` (set by the database's clock when an edit changes a `TIME_OF_DAY` schedule) and the latest run's `queued_at` and `scheduled_for`: never after `queued_at` alone, which a scheduler whose clock is ahead queues before the slot. A missed time is due at once, and several are one run. It is the earliest instant of the whole window, never of the first date that has one, and an edit moves `schedule_since` only when `times.same_schedule` says the schedule changed, never by comparing the dictionaries. Times are read with `fold=0` in the schedule's zone; `tzdata` is a dependency, so a zone never depends on the image.
  - A run's `queued_at` and a pipeline's `moved_at`, which is compared with it, are the database's clock (`db.session.database_now`), never the process's: the API and the scheduler both queue runs, and "the latest run" is read in that order.
  - Treat only a unique violation as a lost race.
  - Retries own a failed pipeline until `attempt > max_retries`.
  - `evaluator.upcoming_run` is the one rule for what runs next. A SUCCEEDED run whose checkpoint has a `resume` is followed at once (`continue`), whatever the schedule, while the pipeline is ACTIVE, no restart is pending and the run was queued since the pipeline's `moved_at`.
- **Database guards:** the database enforces one active run per pipeline (`uix_pipeline_runs_one_active`) and one run per slot. The API and scheduler checks only give the friendly answer.
- **Per-tick cost:** keep it to one indexed latest-run query per pipeline. Never a scan of run history: the SLA check's latest success has its own partial index (`ix_pipeline_runs_succeeded`). The API's lists follow the same rule (`api/pipelines._latest_runs`): never rank or scan the run history to find each pipeline's latest run.

## Jobs and SQL steps (#213, #431; why: `docs/decisions/engine-execution.md`)

- A job is ordered steps (`jobs`, `job_steps`), each a pipeline or SQL on a destination connection. A job run (`job_runs`) works through the copy of the steps it was queued with (`steps`, `position`): an edit changes the next run, never one under way.
- Nothing in `jobs.py` runs a step. `advance` reads what became of the current step's latest attempt and queues what comes next, under the job run's row lock (`_locked`); the scheduler's tick calls it for every running job run (`advance_running`), and `trigger_run` once for the first step. Never queue a step's attempt anywhere else.
- **A pipeline step** is a `pipeline_runs` row carrying `job_run_id`, with no slot. The job run queues its retries by the scheduler's one rule (`upcoming_run`); the scheduler's own pass never retries or continues a run that has a `job_run_id`. A pipeline is a step of one job at most (`uix_job_step_pipeline`) and only while `MANUAL`: the pipeline's edit and delete refuse otherwise (`pipelines._refuse_a_job_step`).
- **A SQL step** is a `sql_step_runs` row a worker claims (`worker/sql_steps.py`): a status-guarded `UPDATE` with a fresh `claim_token`, every write fenced on it (`_owned`). Its liveness is `heartbeat_at` on its own row, never `run_claims`; `jobs.fail_stale_sql_runs` ends a silent one FAILED, fenced on the heartbeat it read.
- A SQL step is retried only when its step has `max_retries`: no key dedups what free SQL writes. A `PipelineConfigError` from `run_sql` is `CONFIG_ERROR`, never retried.
- **`run_sql` contract** (`BaseDestination.runs_sql`, `run_sql`): the text is sent as it is, with no parameters, in one transaction where the database has one, committed at its end. An error the same SQL would meet again is a `PipelineConfigError` with the database's words; any other is raised as it is, after a rollback. Postgres refuses the control-plane server (`_control_plane`).
- A SQL step's error stays in Ferryman: the job's alert says which step failed, never the database's message, which can quote a row (`_Ended.reason`). A pipeline step's reason is `alerts.headline`.
- One alert per incident, through guarded updates of `jobs.alert_failure_at` (`jobs._alert`), in the transaction that ends the job run, inside a savepoint. A run that is a job's step raises no pipeline alert (`alerts.record_run_finished`).
- The database enforces one running run per job (`uix_job_runs_one_running`) and one per scheduled slot; `queue_run` treats only a unique violation as a lost race. A job's slot is `jobs.next_run_at`, the pipeline's rule over the job's runs; never `SLA_DRIVEN`.
- A SQL step whose connection is not ACTIVE stays queued (`sql_steps._held`), in the candidates and in the claim's `UPDATE`. It does not count against `max_concurrent_runs`.
- Canceling a job run (`jobs.cancel_run`) ends it and its current step's attempt in one transaction; a canceled pipeline step holds its place as `cancel_run` does (`run_limits.hold`).
- **API:** adding a SQL step, or changing one's `connection_id` or `statement`, needs `jobs:sql` (never key-grantable) and `connection_access.require_use` of that connection (`api/jobs.writes_sql`, checked in the route). Changing or running a job needs the use of every connection its steps act through (`_acts_through`), and `JobOut.usable` says so. The audit detail of `job.create` and `job.update` carries each SQL step's text: it is configuration, never a row's value.
- A connection with SQL steps can't be deleted or lose its destination role (409, `connections._refuse_sql_steps`).

## Operations (why: `docs/decisions/operations.md`)

- **Images:** run as uid 10001 and exec the venv's entry points. Every `FROM` and the uv image (`ghcr.io/astral-sh/uv:0.11.29`) name a tag and its digest; uv is the same version in CI. Dependabot moves the digests. Each Dockerfile's last stage is named for its image (`api`, `worker`, `scheduler`) and holds the `apt-get upgrade`: the release builds that stage without cache (`release.yml`'s `target`), so the upgrade never moves to an earlier stage.
- **Version:** `ferryman.VERSION`, read from the installed package; never a literal. `/me` returns it for the SPA's sidebar. Connectors carry none of their own (`tests/test_version.py`).
- **Probes:**
  - Every process serves `/livez` and `/readyz`. The worker and scheduler serve them from `OpsServer` on `ops_port`.
  - Liveness never touches the database; a failed iteration still beats.
  - Readiness is `database_reachable`, on its own `NullPool` engine.
- **Metrics:**
  - Prometheus, `ferryman_*`, declared at the top of the module that updates them, each with a row in the Metrics table in `docs/site/deployment.md`.
  - Never a pipeline or tenant label. API routes are labeled by route template.
  - Never build product UI on Prometheus.
- **Logs:**
  - Every entry point calls `configure_logging(Settings.log_format)`, and nothing else calls `basicConfig`.
  - Bind ids with `log_context` / `bind_log_context`.
  - The executor logs each run's start and end, and a FAILED run's traceback.
- **Control-plane connections** are bounded by `POSTGRES_CONNECT_ARGS` (connect timeout, `tcp_user_timeout`, keepalives).
- **Retention** (`retention.py`): `purge_job_runs` runs after `purge_runs` and never deletes a job run still going, a job's latest, or one a pipeline run still names (`job_run_id`). `purge_runs` never deletes an active run, a pipeline's latest run, or its latest checkpoint run, the same rule as `executor._load_checkpoint`. Change one, change the other.
- **A move's boundary:** every read of a past run's checkpoint (`executor._load_checkpoint`, retention's kept run, `restarts.restart_points` and `set_restart`, the edit form's saved discovery, the scheduler's `continue`) takes only runs queued since the pipeline's `moved_at` (`checkpoints.since_move`). Never read one without it.
- **Alerts** (`alerts.py`):
  - One alert per incident, through guarded updates of `alert_failure_at` / `alert_sla_at`.
  - An SLA alert raised before `sla_since` closes without a word, as a pause's does. Raising or clearing one requires the row to be as the check read it (ACTIVE, SLA_DRIVEN, the same `sla_since`). The SLA is measured from the later of the last successful run's read and `sla_since`, when the pipeline last began to be ACTIVE and SLA_DRIVEN (set by a resume or an enable from another status, and by a switch to SLA_DRIVEN): time paused or on another schedule isn't lateness.
  - The dispatcher leases deliveries and sends in order per channel and pipeline.
  - Only `alerts.headline` leaves Ferryman, never a traceback.
  - A `PipelineConfigError`'s message is that headline, so it names the file, row and column and the kind of value (`json_values._kind`), never the value.
  - A source's read that fails on a value it holds (a view's cast) is a `CONFIG_ERROR` naming the stream and the condition or error number, raised `from None` (Postgres `_unreadable`, at the named cursor's `DECLARE`, which folds a view's constants, or a fetch; SQL Server `extract`): the driver's message quotes the value.
  - Every send passes `check_url` and `check_endpoint`.
- Record totals (`api/runs.py:_stats`) count successful runs only, summed by the server.
- `GET /runs/{run_id}` returns a run as the lists do (`api/runs._serialize_page`): change one shape, change both.
- `scripts/seed.py` has no default credentials and passes `role` explicitly. The member is optional: both of its variables or neither.

## API (why: `docs/decisions/api.md`)

- **Route/service split:**
  - `routes/<resource>.py` does injection, request and response handling, and status codes, and declares a Pydantic `response_model` on every route.
  - Queries, checks and writes live in `api/<resource>.py`, which raises `HTTPException`.
  - `tests/api/test_route_conventions.py` enforces this.
- **Auth:**
  - Routes act on a `Principal` (parameter `actor`) from `deps.require("resource:action", ...)`. They never check a role.
  - The tenant comes from the principal.
  - A deployment holds several organizations (tenants), and a user is an account with a role in each it belongs to (`memberships`; `api/membership.Member` is the account in one of them). Services act on a `Member`, never a `User` alone. Keep every query tenant-scoped. The UI and user-facing docs say "organization"; "tenant" is the code's and the database's word.
  - A session is in one organization: sign-in enters it for someone in only one, and `POST /auth/organization` is the choice or the switch for someone in several (`routes/auth._enter`, which records `auth.login` there). `deps.session_member` reads the membership on every request; without one the request is a 401. Never take a tenant id from anywhere else.
  - `POST /organizations` (`organization:create`, never grantable to a key) makes an empty one with its maker as Admin; `PATCH /organization` renames the session's. A name is unique in the deployment whatever its case. Nothing deletes one.
  - An account is the deployment's: `POST /users` with an email that has one adds a membership and leaves its password alone (`existing`), and `DELETE /users/{id}` removes the membership, the account only with its last. A password reset must hold the not-more-powerful rule in every organization the target is in (`users._not_more_powerful_anywhere`): it takes the account in all of them.
  - `current_user` is the account, with or without an organization chosen, and serves only `/me`, `/me/password`, `/auth/organization` and logout; an API key gets 403 there. `PATCH /me` changes only the account's own display preference (`theme`, `enums.Theme`; null until chosen; with `if_unset`, only while it is null, decided in the `UPDATE` itself; with `account_id`, refused with a 409 when the session is another account's, which only refuses and never chooses), is not audited, and never takes anything a permission guards.
  - Your own password changes only through `PUT /me/password`, which asks for the current one, shares the sign-in limit and ends every session, this one included (never rotate a session's cookie); the admin reset refuses your own account (409).
  - Every route is listed in `tests/api/test_route_permissions.py`.
- **Single sign-on** (`api/sso.py`, OpenID Connect, off until `FERRYMAN_OIDC_ISSUER` is set):
  - Authorization code flow with PKCE, state and nonce, kept in the session cookie between `/auth/sso/start` and `/auth/sso/callback`; the state works once.
  - It signs in only a user that exists, matched by email as stored. Never create a user or set a role from a claim, and never match an email the provider says is unverified.
  - An ID token is checked with PyJWT against the provider's keys: signature, issuer, audience, expiry, nonce, and `azp` with several audiences. Asymmetric algorithms only (`_ALGORITHMS`): never `HS*` or `none`. A key that names its `alg` is held to it; an RSA key that names none (Microsoft Entra's) verifies any RSA algorithm, and is handed to PyJWT bare with only those (`_verifying`), never with the whole list.
  - Every request to the provider goes through `sso.fetch_json`: HTTPS only, `check_endpoint`, the address pinned, no redirects. The discovery document must name the configured issuer exactly.
  - Both routes answer with a redirect, a refusal included: `SsoRefused`'s code goes to the sign-in page (`sso_error`), its reason only to the log. Of what the provider sends with a refusal, the reason repeats only an error code the standards name (`_ERROR_CODES`), never a description or any other text. A new code gets its words in `web/src/lib/sso.ts`.
  - The landing path after sign-in is a path of this app (`sso.local_path`), never a URL from the request.
  - Compare a value from the request or a token with `sso._same` (bytes), never `secrets.compare_digest` on the strings, which raises on one that isn't ASCII.
  - The callback's query (code and state) stays out of the API's access log (`sso.CallbackQueryFilter`, added to `uvicorn.access` in `api/__main__.py`) and the web image's (`web/nginx.conf.template`).
  - `FERRYMAN_PASSWORD_SIGN_IN_EMAILS` keeps password sign-in for those accounts only: anyone else is answered exactly as an unknown email is (`auth.authenticate`), so the answer names no kept account.
  - The SPA says which organization its page shows (`deps.ORGANIZATION_HEADER`); `current_principal` refuses a request whose header differs from the session's (409, naming the session's). The header only refuses, never chooses, and a request without it is not asked.
  - Every sign-in records `auth.login` with its `method` (`password`, `sso`), through `routes/auth._sign_in`.
- **Permissions:**
  - They live in `permissions.py` (catalog, `DESCRIPTIONS`, `IMPLIES`, built-in roles) and are read from the database on every request.
  - Built-in roles are closed under `IMPLIES`.
  - Nobody grants what they don't hold or acts on someone more powerful. Only an Admin grants the Admin role or resets, re-roles or deletes an Admin: Admin is in every team's list, which no permission shows.
  - A custom role is deleted only when no user has it (409).
  - **Teams** (`api/teams.py`, `teams` and `team_members`) say which connections and cloud credentials; a role says only what may be done. A role never grants a connection.
  - A team is a grant of everything restricted to it: only an Admin or one of its members, as read under the team's lock and never from the principal, adds a member (`teams.update_team`; it locks the added users' memberships, and `users.delete_user` removes the membership before `teams.leave_all`; a new team takes anyone, and taking someone out is free), and nobody resets, re-roles or deletes a user who is in a team they are not in (`users._not_more_powerful`, Admin exempt).
  - A team is deleted only when no connection's or cloud credential's `access_teams` names it (409); `check_access_teams` drops a stored id that is no longer a team, and refuses any other unknown one. Someone removed from an organization leaves its teams (`teams.leave_all`).
  - `teams:*` is never key-grantable; `teams:create` and `teams:update` imply `users:view`.
  - `pipelines:operate` (run, pause, cancel) stays apart from `pipelines:update` (edits that can destroy data).
  - A connection's `access_teams` (null: everyone with the permission; a list: Admin plus those teams' members; a key: the connections it lists) gate every use of its credentials through `connection_access.require_use`: test, streams, namespaces, schema, the Catalog's table, connection update and delete, pipeline create and validate.
  - Changing or running a pipeline needs the use of both its connections (`connection_access.require_pipeline_use`): update, data-loss acknowledge, pause, resume, disable, enable, delete, trigger, cancel a run, set and cancel a restart; a connection edit that moves pipelines needs both connections of each (`connections._check_repoint`). A new route that changes or runs a pipeline calls it. Seeing pipelines and runs is not gated; `PipelineOut.usable` says which a caller may act on, worked out where one is read.
  - A connection's answer names the pipelines that use it (`pipelines`, `connections.pipelines_using`, one query for a list) only for someone holding `pipelines:view`; otherwise it is null, never an empty list.
  - The Catalog's route (`/connections/{id}/table`) needs `connections:use` and `pipelines:view`, and describes only a table a pipeline on that connection writes (`exists` false before its first run); its tree is `/connections/{id}/targets`, which needs the same.
  - `GET /flow` (`api/flow.py`, the Data flow page) needs `pipelines:view` and `runs:view`: each pipeline's places, status and the rows its successful runs read in the window, placed by `queued_at`, as `_stats` counts them. It reads the latest runs before the totals, so a run shown finished is counted; `history_from` is where retention stopped, the oldest run retention's `_protected_runs` doesn't keep (`_history_from`); older kept runs still count.
  - A key uses a restricted connection only if its `connection_ids` lists it (`can_use`), and lists only connections its maker can use. A connection the key creates restricted, or restricts while it may use it, is added to its list in that transaction (`connections._keep_for_its_key`, #425): never on a dry run, and never one it could not use.
  - Regenerate the web contract after a change.
- **Audit:**
  - The route records the event after the action succeeds (`audit.record`).
  - `GET /audit` filters by `action` (a prefix), `who` (part of the actor's name), `since` (inclusive) and `until` (exclusive). Each event says whether its target still exists (`target_exists`), for the kinds with a page of their own (`audit._PAGED_TARGETS`), in one query per kind for the page; a connection's event also says whether the caller may use it (`target_usable`, `connection_access.can_use`).
  - Updates record field names only, never values. Watermarks and secrets are never recorded.
- **API keys:**
  - Only `Authorization: Bearer drk_…` counts as a key (`api_keys.presented_key`), and the same function decides the CSRF exemption. Never widen it.
  - A key is judged alone, without the cookie. Grants come from `KEY_GRANTABLE`.
  - A key's `allowed_ips` is checked in `authenticate` after expiry and before the rate limit, against `request.client.host`. Only `PATCH /api-keys/{id}` changes it after creation, and it takes what rotating does.
- **Cloud credentials:**
  - `cloud.py` is the only code that signs in to Azure or AWS. It imports botocore lazily, from the `aws` extra. Connectors use the token or the keys it makes; only the Blob Storage and S3 connectors talk to a cloud service themselves.
  - `cloud_credentials:*` is never key-grantable, and a new credential is for admins only (`access_teams` `[]`).
  - A connection signs in with a password or a cloud credential (`cloud_credential_id`, a foreign key), never both; with one, the connector's `cloud_replaces` are left out, and without, those that aren't secrets are required (`secrets.check_sign_in`).
  - Every connect resolves through `secrets.resolve_connection`, which makes a fresh token each time and sets it on the connector (`cloud_token`; for S3, keys as `cloud_keys`), never in a config. Never cache one beyond the connector.
  - Blob Storage's REST client renews its token through `renew_cloud_token` five minutes before the token's `exp` (`cloud.token_expiry`), or every 45 minutes when it can't be read, and once on a 401 (`_BlobService._bearer`). The renewal reads nothing through the session. delta-rs keeps the token it opened a table with.
  - A token goes only over an encrypted connection (Postgres SSL `require` or stricter; Azure SQL `Encrypt=yes`, `TrustServerCertificate=no`; Blob Storage always HTTPS), and an Azure one only to Azure's own hosts for that service (`cloud.sign_in_problem`, checked on save and on every connect; Blob Storage's host is built from a checked account name).
  - Azure SQL takes the token through `SQL_COPT_SS_ACCESS_TOKEN`, with no `UID` or `PWD`, and ODBC pooling off: unixODBC's pool doesn't tell tokens apart.
  - Giving a connection a credential, or changing any setting of one that has it, needs `cloud_credentials.can_attach`; a rename doesn't. A credential in use can't be deleted (409).
  - A cloud's refusal is FAILED and retried, not `CONFIG_ERROR`.
- **Client address:** `request.client.host` is the client only through uvicorn's proxy headers with `forwarded_allow_ips=Settings.trusted_proxies` (`api/__main__.py`). Never read `X-Forwarded-For` yourself, and never trust `*`.
- **Sessions:**
  - The signed cookie has no default secret. A secret this repository has published (`config.PUBLISHED_SESSION_SECRETS`, `PUBLISHED_SECRET_KEYS`) stops every process in `Settings`, unless `FERRYMAN_ALLOW_PUBLISHED_SECRETS` is on, which only `docker-compose.yml` sets and every entry point warns of (`warn_of_published_secrets`). A secret committed to `docker-compose.yml` goes in those sets: `tests/test_config.py` fails otherwise.
  - Revocation is `users.session_version`.
  - An email is stored and looked up trimmed and lowercase, only through `schemas.Email` and `SignInEmail` (the seed script included).
  - CSRF: `X-Requested-With` on every non-GET request.
- **Responses and limits:**
  - 422s return only `loc`/`msg`/`type`.
  - A list that can grow without bound (runs, audit events, alert deliveries) returns `{items, total}` with `limit` and `offset`; a small bounded one (pipelines, connections, users, roles, keys) a bare array. Never change one into the other: it breaks every client (#273).
  - A paged list clamps `limit` and `offset` through `api/paging.page`, never refuses them.
  - A filter on a list is a query parameter that narrows it and, on a paged list, its `total`; text a caller types is matched with `autoescape=True`, so a `%` or `_` is itself. `GET /pipelines` takes `status` and `name` and stays a bare array.
  - A user-set string in a request model takes a bounded type from `schemas.py`, never a bare `str`: `Name`/`ShortName` for names of ours (trimmed), `Stream`/`ColumnName`/`Namespace` for the source's and destination's (never trimmed), `Description`. A string query parameter takes a `max_length`, and one matched against a column `schemas.FilterText` too, which refuses a NUL (a 500 on Postgres).
  - Login and key limits are in-process (`api/throttle.py`). Each counts a request before it is checked (`take`), never after, and keeps a bounded number of keys.
  - `/docs` and `/redoc` (`api/docs_pages.py`) use relative URLs and load only what the API serves under `/docs-assets/`: Swagger UI, ReDoc, the SPA's fonts and the favicon, vendored in `api/docs_assets/` at the exact versions and hashes in its `manifest.json` (`tests/api/test_docs_pages.py`). Never a script, stylesheet, font or image by URL, and never an inline script. A new version is copied in by hand from the npm package, with its license and the manifest's hash.
  - Every answer carries `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` and `Referrer-Policy: no-referrer` (`app._SECURITY_HEADERS`), a refusal included. The API sends a content security policy only on the two docs pages (`docs_pages.CONTENT_SECURITY_POLICY`, naming only `'self'`); the SPA's is the web image's.
- **A connection's check** (#288): `POST /connections/check` and `/test` run `connections._run_checks` (connect as each role, then the connector's `access_checks()`). A connector's `access_checks` only asks, never a statement that changes anything, and answers `not_checked` where it can't. An edit's secrets, for the save and for the check, come from `connections._edited` alone. The check rolls its transaction back before any connector connects (a cloud credential's token is fetched before that, while resolving, as a save's would be). Create and update never connect.
- A field pipeline create checks goes in `schemas._PipelineSpec`, which `PipelineCreate` and `PipelineValidateRequest` share, and its check in both `create_pipeline` and `validate_pipeline`: pre-flight never passes a body create refuses. Pre-flight of an existing pipeline's settings names it (`pipeline_id`), so the table it writes is not taken by itself.
- `/test`, `/streams`, `/schema` and pipeline delete resolve secrets through `secrets.resolve_stored` (the `db_then_env_resolver` policy), inside their `try`, and close their connector with `connectors/base.close_quietly`.
- The API image carries the connector drivers, because it connects for `/test`, `/streams` and `/schema`.
- `fastapi`, `uvicorn[standard]`, `argon2-cffi`, `itsdangerous` and `pyjwt` are both the `[api]` extra and dev dependencies.
- **The `ferryman` command** (`ferryman/cli`, #425; why: `docs/decisions/api.md`):
  - It is a client of the API with an API key: never a session, a model's table or `Settings` (`tests/cli/test_package.py`). `FERRYMAN_URL` and `FERRYMAN_API_KEY` come from the environment, never an argument, and the key rides on each request, never on the client; a transport error's text has the key struck from it before it is printed.
  - A file is checked with the API's own models and the connectors' schemas (`cli/files.py`), never a second copy of a rule. A key the API's create body gains is a key a file may hold, with no change there.
  - A secret is `{ env: NAME }`. Its value is never read into a file, a message or an error: a YAML error is reported by its line and its kind in our own words (`_yaml_problem`), a pydantic one by its place and message and a connector's refusal of a setting by its rule (`_config_problem`), never the text or the input. A secret's variable is named from its own connection and setting alone (`export._variable`, a function of that pair with no other in sight), never by which others exist or their order.
  - Export writes what was chosen: a pipeline's setting at the API's default is left out, a connection's `config` and a pipeline's `target_config` are written whole, and nothing the deployment made (an id, a run, who and when).
  - Exit `2` is kept for a plan with changes: a usage error exits `1` (`_Parser.error`).
  - **Plan** (`cli/plan.py`) compares a file's document with the document export makes of the same object, never with the API's row: one normal form, so export then plan is empty. It sends only `GET`, `POST /pipelines/validate` and `PATCH /connections/{id}?dry_run=true` (`test_a_plan_changes_nothing`). A new setting of a pipeline goes in `export.PIPELINE_SETTINGS`, and one an edit can't change in `plan._FIXED`, which follows `pipelines._kept_namespace` and `PipelineUpdate`.
  - **Apply** (`cli/apply.py`) carries out the plan it was given for connections, then plans again for pipelines, then sets statuses, then prunes. Nothing destructive without its flag: a restart (`--allow-restarts`, sent as `confirmed_restarts`, exactly the plan's), a replacement (`--replace`), a delete (`--prune`). It never drops a table, and waits only where it is told to (a 429 with `Retry-After`) in two places: the check before a save, and stopping a pipeline it has just made, which nothing later would stop. It retries nothing else. A connection is checked (`POST /connections/check`) before every save. A plan with an error applies nothing; after that, one object's failure skips only what is built on it. Never prune an object a document was `previously` named, and never delete to replace a pipeline whose pre-flight is "not checked". Every outcome is reported as it happens (`report`), with what was sent struck from its words and notes (`_Run.said`).
  - `engine/check-files-command.sh` runs export, plan and apply from the API image against the compose stack, with nothing stood in for (the `e2e` job runs it). A change to what the command prints or how it exits is a change there. It checks `--prune` only with `FILES_CHECK_PRUNE=1`, on a stack nothing else is using (the job's): prune deletes whatever has no file when apply plans, an object another client has just made included.
  - A request body is made in `cli/bodies.py` (names to ids, secrets from the environment), for plan's checks and for apply alike. A stored secret is sent back as its reference and its variable not read, unless the connection is new or its settings changed, the API's own rule (`connections._store_secrets`).
  - A refusal for want of a permission is "not checked", never an error; any other refusal of a check is an error, since apply would meet it. The API's words for a refusal are printed with every secret that was sent struck from them, as typed and as `repr` and JSON quote it.
  - Plan follows what the API does with an edit, never what a create would: only a change to `pipelines._BEHAVIOR_FIELDS` is pre-flighted with its stream (any other edit's settings are asked without one, which connects to nothing), and with the read settings the API would keep (`plan._kept_read`); a secret an edit leaves out is kept, so one to drop is sent empty; roles, access and the limit are not settings (`connections._settings`), so they keep the stored secret; a fixed read setting left out is kept (`_kept_namespace`).
  - `httpx` and `pyyaml` are the `[cli]` extra, installed by `Dockerfile.api` alone, and dev dependencies.
  - Its tests run against the app in this process (`tests/cli/conftest.py:api_as`), never a mock of a route; only what the network does (no answer, a page that isn't the API's) is a mock transport.
