import argparse
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

import ferryman
from ferryman.cli import apply, export, files, plan
from ferryman.cli.client import Api, ApiError, from_env
from ferryman.cli.files import FilesError, env_name


class _Usage(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    # argparse exits 2 for a command it can't read, which here means a plan with changes.
    def error(self, message: str):
        raise _Usage(f"{self.format_usage()}ferryman: {message}")


def _parser() -> _Parser:
    parser = _Parser(
        prog="ferryman",
        description="Keep a deployment's connections and pipelines as files. "
        "Reads FERRYMAN_URL (the API's address) and FERRYMAN_API_KEY from the environment.",
    )
    parser.add_argument("--version", action="version", version=f"ferryman {ferryman.VERSION}")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    exporting = commands.add_parser("export", help="write the deployment's connections and pipelines as files")
    exporting.add_argument("directory", type=Path, help="where the files go")
    exporting.add_argument("--force", action="store_true", help="write into a directory that is not empty")
    exporting.set_defaults(run=_export)
    planning = commands.add_parser(
        "plan",
        help="say what applying the files would change; changes nothing",
        description="Exits 0 when nothing would change, 2 when something would, 1 when the plan has an error.",
    )
    planning.add_argument("directory", type=Path, help="where the files are")
    planning.add_argument("--json", action="store_true", help="print the plan as JSON")
    planning.add_argument("--verbose", action="store_true", help="list what would not change too")
    planning.add_argument("--strict", action="store_true", help="exit 1 when something could not be checked")
    planning.set_defaults(run=_plan)
    applying = commands.add_parser(
        "apply",
        help="make the deployment as the files have it",
        description="Prints the plan, then carries it out. Exits 0 when all of it was done, 1 otherwise.",
    )
    applying.add_argument("directory", type=Path, help="where the files are")
    applying.add_argument("--yes", action="store_true", help="apply without being asked")
    applying.add_argument("--allow-restarts", action="store_true", help="let a connection's change restart pipelines")
    applying.add_argument(
        "--replace", action="store_true", help="delete and make again a pipeline that cannot be edited"
    )
    applying.add_argument("--prune", action="store_true", help="delete what the deployment has and no file does")
    applying.add_argument("--rotate-secrets", action="store_true", help="send every connection's secrets again")
    applying.add_argument("--json", action="store_true", help="print the plan and what was done as JSON")
    applying.set_defaults(run=_apply)
    return parser


def _plural(count: int, one: str) -> str:
    return f"{count} {one}" if count == 1 else f"{count} {one}s"


def _plan(args: argparse.Namespace, connect: Callable[[], Api]) -> int:
    # The files first: one that is not valid asks nothing of the API.
    documents = files.load(args.directory)
    planned = plan.build(documents, connect(), os.environ)
    if args.json:
        print(json.dumps(plan.as_json(planned), indent=2, ensure_ascii=False))
    else:
        print(plan.render(planned, verbose=args.verbose))
    return planned.exit_code(strict=args.strict)


def _refused(why: str) -> int:
    print(f"ferryman: nothing was applied: {why}", file=sys.stderr)
    return 1


def _apply(args: argparse.Namespace, connect: Callable[[], Api]) -> int:
    documents = files.load(args.directory)
    if args.prune and not documents:
        # A wrong directory or a checkout that failed, far more often than a wish to delete it all.
        return _refused(f"--prune deletes what no file has, and {args.directory} has no documents")
    api = connect()
    options = apply.Options(
        allow_restarts=args.allow_restarts, replace=args.replace, prune=args.prune, rotate_secrets=args.rotate_secrets
    )
    planned = plan.build(documents, api, os.environ, rotate=options.rotate_secrets)
    if not args.json:
        print(plan.render(planned, verbose=False))
    if any(change.errors for change in planned.changes):
        if args.json:
            print(json.dumps({"plan": plan.as_json(planned), "outcomes": []}, indent=2, ensure_ascii=False))
        return _refused("the plan has an error")
    pruning = args.prune and any(change.action == "unmanaged" for change in planned.changes)
    if planned.exit_code(strict=False) == 0 and not pruning:
        if args.json:
            print(json.dumps({"plan": plan.as_json(planned), "outcomes": []}, indent=2, ensure_ascii=False))
        else:
            print("Nothing to apply.")
        return 0
    if pruning and not args.json:
        print("With --prune, what is unmanaged is deleted.")
    if not args.yes:
        # Asked once, at a terminal, with the plan above it. Anywhere else, and where the
        # output is for a program to read, only --yes applies.
        if args.json or not sys.stdin.isatty():
            return _refused("pass --yes to apply without being asked")
        if input("Apply these changes? [y/N] ").strip().lower() not in ("y", "yes"):
            return _refused("you did not say yes")
    outcomes: list[apply.Outcome] = []

    def said(outcome: apply.Outcome) -> None:
        # As each is done, so that what was done is on the screen whatever comes after.
        outcomes.append(outcome)
        if args.json:
            return
        if len(outcomes) == 1:
            print()
        word = outcome.did if outcome.result == apply.DONE else outcome.result
        named = f"{outcome.kind} {outcome.name}".rstrip()
        print(f"{word:<10} {named}" + (f": {outcome.detail}" if outcome.detail else ""), flush=True)
        for note in outcome.notes:
            print(f"    {note}", flush=True)

    interrupted = False
    try:
        apply.run(planned, documents, api, os.environ, options, report=said)
    except KeyboardInterrupt:
        interrupted = True
    if args.json:
        done = [
            {"kind": o.kind, "name": o.name, "did": o.did, "result": o.result, "detail": o.detail, "notes": o.notes}
            for o in outcomes
        ]
        answer = {"plan": plan.as_json(planned), "outcomes": done, "interrupted": interrupted}
        print(json.dumps(answer, indent=2, ensure_ascii=False))
    if interrupted:
        print("ferryman: interrupted: what is listed above was done, and nothing after it is known", file=sys.stderr)
        return 1
    if not args.json:
        counts = [(result, sum(o.result == result for o in outcomes)) for result in apply.RESULTS]
        said_of = ", ".join(f"{count} {result}" for result, count in counts if count or result == apply.DONE)
        print(f"Applied: {said_of}.")
    return apply.exit_code(outcomes)


def _export(args: argparse.Namespace, connect: Callable[[], Api]) -> int:
    api = connect()
    documents = export.documents(api)
    for path in export.write(documents, args.directory, force=args.force):
        print(path.relative_to(args.directory))
    kinds = [d.kind for d in documents]
    connections, pipelines = kinds.count("Connection"), kinds.count("Pipeline")
    print(f"Wrote {_plural(connections, 'connection')} and {_plural(pipelines, 'pipeline')} to {args.directory}.")
    secrets = sorted(
        name
        for document in documents
        if document.kind == "Connection"
        for name in map(env_name, document.spec["config"].values())
        if name is not None
    )
    if secrets:
        print("The files name these secrets, to be set where they are applied:")
        for name in secrets:
            print(f"  {name}")
    return 0


def main(argv: list[str] | None = None, *, connect: Callable[[], Api] = from_env) -> int:
    try:
        args = _parser().parse_args(argv)
    except _Usage as exc:
        print(exc, file=sys.stderr)
        return 1
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    try:
        return args.run(args, connect)
    except FilesError as exc:
        for problem in exc.problems:
            print(f"ferryman: {problem}", file=sys.stderr)
    except (ApiError, export.ExportError, OSError) as exc:
        print(f"ferryman: {exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
