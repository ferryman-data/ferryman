import fcntl
import os
import shutil
import tempfile
import time
from pathlib import Path

from ferryman.connectors.base import STAGING_PREFIX

# A run's staging on the worker's own disk (Delta's local table, Snowflake's files waiting to be
# uploaded): a directory of its own under the temp directory, held by an flock the kernel releases
# when the process dies, so another worker on the host can tell a crashed run's from a live one's.

LOCK_FILE = ".lock"
# A directory being made: locked under this name first, then renamed into place, so no cleanup
# ever sees a run's directory without its lock held.
_MAKING = ".making-"
# How long a directory left half-made (its process died before locking it) is kept.
_MAKING_GRACE_SECONDS = 3600
# Separates a run's staging table from its directory's suffix in the name. A name with "-" was made
# by an earlier version, which put the directory in place before locking it: such a directory is
# kept while its pipeline is active (a rolling upgrade can run both versions on one host).
_LOCKED_FIRST = "~"


def take(root_name: str, staging_table: str) -> tuple[Path, int]:
    # A new directory for this run, and the open file holding its lock until release().
    root = Path(tempfile.gettempdir()) / root_name
    root.mkdir(parents=True, exist_ok=True)
    making = Path(tempfile.mkdtemp(prefix=_MAKING, dir=root))
    lock = os.open(making / LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)
    path = root / f"{staging_table}{_LOCKED_FIRST}{making.name.removeprefix(_MAKING)}"
    os.rename(making, path)  # the open lock moves with it
    return path, lock


def release(path: Path, lock: int) -> None:
    shutil.rmtree(path, ignore_errors=True)
    os.close(lock)


def remove_stale(root_name: str, active_pipeline_ids: list[str], mine: set[Path]) -> int:
    # A directory left on this host by a run that died: removed when no run holds its lock, the
    # one test that tells for a directory take() made (never in place without its lock), whatever
    # its pipeline is doing: an earlier attempt of an active pipeline leaves one too. One an earlier
    # version made (its name has "-") may be in place before its lock: kept while its pipeline is
    # active.
    active = {pid.replace("-", "") for pid in active_pipeline_ids}
    root = Path(tempfile.gettempdir()) / root_name
    removed = 0
    for path in root.iterdir() if root.is_dir() else ():
        name = path.name
        if path in mine:
            continue
        if name.startswith(_MAKING):
            # Half made: its maker died before locking it, or is locking it now.
            try:
                old = time.time() - path.stat().st_mtime > _MAKING_GRACE_SECONDS
            except FileNotFoundError:
                continue
            if not old:
                continue
        elif not name.startswith(STAGING_PREFIX):
            continue
        elif _LOCKED_FIRST not in name and name[len(STAGING_PREFIX) :].split("-", 1)[0] in active:
            continue
        try:
            lock = os.open(path / LOCK_FILE, os.O_RDWR)
        except FileNotFoundError:
            lock = None
        try:
            if lock is not None:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
        finally:
            if lock is not None:
                os.close(lock)
    return removed
