import os
import signal

from ferryman.worker.signals import ShutdownFlag, install_signal_handler


def test_shutdown_flag_starts_false():
    flag = ShutdownFlag()
    assert not flag.is_set()


def test_shutdown_flag_set():
    flag = ShutdownFlag()
    flag.set()
    assert flag.is_set()


def test_signal_handler_sets_flag():
    original_sigterm = signal.getsignal(signal.SIGTERM)
    original_sigint = signal.getsignal(signal.SIGINT)
    try:
        flag = ShutdownFlag()
        install_signal_handler(flag)
        os.kill(os.getpid(), signal.SIGTERM)
        assert flag.is_set()
    finally:
        signal.signal(signal.SIGTERM, original_sigterm)
        signal.signal(signal.SIGINT, original_sigint)
