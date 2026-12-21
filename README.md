<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/ferryman-lockup-on-dark.svg">
    <img alt="Ferryman" src="docs/brand/ferryman-lockup.svg" height="56">
  </picture>
</h1>

Ferryman copies tables between databases on a schedule. You describe a **pipeline** in a web UI: one table from a *source* connection to a *destination* connection, how to read it, how to write it, and when to run. Ferryman runs it, keeps the destination in step, and shows you every run, its counts and its errors.

It runs on your own infrastructure, as four containers and a PostgreSQL database, and it is strict about rows: a retry never duplicates one, and a key or a column that could lose data is used only once someone has accepted it. Roles, single sign-on, the audit log and change data capture are included.

What it does, from its three ways to read a table to its access control, is on the guide's [overview](docs/site/index.md).

![The Overview page: record totals, run outcomes and the most recent runs](docs/site/screenshots/overview.png)

## Try it

With Docker and Compose, from a clone of this repository:

```bash
docker compose up --build
```

Then open http://localhost:5180. [Running locally](docs/site/running-locally.md) has the sign-in and a demo database to build pipelines on. This is the development stack, with public credentials: [Deployment](docs/site/deployment.md) is how to run the published images.

## Documentation

The guide is published at **https://docs.ferrymandata.dev/** with each release, from the pages in [`docs/site/`](docs/site/):

- [How it works](docs/site/index.md#how-it-works)
- [Connectors](docs/site/connectors.md): what each source and destination reads and writes, and the CDC prerequisites
- [Using Ferryman](docs/site/using.md): connections, pipelines, runs, alerts, the organization, users and roles, API keys
- [Cloud sign-in](docs/site/cloud-sign-in.md): Azure and AWS credentials, set up and checked end to end
- [Connections and pipelines as files](docs/site/files.md): the `ferryman` command: export, plan and apply
- [Running locally](docs/site/running-locally.md)
- [Deployment](docs/site/deployment.md): what to run, releases and upgrading, serving the web app, probes, metrics and logs
- [Configuration](docs/site/configuration.md): every `FERRYMAN_*` setting
- [Operating notes](docs/site/operations.md), [backup and restore](docs/site/backup.md) and [known limits](docs/site/limits.md)
- [Benchmark](docs/site/benchmark.md): rows a second for full and incremental loads, every loaded row checked against its source, and the script to run it yourself

To preview it: `cd docs/site && npm ci && npm run dev`.

## Contributing

Issues and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) says how to set up, which rules a change is reviewed against, how to run the tests, and the terms a contribution comes in under. Everyone taking part follows the [code of conduct](CODE_OF_CONDUCT.md).

Report a vulnerability privately, never in an issue: the [security policy](SECURITY.md) says how.

## Repository layout

| Path | Contents |
|---|---|
| `engine/` | The Python package (`src/ferryman/`), tests, Alembic migrations and the three engine Dockerfiles. |
| `web/` | The React SPA and its Dockerfile. |
| `docs/site/` | The documentation site's pages and its VitePress project, published to GitHub Pages with each release. |
| `docs/superpowers/specs/` | Design documents for individual features. |
| `CLAUDE.md`, `engine/CLAUDE.md`, `web/CLAUDE.md` | The rules for working on the code: what holds everywhere, then the engine and API, then the SPA and its design system. |
| `DESIGN_SYSTEM.md` | Soft Glass, the web app's design language. |
| `docs/decisions/` | Why the rules are what they are: measurements, incidents and review findings. Read the relevant file before changing a rule. |

## License

Ferryman is licensed under the [Apache License 2.0 with the Commons Clause](LICENSE). Its source is public and it is free to use, but the Commons Clause makes it source-available, not open source as the Open Source Initiative defines it.

- **You may** use, copy, change and run Ferryman at no cost, for yourself or inside a business of any size, on production data included.
- **You may** charge for consulting on Ferryman, such as installing, configuring or integrating it for someone: the license file adds that permission to the standard clause.
- **You may not** sell it: charge for a product or service whose value comes entirely or substantially from Ferryman itself, whether the charge is for the software or for hosting it for others.

This is a summary. The license file is what holds.
