<!-- The title is a plain sentence, never a conventional commit (`feat: …`): the merge commit carries it. -->

## What changes

<!-- What this does for the person using or running Ferryman, and why. Link the issue: "Closes #123". -->

## How it was checked

<!-- The commands you ran and what they printed. Say what you could not run (Docker, SQL Server, Snowflake, e2e). -->

## Checklist

- [ ] Each commit is one change, typed as a conventional commit (`feat`, `fix`, `perf`, `design`, `docs`, `test`, `refactor`, `ci`, `chore`, `style`), and the branch is rebased onto `master`.
- [ ] A commit an operator must act on when upgrading (a migration, a new or changed `FERRYMAN_*` setting, a pipeline that behaves differently) has a `BREAKING CHANGE:` footer.
- [ ] Whatever `CLAUDE.md` pairs with what I changed is changed too ("Change one, change the other"), and a contract I touched is regenerated.
- [ ] A new route is in `engine/tests/api/test_route_permissions.py`; a new setting, connector or metric is in its table in `docs/site/`.
- [ ] The guide (`docs/site/`) says what Ferryman does now.
- [ ] A new rule is one line in the right `CLAUDE.md`, and its reason a dated section in `docs/decisions/`.
- [ ] The version is written nowhere.
- [ ] I ran the checks for what I touched (`CONTRIBUTING.md`, "Tests").
- [ ] My contribution comes under the terms in `CONTRIBUTING.md` ("Your contribution's license"), and I have the right to submit it.
