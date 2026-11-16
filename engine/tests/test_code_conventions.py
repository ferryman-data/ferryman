import ast
from pathlib import Path

import pytest

_ENGINE = Path(__file__).resolve().parents[1]
# Migrations keep the header alembic writes (the revision's ids), which is a module docstring.
_CHECKED = [p for d in ("src", "tests", "scripts") for p in sorted((_ENGINE / d).rglob("*.py"))]
_DOCUMENTABLE = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def test_the_checked_files_are_found():
    assert len(_CHECKED) > 100


@pytest.mark.parametrize("path", _CHECKED, ids=lambda p: str(p.relative_to(_ENGINE)))
def test_no_docstrings(path):
    # engine/CLAUDE.md: no docstrings. ruff has no rule that forbids one.
    found = [
        f"{getattr(node, 'name', 'module')}:{node.body[0].lineno}"
        for node in ast.walk(_tree(path))
        if isinstance(node, _DOCUMENTABLE) and ast.get_docstring(node, clean=False) is not None
    ]
    assert found == []


@pytest.mark.parametrize("path", _CHECKED, ids=lambda p: str(p.relative_to(_ENGINE)))
def test_no_legacy_query_api(path):
    # engine/CLAUDE.md: `session.scalars(sa.select(...))`, never `session.query(...)`.
    found = [
        node.lineno
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "query"
    ]
    assert found == []
