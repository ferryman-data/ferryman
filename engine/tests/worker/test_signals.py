import os
import signal
from dataroute.worker.signals import ShutdownFlag, install_signal_handler


def test_shutdown_flag_starts_false():
    flag = ShutdownFlag()
    assert not flag.is_set()


def test_shutdown_flag_set():
    flag = ShutdownFlag()
    flag.set()
    assert flag.is_set()


def test_signal_handler_sets_flag():
    flag = ShutdownFlag()
    install_signal_handler(flag)
    os.kill(os.getpid(), signal.SIGTERM)
    assert flag.is_set()
