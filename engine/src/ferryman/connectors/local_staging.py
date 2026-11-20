import fcntl
import os
import shutil
import tempfile
from pathlib import Path

# A run's staging on the worker's own disk (Delta's local table, Snowflake's files waiting to be
# uploaded): a directory of its own under the temp directory, held by an flock the kernel releases
# when the process dies, so another worker on the host can tell a crashed run's from a live one's.

STAGING_PREFIX = "_dr_staging_"
LOCK_FILE = ".lock"


def take(root_name: str, staging_table: str) -> tuple[Path, int]:
    # A new directory for this run, and the open file holding its lock until release().
    root = Path(tempfile.gettempdir()) / root_name
    root.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix=f"{staging_table}-", dir=root))
    lock = os.open(path / LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)
    return path, lock


def release(path: Path, lock: int) -> None:
    shutil.rmtree(path, ignore_errors=True)
    os.close(lock)


def remove_stale(root_name: str, active_pipeline_ids: list[str], mine: set[Path]) -> int:
    # Another run's directory left on this host by a crash: removed unless its pipeline is active
    # or its run still holds the lock.
    active = {pid.replace("-", "") for pid in active_pipeline_ids}
    root = Path(tempfile.gettempdir()) / root_name
    removed = 0
    for path in root.iterdir() if root.is_dir() else ():
        name = path.name
        if path in mine or not name.startswith(STAGING_PREFIX):
            continue
        if name[len(STAGING_PREFIX) :].split("-", 1)[0] in active:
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
