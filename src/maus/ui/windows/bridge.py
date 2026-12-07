"""Owner-thread QtCore dispatch for the bounded native UI command queue."""

from __future__ import annotations

import ctypes as c
import secrets
from collections.abc import Callable, Iterable
from threading import get_ident

from PySide6.QtCore import QCoreApplication, QObject, Qt, QTimer, Signal, Slot

from maus.ui.windows import abi
from maus.ui.windows.loader import load_native
from maus.ui.windows.packets import Reader, decode_packet, encode_packet, uint


class NativeUpdateError(RuntimeError):
    """Preserve the ABI result while keeping the existing RuntimeError contract."""

    def __init__(self, message: str, result: int) -> None:
        super().__init__(f'{message} ({result})')
        self.result = result


class NativeBridge(QObject):
    """Keep the DLL, callback and native handle alive until explicit teardown.

    Native callbacks only enqueue a Qt drain. The presenter runs after the
    native callback returns; no domain work happens inside a Win32 procedure.
    A separate timer detects callback/queue failure and requests owner shutdown.
    """

    _wake = Signal()

    def __init__(
        self,
        on_command: Callable[[abi.MausPacketV1, Reader], None],
        on_failure: Callable[[str], None],
        *,
        library: c.CDLL | None = None,
        queue_commands: int = 0,
        queue_bytes: int = 0,
    ) -> None:
        super().__init__()
        if QCoreApplication.instance() is None:
            raise RuntimeError('Create QCoreApplication before the native bridge')
        self._owner = get_ident()
        self._library = library if library is not None else load_native()
        self._handle = c.c_void_p()
        self._on_command, self._on_failure = on_command, on_failure
        self._creating, self._closing, self._draining = True, False, False
        self._callback_error: BaseException | None = None
        self.failure: str | None = None
        self.instance_token = secrets.randbits(64) or 1
        self._buffer = c.create_string_buffer(abi.MAUS_MAX_COMMAND_BYTES)
        self._callback = abi.MausWakeFn(self._native_wake)
        self._wake.connect(self._drain, Qt.ConnectionType.QueuedConnection)
        self._poller = QTimer(self)
        self._poller.setInterval(100)
        self._poller.timeout.connect(self._poll_failure)
        self._bind()
        title = f'StrawberryMaus · {self.instance_token:016x}'.encode('utf-16-le')
        options = abi.MausCreateV1(
            c.sizeof(abi.MausCreateV1),
            abi.MAUS_ABI_V1,
            self._callback,
            None,
            self.instance_token,
            uint(queue_commands, 32),
            uint(queue_bytes, 32),
            abi.MausTextV1(0, len(title) // 2),
        )
        self._check(
            self._library.maus_ui_create(
                c.byref(options), title, len(title), c.byref(self._handle)
            )
        )
        self._creating = False
        if self.closed:
            raise RuntimeError('Native UI returned an empty handle')
        if self._callback_error is not None:
            self.close()
            raise RuntimeError('Native UI called Python before creation completed')
        self._poller.start()

    def _bind(self) -> None:
        signatures = {
            'maus_ui_create': [
                c.POINTER(abi.MausCreateV1),
                c.c_void_p,
                c.c_uint32,
                c.POINTER(c.c_void_p),
            ],
            'maus_ui_apply': [c.c_void_p, c.c_void_p, c.c_uint32],
            'maus_ui_next_command': [
                c.c_void_p,
                c.c_void_p,
                c.c_uint32,
                c.POINTER(c.c_uint32),
            ],
            'maus_ui_copy_error': [
                c.c_void_p,
                c.POINTER(c.c_uint16),
                c.c_uint32,
                c.POINTER(c.c_uint32),
            ],
            'maus_ui_get_diagnostics': [c.c_void_p, c.POINTER(abi.MausDiagnosticsV1)],
            'maus_ui_destroy': [c.POINTER(c.c_void_p)],
            'maus_ui_blob_begin': [
                c.c_void_p,
                c.POINTER(abi.MausBlobInfoV1),
                c.POINTER(c.c_uint64),
            ],
            'maus_ui_blob_append': [
                c.c_void_p,
                c.c_uint64,
                c.c_uint64,
                c.c_void_p,
                c.c_uint32,
            ],
            'maus_ui_blob_seal': [c.c_void_p, c.c_uint64],
            'maus_ui_blob_info': [
                c.c_void_p,
                c.c_uint64,
                c.POINTER(abi.MausBlobInfoV1),
            ],
            'maus_ui_blob_read': [
                c.c_void_p,
                c.c_uint64,
                c.c_uint64,
                c.c_void_p,
                c.c_uint32,
                c.POINTER(c.c_uint32),
            ],
            'maus_ui_blob_release': [c.c_void_p, c.POINTER(c.c_uint64)],
        }
        for name, arguments in signatures.items():
            function = getattr(self._library, name)
            function.argtypes, function.restype = arguments, c.c_int32

    @property
    def closed(self) -> bool:
        return self._handle.value is None

    def _require_owner(self) -> None:
        if get_ident() != self._owner:
            raise RuntimeError('Native UI operation belongs to its owner thread')
        if self.closed:
            raise RuntimeError('Native UI is closed')

    def error_text(self) -> str:
        count = c.c_uint32()
        self._library.maus_ui_copy_error(self._handle, None, 0, c.byref(count))
        if not count.value or count.value > abi.MAUS_MAX_PACKET_BYTES // 2:
            return 'Native UI operation failed'
        buffer = (c.c_uint16 * count.value)()
        if (
            self._library.maus_ui_copy_error(
                self._handle, buffer, len(buffer), c.byref(count)
            )
            != abi.MAUS_OK
        ):
            return 'Native UI error could not be read'
        return bytes(buffer).decode('utf-16-le', errors='surrogatepass')

    def _check(self, result: int) -> None:
        if result != abi.MAUS_OK:
            raise NativeUpdateError(self.error_text(), result)

    def _native_wake(self, context: int | None) -> int:
        try:
            if self._creating:
                raise RuntimeError('Wake callback occurred during creation')
            if self._closing or self.closed:
                return abi.MAUS_E_CLOSED
            if get_ident() != self._owner:
                raise RuntimeError('Wake callback occurred outside the owner thread')
            self._wake.emit()
            return abi.MAUS_OK
        except BaseException as error:
            # ctypes must never swallow/print an exception and return an
            # undefined C result. The independent owner timer requests stop.
            self._callback_error = error
            return abi.MAUS_E_CALLBACK

    def _fail(self, message: str) -> None:
        if self.failure is None:
            self.failure = message
            self._on_failure(message)

    @Slot()
    def _poll_failure(self) -> None:
        if self.closed or self._closing:
            return
        if self._callback_error is not None:
            self._fail(str(self._callback_error) or 'Native callback failed')
            return
        try:
            if self.diagnostics().sticky_failure != abi.MAUS_OK:
                self._fail(self.error_text())
        except Exception as error:
            self._fail(str(error))

    @Slot()
    def _drain(self) -> None:
        if self.closed or self._closing or self._draining:
            return
        self._draining = True
        try:
            for _ in range(abi.MAUS_MAX_QUEUE_COMMANDS):
                if self.closed or self._closing:
                    return
                required = c.c_uint32()
                result = self._library.maus_ui_next_command(
                    self._handle, self._buffer, len(self._buffer), c.byref(required)
                )
                if result == abi.MAUS_EMPTY:
                    return
                self._check(result)
                if (
                    not c.sizeof(abi.MausPacketV1)
                    <= required.value
                    <= len(self._buffer)
                ):
                    raise RuntimeError('Native command returned an invalid byte count')
                header, reader = decode_packet(self._buffer.raw[: required.value])
                if self.failure is None or header.kind in (
                    abi.MAUS_COMMAND_STOP,
                    abi.MAUS_COMMAND_CLOSE,
                ):
                    self._on_command(header, reader)
            # Bounded work per Qt turn. The native queue remains armed until the
            # following EMPTY read; do not rely on another native enqueue to wake.
            self._wake.emit()
        except Exception as error:
            self._fail(str(error))
        finally:
            self._draining = False

    def apply(
        self,
        kind: int,
        payload: bytes,
        *,
        document: int,
        revision: int,
        request: int = 0,
    ) -> None:
        self._require_owner()
        packet = encode_packet(
            kind, payload, document=document, revision=revision, request=request
        )
        self._check(self._library.maus_ui_apply(self._handle, packet, len(packet)))

    def diagnostics(self) -> abi.MausDiagnosticsV1:
        self._require_owner()
        info = abi.MausDiagnosticsV1(c.sizeof(abi.MausDiagnosticsV1), abi.MAUS_ABI_V1)
        self._check(self._library.maus_ui_get_diagnostics(self._handle, c.byref(info)))
        if (
            info.struct_bytes != c.sizeof(info)
            or info.abi_version != abi.MAUS_ABI_V1
            or info.instance_token != self.instance_token
        ):
            raise RuntimeError('Native diagnostics identity does not match the UI')
        return info

    def upload_blob(
        self,
        kind: int,
        total: int,
        chunks: Iterable[bytes],
        *,
        owner: int,
        revision: int,
    ) -> int:
        self._require_owner()
        info = abi.MausBlobInfoV1(
            c.sizeof(abi.MausBlobInfoV1),
            abi.MAUS_ABI_V1,
            0,
            uint(owner),
            uint(revision),
            uint(total),
            uint(kind, 32),
            0,
        )
        token = c.c_uint64()
        self._check(
            self._library.maus_ui_blob_begin(
                self._handle, c.byref(info), c.byref(token)
            )
        )
        try:
            offset = 0
            for chunk in chunks:
                if (
                    not isinstance(chunk, bytes)
                    or not 0 < len(chunk) <= abi.MAUS_MAX_PACKET_BYTES
                ):
                    raise ValueError('Native blob chunk length/type is invalid')
                if offset + len(chunk) > total:
                    raise ValueError('Native blob exceeds its declared length')
                self._check(
                    self._library.maus_ui_blob_append(
                        self._handle, token, offset, chunk, len(chunk)
                    )
                )
                offset += len(chunk)
            if offset != total:
                raise ValueError('Native blob did not supply its declared length')
            self._check(self._library.maus_ui_blob_seal(self._handle, token))
            return token.value
        except BaseException:
            self._library.maus_ui_blob_release(self._handle, c.byref(token))
            raise

    def read_blob(self, token: int, *, owner: int, revision: int) -> tuple[int, bytes]:
        self._require_owner()
        info = abi.MausBlobInfoV1(c.sizeof(abi.MausBlobInfoV1), abi.MAUS_ABI_V1)
        self._check(
            self._library.maus_ui_blob_info(self._handle, uint(token), c.byref(info))
        )
        if (
            info.owner_id != owner
            or info.owner_revision != revision
            or info.token != token
            or info.flags != abi.MAUS_BLOB_SEALED
            or info.kind not in (abi.MAUS_BLOB_UTF16, abi.MAUS_BLOB_UTF16_LIST)
        ):
            raise ValueError('Native blob belongs to a stale or invalid transaction')
        result = bytearray()
        buffer = c.create_string_buffer(abi.MAUS_MAX_PACKET_BYTES)
        while len(result) < info.total_bytes:
            copied = c.c_uint32()
            self._check(
                self._library.maus_ui_blob_read(
                    self._handle,
                    token,
                    len(result),
                    buffer,
                    len(buffer),
                    c.byref(copied),
                )
            )
            if not 0 < copied.value <= min(len(buffer), info.total_bytes - len(result)):
                raise RuntimeError('Native blob returned an invalid chunk length')
            result.extend(buffer.raw[: copied.value])
        return info.kind, bytes(result)

    def release_blob(self, token: int) -> None:
        self._require_owner()
        value = c.c_uint64(uint(token))
        self._check(self._library.maus_ui_blob_release(self._handle, c.byref(value)))
        if value.value:
            raise RuntimeError('Native blob reference was not released')

    def close(self) -> None:
        if self.closed:
            return
        self._require_owner()
        self._closing = True
        self._poller.stop()
        try:
            self._check(self._library.maus_ui_destroy(c.byref(self._handle)))
            if not self.closed:
                raise RuntimeError('Native UI did not release its handle')
        finally:
            if not self.closed:
                self._closing = False
                self._poller.start()
