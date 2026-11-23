import argparse
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

import ferryman
from ferryman.cli import export, files, plan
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
