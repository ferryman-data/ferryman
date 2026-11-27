import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_the_engine_ships_the_repository_s_license():
    # A build sees only engine/, so the package carries a copy: one edited alone would ship
    # terms the repository doesn't state.
    assert (ROOT / "engine" / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()


def test_the_package_names_its_license_file():
    project = tomllib.loads((ROOT / "engine" / "pyproject.toml").read_text())["project"]
    assert project["license-files"] == ["LICENSE"]
