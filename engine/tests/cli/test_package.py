from pathlib import Path

import ferryman.cli


def test_the_command_speaks_only_to_the_api():
    # A second writer beside the API would skip its permissions, its checks and its audit log.
    modules = sorted(Path(ferryman.cli.__file__).parent.glob("*.py"))
    assert len(modules) >= 5
    for module in modules:
        text = module.read_text()
        for never in ("sqlalchemy", "ferryman.db", "ferryman.config", "get_session", "Settings"):
            assert never not in text, (module.name, never)
