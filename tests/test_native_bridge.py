"""Hidden owned Win32 host dispatches through QtCore; no cursor/input injection."""

import ctypes as c
import os
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication

from maus.ui.windows import abi
from maus.ui.windows.bridge import NativeBridge
from maus.ui.windows.packets import Reader


@pytest.fixture
def library() -> c.CDLL:
    path = Path('src/maus/ui/windows/bin/win_amd64/maus_host.dll').resolve()
    if not path.is_file():
        pytest.skip('Build the complete native host before its hidden QtCore tests')
    return c.CDLL(str(path))


def until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 2
    while not condition() and time.monotonic() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.001)
    assert condition()


def post_owned_command(bridge: NativeBridge, kind: int) -> None:
    info = bridge.diagnostics()
    assert info.process_id == os.getpid() and not info.windows_visible
    user = c.WinDLL('user32')
    user.PostMessageW.argtypes = [c.c_void_p, c.c_uint32, c.c_size_t, c.c_ssize_t]
    user.PostMessageW.restype = c.c_int
    assert user.PostMessageW(info.host_hwnd, 0x111, kind, 0)


def test_hidden_native_command_and_explicit_teardown(library: c.CDLL) -> None:
    app = QCoreApplication.instance() or QCoreApplication([])
    assert app
    commands = []
    failures = []
    bridge = NativeBridge(
        lambda header, reader: commands.append(header.kind),
        failures.append,
        library=library,
    )
    try:
        post_owned_command(bridge, abi.MAUS_COMMAND_STOP)
        until(lambda: bool(commands))
        assert commands == [abi.MAUS_COMMAND_STOP]
        assert not failures
    finally:
        bridge.close()
    bridge.close()
    assert bridge.closed
    with pytest.raises(RuntimeError, match='closed'):
        bridge.diagnostics()


def test_command_handler_failure_reaches_owner_stop_callback(library: c.CDLL) -> None:
    app = QCoreApplication.instance() or QCoreApplication([])
    assert app
    failures = []

    def broken(header: abi.MausPacketV1, reader: Reader) -> None:
        raise ValueError('controlled presenter failure')

    bridge = NativeBridge(broken, failures.append, library=library)
    try:
        post_owned_command(bridge, abi.MAUS_COMMAND_STOP)
        until(lambda: bool(failures))
        assert 'controlled presenter failure' in failures[0]
    finally:
        bridge.close()


def test_command_can_close_bridge_without_a_following_null_handle_read(
    library: c.CDLL,
) -> None:
    app = QCoreApplication.instance() or QCoreApplication([])
    assert app
    failures: list[str] = []

    def close(header: abi.MausPacketV1, reader: Reader) -> None:
        bridge.close()

    bridge = NativeBridge(close, failures.append, library=library)
    post_owned_command(bridge, abi.MAUS_COMMAND_STOP)
    until(lambda: bridge.closed)
    QCoreApplication.processEvents()
    assert not failures
