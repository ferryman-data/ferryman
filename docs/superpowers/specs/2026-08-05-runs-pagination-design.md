# Runs Pagination — Design

2026-08-05. Validated conversationally. Paginates the runs tables on the Runs page and the
pipeline detail page, with a page-size dropdown defaulting to 10.

## Goal

Run history grows without bound, so both tables stretch the page arbitrarily. Paginate
them server-side with a numbered pager showing the total.

## User-validated decisions

1. **Numbered pager with a total** — "1–25 of 1,455" plus First/Prev/Next/Last, so users
   can see how much history exists and jump to the end. Requires a `COUNT(*)` alongside
   each page fetch.
2. **Overview is untouched** — it stays a fixed 15-row snapshot with its own "last 50
   runs" metric window. It is a glanceable dashboard, not a browsing surface.

## API

`GET /runs` and `GET /pipelines/{pipeline_id}/runs` change from returning a bare
`RunOut[]` to:

```json
{ "items": [ ...RunOut ], "total": 1455 }
```

and accept `offset` (default 0, minimum 0) alongside the existing `limit` (default 50,
capped at 200).

`total` is a `COUNT(*)` over the **same filters** as the page query (tenant, and
optionally pipeline and status) — it is the size of the whole filtered set, not the page.

This is a breaking response-shape change. The SPA is the only consumer, so changing it
cleanly is preferable to smuggling the count through a response header. `GET /runs/{id}`
is unchanged.

Service changes in `api/runs.py`:

- `list_runs(session, tenant_id, pipeline_id=None, status=None, limit=..., offset=0) -> dict`
  returns `{"items": [...], "total": n}`. `offset` is clamped to `>= 0`.
- `list_pipeline_runs(...)` gains the same `offset` and returns the same shape, keeping its
  404 for a missing/cross-tenant pipeline.
- An out-of-range offset returns `{"items": [], "total": n}` — an empty page, not an error.

New Pydantic schema `RunPage` (`items: list[RunOut]`, `total: int`) used as the
`response_model` for both list routes.

## Migration `0005` — supporting indexes

The paged query is `WHERE tenant_id = ? [AND pipeline_id = ?] ORDER BY queued_at DESC,
id DESC`. Today `pipeline_runs` only has the partial unique index on
`(pipeline_id, scheduled_for)`, so both the page query and the new `COUNT(*)` seq-scan.
At the current 1,455 rows that is invisible; at 100k it would not be, and pagination makes
these the hottest queries in the app.

Hand-written, sequential migration adding:

- `ix_pipeline_runs_tenant_queued` on `(tenant_id, queued_at DESC)`
- `ix_pipeline_runs_pipeline_queued` on `(pipeline_id, queued_at DESC)`

Both are plain (non-unique) indexes, dialect-agnostic so SQLite `create_all` in tests is
unaffected. Added to the model's `__table_args__` so `create_all` and Alembic agree.

## Web

### `components/Pagination.tsx` (new)

Presentational. Props: `page`, `pageSize`, `total`, `onPage(n)`, `onPageSize(n)`.

- Page-size `<select>` offering 10 / 25 / 50 / 100.
- Range text `"{from}–{to} of {total}"`, and `"0 of 0"` when empty.
- First / Prev / Next / Last buttons, disabled at the boundaries and while `total` is 0.
- Renders nothing above the table; it sits below it.

`lib/pagination.ts` holds the pure maths — `pageCount(total, pageSize)` and
`pageRange(page, pageSize, total) -> {from, to}` — so the arithmetic is unit-tested
without rendering.

### Pages

- `pages/Runs.tsx` and `pages/PipelineDetail.tsx` each hold `page` and `pageSize` state
  (default `pageSize` 10), pass `offset: (page - 1) * pageSize` and `limit: pageSize` to
  their fetch, and store `items` + `total`.
- Changing the page size, or the Runs page's status filter, resets to page 1 — otherwise
  a user on page 12 of 25 lands on an empty page when switching to 100.
- `RunsTable` is unchanged: it stays a dumb renderer of the rows it is given.
- `pages/Overview.tsx` keeps `listRuns({ limit: 50 })` and reads `.items`.

### Client

`listRuns` and `pipelineRuns` gain `offset` and return `RunPage`.

## Testing

- `engine/tests/api/test_runs.py`: offset/limit returns the correct window; `total`
  reflects the full filtered set, not the page; the status filter is reflected in `total`;
  an out-of-range offset yields an empty page with the real total; existing list
  assertions updated for the `.items` shape.
- The existing migration test (`tests/connectors/test_migrations.py`) runs
  `alembic upgrade head` against real Postgres and will exercise the new migration.
- `web/src/lib/pagination.test.ts`: `pageCount` rounds up and floors at 1; `pageRange`
  handles the first page, a partial last page, and an empty set.
- `web/src/components/Pagination.test.tsx`: range text, disabled boundaries, and that
  changing page size fires `onPageSize`.
- Browser pass: both tables show 25 rows by default, paging works, the total matches the
  database, and switching page size resets to page 1.

## Out of scope

- Persisting page size across sessions.
- URL-encoded page state (deep-linking to a specific page).
- Sortable columns, or filtering beyond the existing status filter.
- Paginating the Overview page.
