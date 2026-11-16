import signal
import time

_POLL_SECONDS = 1.0


class ShutdownFlag:
    def __init__(self) -> None:
        self._set = False

    def set(self) -> None:
        self._set = True

    def is_set(self) -> bool:
        return self._set


def sleep_unless_stopping(flag: ShutdownFlag, seconds: float) -> None:
    # One time.sleep(seconds) resumes after the signal handler returns (PEP 475), so SIGTERM
    # during an idle wait left the process lingering for the whole of it. Short slices re-read
    # the flag; unlike Event.set() from a handler this can't deadlock.
    deadline = time.monotonic() + seconds
    while not flag.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(remaining, _POLL_SECONDS))


def install_signal_handler(flag: ShutdownFlag) -> None:
    def handler(signum, frame):
        flag.set()

    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)
