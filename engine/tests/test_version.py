import json
import tomllib
from pathlib import Path

from dataroute import VERSION

ROOT = Path(__file__).resolve().parents[2]


def _pyproject_version():
    return tomllib.loads((ROOT / "engine" / "pyproject.toml").read_text())["project"]["version"]


def test_the_version_is_the_one_release_please_last_set():
    # release-please bumps pyproject.toml and records the release in its manifest; a hand edit
    # to either one alone would publish images under a version nobody released.
    manifest = json.loads((ROOT / ".release-please-manifest.json").read_text())
    assert _pyproject_version() == manifest["."]


def test_the_first_release_is_pre_1_0():
    # With no release tagged yet, release-please ignores the manifest's 0.0.0 and starts at its
    # initial-version, 1.0.0 unless set (measured on the first release run).
    config = json.loads((ROOT / "release-please-config.json").read_text())
    initial = config["packages"]["."]["initial-version"]
    assert initial.startswith("0.")


def test_the_lockfile_and_the_installed_package_carry_the_same_version():
    # The release workflow runs `uv lock` on the release PR, which release-please can't do; a
    # stale lock leaves every contributor's next `uv sync` with an unrelated diff.
    lock = tomllib.loads((ROOT / "engine" / "uv.lock").read_text())
    (engine,) = [p for p in lock["package"] if p["name"] == "dataroute-engine"]
    assert engine["version"] == _pyproject_version() == VERSION


def test_the_spa_has_no_version_of_its_own():
    # One product version: the SPA ships with the engine and is never published on its own.
    package = json.loads((ROOT / "web" / "package.json").read_text())
    lock = json.loads((ROOT / "web" / "package-lock.json").read_text())
    assert "version" not in package
    assert "version" not in lock and "version" not in lock["packages"][""]
