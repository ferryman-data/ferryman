# Decision records

These files record why Ferryman's rules are the way they are: the measurement behind a limit, the incident behind a guard, the review finding (`review M-14`, `UX review UX-08`) behind a check, and what was tried before.
The rules themselves are short imperative lines in `CLAUDE.md` (everywhere), `engine/CLAUDE.md` (engine, worker, scheduler, API) and `web/CLAUDE.md` (SPA, design system). The code has the final word.

Read the file for an area before changing or removing one of its rules.
Record a new decision as a dated section at the end of the file it belongs to, and put its rule, in one line, in the right CLAUDE.md.
Don't edit an old entry to match new code: it records what was true and why.

The entries up to 2026-10-24 were moved here verbatim from the single CLAUDE.md, which had grown to 165 KB and was loaded into every session.

| File | Covers |
|---|---|
| [`operations.md`](operations.md) | Images, health probes, metrics, logs, control-plane connection bounds, run time limit, history retention, alerts |
| [`engine-data.md`](engine-data.md) | Layout, models, enums, connectors, streams and namespaces, writes and dedup, schema mirroring, curated columns, endpoint guard, secrets |
| [`engine-cdc-incremental.md`](engine-cdc-incremental.md) | Records, CDC with wal2json, incremental cursors, restarts |
| [`engine-execution.md`](engine-execution.md) | Claims, fencing, heartbeat, cancel, reclaim, graceful stop, staging lock, status transitions, delete, scheduler, failure classification, the strategy matrix |
| [`testing-ci-branching.md`](testing-ci-branching.md) | Constraints, testing requirements and traps, commands, CI, branching and merging |
| [`api.md`](api.md) | Auth, permissions, custom roles, audit log, principals, API keys, API conventions, sessions, CSRF |
| [`web.md`](web.md) | Wizard, pages, data fetching, accessibility and layout decisions |
| [`design-system.md`](design-system.md) | Tokens, scales, surfaces, fonts, color |
| [`product.md`](product.md) | Who Ferryman is for, the order of the adoption backlog, which connectors come next |
