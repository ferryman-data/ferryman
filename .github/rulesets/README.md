# Branch rulesets

`master.json` is the ruleset that protects the default branch: pull request required,
CI green, no force-push, no deletion.

## It is not applied yet

On the free plan GitHub refused it: both classic branch protection and rulesets need a paid
plan on a private repository, and the API answered 403. The account has had a paid plan since
2026-10-28, and on 2026-11-16 the same read answered an empty list:

```
GET /repos/ferryman-data/ferryman/rulesets
[]
```

So it can probably be applied now, which is the owner's step: it needs the owner's token, and
nobody has tried. Until then, `.githooks/pre-push` stands in — see "Verify, commit, merge" in `CLAUDE.md`. That
hook is a guardrail, not protection: `--no-verify` bypasses it, it only applies to clones
that opt in, and it cannot see the GitHub web UI.

## Applying it

```bash
gh api --method POST repos/ferryman-data/ferryman/rulesets --input .github/rulesets/master.json
```

To update an existing ruleset instead of creating a second one, find its id with
`gh api repos/ferryman-data/ferryman/rulesets` and `PUT` to `.../rulesets/{id}`.

`"enforcement": "evaluate"` is a dry run (GitHub records what *would* have been blocked
without blocking it), but GitHub's REST reference says it is only available with GitHub
Enterprise. Without it, apply the ruleset as `"active"` and try it on a pull request; set
`"disabled"` to back out.

## Why it is shaped this way

**`required_approving_review_count` is 0**, deliberately. GitHub does not let you approve
your own pull request, so requiring one approval on a repo with a single collaborator makes
every merge impossible. Zero still forces changes through a PR; it just does not demand a
reviewer who does not exist. Raise it when there is a second maintainer.

**`required_status_checks` names the eight jobs in `.github/workflows/ci.yml`** (`workflows`, `engine`,
`azure-sql`, `snowflake`, `images`, `web`, `docs`, `e2e`). The contexts must match the job ids: a required check
that never reports blocks the merge button permanently, so rename both together. A job the
`changes` job skips still reports, as skipped. `strict` means a branch must be up to date with
`master` before it can merge.

**`bypass_actors` is empty**, so nobody circumvents the rules, including the owner. An
emergency direct push means flipping `enforcement` to `"disabled"` and back, which is
deliberately visible. Add a bypass entry if that trade is wrong for you — look the role's
`actor_id` up from the API rather than guessing it.

**The condition targets `~DEFAULT_BRANCH`** rather than a hardcoded `refs/heads/master`, so
it follows the default branch if it is ever renamed.
