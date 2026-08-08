# Branch rulesets

`master.json` is the ruleset that protects the default branch: pull request required,
no force-push, no deletion.

## It is not applied yet

GitHub restricts both classic branch protection and rulesets to Pro on private
repositories, so applying it currently fails:

```
GET /repos/nathan-sauer/DataRoute/rulesets
403 Upgrade to GitHub Pro or make this repository public to enable this feature.
```

Until then, `.githooks/pre-push` stands in — see the Branching section of `CLAUDE.md`. That
hook is a guardrail, not protection: `--no-verify` bypasses it, it only applies to clones
that opt in, and it cannot see the GitHub web UI.

## Applying it

```bash
gh api --method POST repos/nathan-sauer/DataRoute/rulesets --input .github/rulesets/master.json
```

To update an existing ruleset instead of creating a second one, find its id with
`gh api repos/nathan-sauer/DataRoute/rulesets` and `PUT` to `.../rulesets/{id}`.

Set `"enforcement": "evaluate"` for a dry run — GitHub records what *would* have been
blocked without blocking it — then switch to `"active"`.

## Why it is shaped this way

**`required_approving_review_count` is 0**, deliberately. GitHub does not let you approve
your own pull request, so requiring one approval on a repo with a single collaborator makes
every merge impossible. Zero still forces changes through a PR; it just does not demand a
reviewer who does not exist. Raise it when there is a second maintainer.

**There is no `required_status_checks` rule** because there is no CI yet — a required check
that never reports blocks the merge button permanently. Add this once a workflow exists,
with the context name matching the job:

```json
{
  "type": "required_status_checks",
  "parameters": {
    "strict_required_status_checks_policy": true,
    "required_status_checks": [{ "context": "test" }]
  }
}
```

**`bypass_actors` is empty**, so nobody circumvents the rules, including the owner. An
emergency direct push means flipping `enforcement` to `"disabled"` and back, which is
deliberately visible. Add a bypass entry if that trade is wrong for you — look the role's
`actor_id` up from the API rather than guessing it.

**The condition targets `~DEFAULT_BRANCH`** rather than a hardcoded `refs/heads/master`, so
it follows the default branch if it is ever renamed.
