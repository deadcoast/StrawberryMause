"""Dialog protocol/value regressions without creating windows or injecting input."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import cast

import pytest
from PySide6.QtCore import QCoreApplication

from maus.application.controller import DesktopController
from maus.application.storage import load_session
from maus.cli import DryRunBackend
from maus.domain.geometry import ScreenSpec
from maus.domain.session import Action, Event, Grid, Metadata
from maus.platforms.base import Display
from maus.ui.windows import abi, blob
from maus.ui.windows.bridge import NativeBridge
from maus.ui.windows.dialogs import DialogService, Field, Preview, Values
from maus.ui.windows.packets import Payload, Reader, Value
from maus.ui.windows.presenter import NativePresenter
from maus.ui.windows.workflows import NativeWorkflows


class Bridge:
    def __init__(self) -> None:
        self.closed = False
        self.messages: list[tuple[int, bytes]] = []
        self.blobs: dict[int, tuple[int, int, int, bytes]] = {}
        self.transfers: list[bytes] = []
        self.next = 1

    def apply(self, kind: int, payload: bytes, **identity: int) -> None:
        self.messages.append((kind, payload))

    def upload_blob(
        self,
        kind: int,
        total: int,
        chunks: Iterable[bytes],
        *,
        owner: int,
        revision: int,
    ) -> int:
        pieces = list(chunks)
        assert all(0 < len(p) <= abi.MAUS_MAX_PACKET_BYTES for p in pieces)
        raw = b''.join(pieces)
        assert len(raw) == total
        token = self.next
        self.next += 1
        self.blobs[token] = owner, revision, kind, raw
        self.transfers.append(raw)
        return token

    def read_blob(self, token: int, *, owner: int, revision: int) -> tuple[int, bytes]:
        actual_owner, actual_revision, kind, raw = self.blobs[token]
        if (owner, revision) != (actual_owner, actual_revision):
            raise ValueError('stale token')
        return kind, raw

    def release_blob(self, token: int) -> None:
        del self.blobs[token]

    def close(self) -> None:
        self.closed = True


def reply(
    service: DialogService,
    identifier: int,
    values: list[Value],
    *,
    revision: int = 0,
    changed: bool = False,
    result: int = abi.MAUS_DIALOG_ACCEPT,
    tokens: dict[int, tuple[int, int]] | None = None,
) -> None:
    fixed = abi.MausDialogReplyV1()
    fixed.context.edit_revision = 1
    fixed.dialog_id, fixed.input_revision, fixed.result = identifier, revision, result
    payload = Payload(fixed)
    fields = []
    for index, value in enumerate(values, 1):
        item = abi.MausDialogFieldV1(index, abi.MAUS_FIELD_CHANGED if changed else 0)
        item.value = payload.value(value)
        if tokens and index in tokens:
            item.value.kind, item.value.data.u64 = tokens[index]
        fields.append(item)
    fixed.fields = payload.array(fields, abi.MausDialogFieldV1)
    header = abi.MausPacketV1()
    header.document_token, header.view_revision = 1, 1
    header.kind = (
        abi.MAUS_COMMAND_DIALOG_CHANGE if changed else abi.MAUS_COMMAND_DIALOG_RESULT
    )
    assert service.handle(header, Reader(payload.finish()))


def create() -> tuple[DialogService, Bridge, list[str]]:
    bridge = Bridge()
    errors: list[str] = []
    service = DialogService(
        cast(NativeBridge, bridge), lambda: (1, 1, 1), errors.append
    )
    return service, bridge, errors


def test_exact_large_duplicate_text_lists_and_utf16_chunks() -> None:
    values = ['', ' duplicate ', ' duplicate ', 'a\n"b\\c', '🍓' * 100000, '\ud800']
    chunks = list(blob.list_chunks(values))
    assert max(map(len, chunks)) <= abi.MAUS_MAX_PACKET_BYTES
    assert sum(map(len, chunks)) == blob.list_size(values)
    assert blob.decode_list(b''.join(chunks)) == values
    for invalid in (b'', b'\x01' * 8, b''.join(chunks) + b'extra'):
        with pytest.raises(ValueError):
            blob.decode_list(invalid)


def test_initial_preview_exact_integer_and_large_field_tokens() -> None:
    service, bridge, errors = create()
    tags = ['x', 'x', '', '🍓' * 100000]
    accepted: list[Values] = []
    identifier = service.form(
        'Exact values',
        [Field('time', 'Time', 2**60 + 1), Field('tags', 'Tags', tags)],
        accepted.append,
    )
    assert bridge.messages[0][0] == abi.MAUS_UPDATE_DIALOG
    preview = Reader(bridge.messages[1][1]).record(abi.MausDialogPreviewV1)
    assert preview.valid == 1 and preview.input_revision == 0
    assert blob.decode_list(bridge.transfers[0]) == tags
    assert not bridge.blobs
    token = bridge.upload_blob(
        abi.MAUS_BLOB_UTF16_LIST,
        blob.list_size(tags),
        blob.list_chunks(tags),
        owner=identifier,
        revision=0,
    )
    reply(
        service,
        identifier,
        [2**60 + 1, []],
        tokens={2: (abi.MAUS_VALUE_TEXT_LIST_TOKEN, token)},
    )
    assert accepted == [{'time': 2**60 + 1, 'tags': tags}]
    assert bridge.messages[-1][0] == abi.MAUS_UPDATE_DIALOG_CLOSE
    assert not bridge.blobs and not errors


def test_latest_input_preview_and_failed_validation_gate_accept() -> None:
    service, bridge, errors = create()
    accepted: list[Values] = []
    identifier = service.form(
        'Time', [Field('time', 'Time', 5, minimum=0, maximum=10)], accepted.append
    )
    reply(service, identifier, [20], revision=1, changed=True)
    preview = Reader(bridge.messages[-1][1]).record(abi.MausDialogPreviewV1)
    assert preview.valid == 0
    reply(service, identifier, [20], revision=1)
    assert not accepted
    reply(service, identifier, [7], revision=2, changed=True)
    reply(service, identifier, [5], revision=0)
    assert not accepted and errors
    reply(service, identifier, [7], revision=2)
    assert accepted == [{'time': 7}]


def test_failed_accept_retains_values_and_allows_same_value_retry() -> None:
    service, bridge, errors = create()
    attempts: list[Values] = []

    def accept(values: Values) -> None:
        attempts.append(values)
        if len(attempts) == 1:
            raise OSError('Destination unavailable')

    identifier = service.form('Save', [Field('name', 'Name', ' keep ')], accept)
    reply(service, identifier, [' keep '])
    assert bridge.messages[-1][0] == abi.MAUS_UPDATE_DIALOG_PREVIEW
    assert Reader(bridge.messages[-1][1]).record(abi.MausDialogPreviewV1).valid == 1
    reply(service, identifier, [' keep '])
    assert len(attempts) == 2 and errors == ['Destination unavailable']
    assert bridge.messages[-1][0] == abi.MAUS_UPDATE_DIALOG_CLOSE


def test_dirty_save_failure_keeps_confirmation_for_successful_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, bridge, errors = create()
    controller = DesktopController(None, (), tmp_path / 'recovery')
    destination = tmp_path / 'existing.maus'
    controller.save(destination)
    original_bytes = destination.read_bytes()
    metadata = Metadata(('keep',), 'unsaved content', '')
    controller.edit(controller.editor.set_metadata, metadata)
    workflow = NativeWorkflows(
        controller, service, notify=lambda text: None, refresh=lambda: None
    )
    workflow.new()
    identifier = Reader(bridge.messages[-2][1]).record(abi.MausDialogV1).dialog_id

    def fail_save(*args: object) -> None:
        raise OSError('controlled disk failure')

    with monkeypatch.context() as failure:
        failure.setattr('maus.application.controller.save_session', fail_save)
        reply(service, identifier, [], result=abi.MAUS_DIALOG_SAVE)
    assert controller.editor.dirty
    assert controller.editor.session.metadata == metadata
    assert destination.read_bytes() == original_bytes
    assert bridge.messages[-1][0] != abi.MAUS_UPDATE_DIALOG_CLOSE

    reply(service, identifier, [], result=abi.MAUS_DIALOG_SAVE)
    assert load_session(destination).metadata == metadata
    assert controller.path is None and not controller.editor.dirty
    assert controller.editor.session.metadata != metadata
    assert bridge.messages[-1][0] == abi.MAUS_UPDATE_DIALOG_CLOSE
    assert not errors


def test_pending_range_cannot_change_during_playback_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QCoreApplication.instance() or QCoreApplication([])
    assert app
    controller = DesktopController(
        DryRunBackend(), (Display('test', 'Test', ScreenSpec(100, 100)),), tmp_path
    )
    controller.edit(
        controller.editor.insert,
        Event('a', 100, Grid(0.5, 0.5), Action('move', 'left', ())),
    )
    bridge = Bridge()
    presenter = NativePresenter(
        controller,
        bridge_factory=lambda *args: cast(NativeBridge, bridge),
        quit_on_close=False,
    )
    pending: list[Callable[[], None]] = []
    monkeypatch.setattr(
        controller, '_start_worker', lambda work, name: pending.append(work)
    )
    try:
        presenter.set_range()
        identifier = next(iter(presenter.dialogs._dialogs))
        reply(presenter.dialogs, identifier, [10, 70], revision=1, changed=True)
        presenter.play()
        assert controller.state == 'playing'
        # The worker body is held: startup has not emitted its preview yet,
        # so the document identity still matches the queued range acceptance.
        reply(presenter.dialogs, identifier, [10, 70], revision=1)
        assert presenter.playback_range is None
        assert 'Stop the current operation' in presenter.error
        assert bridge.messages[-1][0] == abi.MAUS_UPDATE_DIALOG_PREVIEW
    finally:
        controller._state('idle', 'Held worker discarded')
        presenter.close_resources()


def test_success_closes_original_dialog_only_when_callback_opens_next_step() -> None:
    service, bridge, errors = create()
    next_dialog = []

    def accept(values: Values) -> None:
        next_dialog.append(
            service.message('Next', 'Review next step', lambda result: None)
        )

    first = service.form('First', [], accept)
    reply(service, first, [])
    close = Reader(bridge.messages[-1][1]).record(abi.MausDialogReplyV1)
    assert close.dialog_id == first and next_dialog[0] != first
    reply(service, next_dialog[0], [], result=abi.MAUS_DIALOG_CANCEL)
    assert not errors


def test_readonly_type_change_and_missing_fields_cannot_apply() -> None:
    service, _, errors = create()
    accepted: list[Values] = []
    identifier = service.form(
        'Author',
        [Field('author', 'Author', 'original', readonly=True)],
        accepted.append,
    )
    reply(service, identifier, ['changed'], revision=1, changed=True)
    reply(service, identifier, ['changed'], revision=1)
    reply(service, identifier, [], revision=1)
    assert not accepted and errors


def test_validation_cannot_mutate_retained_list_snapshot() -> None:
    service, _, errors = create()
    accepted: list[Values] = []

    def validate(values: Values) -> Preview:
        cast(list[str], values['tags']).append('validator mutation')
        return Preview(True, 'Okay')

    identifier = service.form(
        'Tags', [Field('tags', 'Tags', ['exact'])], accepted.append, validate=validate
    )
    reply(service, identifier, [['exact']])
    assert accepted == [{'tags': ['exact']}] and not errors


def test_message_default_cancel_and_file_filter_metadata() -> None:
    service, bridge, errors = create()
    done: list[str] = []
    identifier = service.message(
        'Unsaved', 'Save changes?', done.append, buttons=('save', 'discard', 'cancel')
    )
    initial = Reader(bridge.messages[0][1]).record(abi.MausDialogV1)
    assert initial.default_result == abi.MAUS_DIALOG_CANCEL
    reply(service, identifier, [], result=abi.MAUS_DIALOG_DISCARD)
    assert done == ['discard']
    paths = []
    identifier = service.open_file(
        'Open', paths.append, filters=(('Maus', '*.maus;*.json'),), start='C:/sessions'
    )
    initial = Reader(bridge.messages[-2][1]).record(abi.MausDialogV1)
    assert initial.kind == abi.MAUS_DIALOG_OPEN_FILE and initial.fields.count == 2
    reply(service, identifier, [], result=abi.MAUS_DIALOG_CANCEL)
    assert paths == [None] and not errors


def test_window_close_cancels_help_without_a_visible_cancel_button() -> None:
    service, bridge, errors = create()
    done: list[str] = []
    identifier = service.message(
        'Help',
        'Keyboard shortcuts',
        done.append,
        buttons=('accept',),
        default='accept',
    )
    # Native WM_CLOSE always queues CANCEL before hiding the dialog, including
    # the Help message whose only visible action button is Apply.
    reply(service, identifier, [], result=abi.MAUS_DIALOG_CANCEL)
    assert identifier not in service._dialogs
    assert done == ['cancel']
    assert bridge.messages[-1][0] == abi.MAUS_UPDATE_DIALOG_CLOSE
    assert not errors


@pytest.mark.parametrize('result', [abi.MAUS_DIALOG_SAVE, abi.MAUS_DIALOG_DISCARD])
def test_window_cancellation_does_not_enable_unavailable_actions(result: int) -> None:
    service, _, errors = create()
    done: list[str] = []
    identifier = service.message(
        'Help',
        'Keyboard shortcuts',
        done.append,
        buttons=('accept',),
        default='accept',
    )
    reply(service, identifier, [], result=result)
    assert identifier in service._dialogs and not done
    assert errors == ['Native dialog returned an unavailable result']


def test_stale_blob_rejected_and_released_and_cancel_all_never_accepts() -> None:
    service, bridge, errors = create()
    accepted: list[Values] = []
    identifier = service.form('Text', [Field('text', 'Text', '')], accepted.append)
    token = bridge.upload_blob(
        abi.MAUS_BLOB_UTF16, 2, [b'x\x00'], owner=identifier, revision=99
    )
    reply(
        service,
        identifier,
        [''],
        revision=1,
        changed=True,
        tokens={1: (abi.MAUS_VALUE_TEXT_TOKEN, token)},
    )
    assert errors == ['stale token'] and not bridge.blobs
    service.cancel_all()
    reply(service, identifier, [''])
    assert not accepted


def test_failed_native_close_never_repeats_successful_domain_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, bridge, errors = create()
    accepted: list[Values] = []
    identifier = service.form('Commit once', [], accepted.append)
    original = bridge.apply
    failed = False

    def apply(kind: int, payload: bytes, **identity: int) -> None:
        nonlocal failed
        if kind == abi.MAUS_UPDATE_DIALOG_CLOSE and not failed:
            failed = True
            raise RuntimeError('Close temporarily failed')
        original(kind, payload, **identity)

    monkeypatch.setattr(bridge, 'apply', apply)
    reply(service, identifier, [])
    reply(service, identifier, [])
    assert accepted == [{}] and errors == ['Close temporarily failed']
    assert bridge.messages[-1][0] == abi.MAUS_UPDATE_DIALOG_CLOSE


@pytest.mark.parametrize('changed', [False, True])
def test_completed_dialog_close_retry_never_cancels_or_previews_committed_values(
    monkeypatch: pytest.MonkeyPatch, changed: bool
) -> None:
    service, bridge, errors = create()
    accepted: list[Values] = []
    cancelled: list[bool] = []
    identifier = service.form(
        'Commit once',
        [Field('value', 'Value', 'original')],
        accepted.append,
        on_cancel=lambda: cancelled.append(True),
    )
    original = bridge.apply

    def fail_close(kind: int, payload: bytes, **identity: int) -> None:
        if kind == abi.MAUS_UPDATE_DIALOG_CLOSE:
            raise RuntimeError('Close temporarily failed')
        original(kind, payload, **identity)

    with monkeypatch.context() as failure:
        failure.setattr(bridge, 'apply', fail_close)
        reply(service, identifier, ['original'])
    assert accepted == [{'value': 'original'}]
    assert identifier in service._dialogs
    if changed:
        reply(service, identifier, ['later'], changed=True, revision=1)
    else:
        reply(service, identifier, [], result=abi.MAUS_DIALOG_CANCEL)
    assert not cancelled
    assert identifier not in service._dialogs
    assert bridge.messages[-1][0] == abi.MAUS_UPDATE_DIALOG_CLOSE
    assert errors == ['Close temporarily failed']


@pytest.mark.native
def test_real_hidden_dialog_roundtrip_preserves_large_lists_and_integer() -> None:
    import ctypes as c
    import sys
    from pathlib import Path

    from PySide6.QtCore import QCoreApplication

    if sys.platform != 'win32':
        pytest.skip('Windows hidden HWND boundary')
    path = Path(__file__).resolve().parents[1] / (
        'src/maus/ui/windows/bin/win_amd64/maus_host.dll'
    )
    if not path.is_file():
        pytest.skip('Build the complete native host first')
    application = QCoreApplication.instance() or QCoreApplication([])
    errors: list[str] = []
    accepted: list[Values] = []
    service: DialogService

    def on_command(header: abi.MausPacketV1, reader: Reader) -> None:
        service.handle(header, reader)

    bridge = NativeBridge(
        on_command,
        errors.append,
        library=c.CDLL(str(path)),
    )
    service = DialogService(bridge, lambda: (1, 1, 1), errors.append)
    os = c.WinDLL('user32', use_last_error=True)
    os.GetWindow.argtypes = [c.c_void_p, c.c_uint32]
    os.GetWindow.restype = c.c_void_p
    os.GetDlgItem.argtypes = [c.c_void_p, c.c_int]
    os.GetDlgItem.restype = c.c_void_p
    os.SetWindowTextW.argtypes = [c.c_void_p, c.c_wchar_p]
    os.SendMessageW.argtypes = [c.c_void_p, c.c_uint32, c.c_size_t, c.c_ssize_t]
    os.SendMessageW.restype = c.c_ssize_t
    os.IsWindowVisible.argtypes = [c.c_void_p]
    os.IsWindowEnabled.argtypes = [c.c_void_p]
    os.IsWindow.argtypes = [c.c_void_p]
    callback_type = c.WINFUNCTYPE(c.c_int, c.c_void_p, c.c_ssize_t)
    os.EnumThreadWindows.argtypes = [c.c_uint32, callback_type, c.c_ssize_t]
    try:
        state = abi.MausStateV1(
            edit_revision=1,
            speed=1,
            overlay_opacity=0.75,
            node_size_dip=12,
            path_width_dip=1,
        )
        payload = Payload(state)
        state.title, state.status = (
            payload.text('Hidden dialog check'),
            payload.text('Ready'),
        )
        bridge.apply(abi.MAUS_UPDATE_STATE, payload.finish(), document=1, revision=1)
        info = bridge.diagnostics()
        assert not os.IsWindowVisible(info.host_hwnd)
        tags = ['', ' duplicate ', ' duplicate ', 'line\nquote"', '🍓' * 40000]
        identifier = service.form(
            'Owned hidden service check',
            [
                Field('time', 'Time', 2**60 + 1),
                Field('tags', 'Tags', tags),
            ],
            accepted.append,
        )
        windows: list[int] = []

        def collect(hwnd: int, unused: int) -> int:
            if os.GetWindow(hwnd, 4) == info.host_hwnd:
                windows.append(hwnd)
            return 1

        callback = callback_type(collect)
        assert os.EnumThreadWindows(info.owner_thread_id, callback, 0)
        candidates = [hwnd for hwnd in windows if os.GetDlgItem(hwnd, 1000)]
        assert len(candidates) == 1
        hwnd = candidates[0]
        assert not os.IsWindowVisible(hwnd)
        edit, apply_button = os.GetDlgItem(hwnd, 1000), os.GetDlgItem(hwnd, 1)
        assert os.IsWindowEnabled(apply_button)

        class Rect(c.Structure):
            _fields_ = [
                ('left', c.c_long),
                ('top', c.c_long),
                ('right', c.c_long),
                ('bottom', c.c_long),
            ]

        class Font(c.Structure):
            _fields_ = [
                ('height', c.c_long),
                ('width', c.c_long),
                ('escapement', c.c_long),
                ('orientation', c.c_long),
                ('weight', c.c_long),
                ('attributes', c.c_byte * 8),
                ('face', c.c_wchar * 32),
            ]

        gdi = c.WinDLL('gdi32', use_last_error=True)
        gdi.GetObjectW.argtypes = [c.c_void_p, c.c_int, c.c_void_p]
        os.GetWindowRect.argtypes = [c.c_void_p, c.POINTER(Rect)]
        os.GetWindowTextW.argtypes = [c.c_void_p, c.c_wchar_p, c.c_int]
        original = Rect()
        assert os.GetWindowRect(edit, c.byref(original))
        # Synthetic owned window message tests layout only, without activation,
        # physical DPI changes or any keyboard/mouse injection.
        suggested = Rect(0, 0, 1100, 950)
        os.SendMessageW(hwnd, 0x02E0, 192 | (192 << 16), c.addressof(suggested))
        font = Font()
        assert gdi.GetObjectW(
            os.SendMessageW(edit, 0x0031, 0, 0), c.sizeof(font), c.byref(font)
        )
        assert font.height == -28
        resized = Rect()
        assert os.GetWindowRect(edit, c.byref(resized))
        assert resized.bottom - resized.top == 52
        text = c.create_unicode_buffer(100)
        assert os.GetWindowTextW(edit, text, len(text))
        assert text.value == str(2**60 + 1)
        assert os.IsWindowEnabled(apply_button)
        assert not os.IsWindowVisible(hwnd)
        os.GetGuiResources.argtypes = [c.c_void_p, c.c_uint32]
        os.GetGuiResources.restype = c.c_uint32
        before_fonts = os.GetGuiResources(c.c_void_p(-1), 0)
        for dpi in (96, 144, 192) * 3:
            os.SendMessageW(hwnd, 0x02E0, dpi | (dpi << 16), c.addressof(suggested))
            assert gdi.GetObjectW(
                os.SendMessageW(edit, 0x0031, 0, 0), c.sizeof(font), c.byref(font)
            )
            assert font.height == -(14 * dpi // 96)
        assert os.GetGuiResources(c.c_void_p(-1), 0) == before_fonts
        assert os.SetWindowTextW(edit, str(2**60 + 3))
        assert not os.IsWindowEnabled(apply_button)
        # Direct owner-thread message drain; no synthetic mouse/keyboard input.
        bridge._drain()
        assert os.IsWindowEnabled(apply_button)
        os.SendMessageW(hwnd, 0x111, 1, 0)
        bridge._drain()
        assert accepted == [{'time': 2**60 + 3, 'tags': tags}]
        assert not os.IsWindow(hwnd)
        assert bridge.diagnostics().owned_blob_bytes == 0
        assert not errors and identifier > 0
    finally:
        service.cancel_all()
        bridge.close()
        application.processEvents()
