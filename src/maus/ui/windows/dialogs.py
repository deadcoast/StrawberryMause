"""Revision-bound native forms; values and workflow decisions remain in Python."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, cast

from maus.ui.windows import abi, blob
from maus.ui.windows.packets import Payload, Reader, Value, uint

if TYPE_CHECKING:
    from maus.ui.windows.bridge import NativeBridge

Values = dict[str, Value]
Identity = tuple[int, int, int]


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    value: Value
    readonly: bool = field(default=False, kw_only=True)
    multiline: bool = field(default=False, kw_only=True)
    minimum: int | float | None = field(default=None, kw_only=True)
    maximum: int | float | None = field(default=None, kw_only=True)
    step: int | float | None = field(default=None, kw_only=True)
    choices: tuple[tuple[int, str], ...] = field(default=(), kw_only=True)
    help: str = field(default='', kw_only=True)


@dataclass(frozen=True)
class Preview:
    valid: bool
    text: str


@dataclass
class _Dialog:
    identifier: int
    identity: Identity
    fields: tuple[Field, ...]
    accept: Callable[[Values], object]
    cancel: Callable[[], None] | None
    validate: Callable[[Values], Preview] | None
    explanation: str
    buttons: tuple[str, ...]
    done: Callable[[str], object] | None = None
    revision: int = 0
    values: Values = field(default_factory=dict)
    valid: bool = False
    completed: bool = False


_RESULTS = {
    'cancel': abi.MAUS_DIALOG_CANCEL,
    'accept': abi.MAUS_DIALOG_ACCEPT,
    'save': abi.MAUS_DIALOG_SAVE,
    'discard': abi.MAUS_DIALOG_DISCARD,
}
_BUTTONS = {
    'cancel': abi.MAUS_DIALOG_BUTTON_CANCEL,
    'accept': abi.MAUS_DIALOG_BUTTON_ACCEPT,
    'save': abi.MAUS_DIALOG_BUTTON_SAVE,
    'discard': abi.MAUS_DIALOG_BUTTON_DISCARD,
}


def _copy_values(values: Values) -> Values:
    return {
        key: cast(Value, value.copy()) if isinstance(value, list) else value
        for key, value in values.items()
    }


class DialogService:
    def __init__(
        self,
        bridge: NativeBridge,
        identity: Callable[[], Identity],
        on_error: Callable[[str], None],
    ) -> None:
        self._bridge, self._identity, self._on_error = bridge, identity, on_error
        self._next = 1
        self._dialogs: dict[int, _Dialog] = {}

    def _apply(self, kind: int, payload: bytes, identity: Identity) -> None:
        self._bridge.apply(kind, payload, document=identity[0], revision=identity[1])

    def _value(
        self, payload: Payload, value: Value, dialog: _Dialog, tokens: list[int]
    ) -> abi.MausValueV1:
        if isinstance(value, str):
            kind, size, chunks = (
                abi.MAUS_BLOB_UTF16,
                blob.text_size(value),
                blob.text_chunks(value),
            )
        elif isinstance(value, list) and all(isinstance(v, str) for v in value):
            items = cast(list[str], value)
            kind, size, chunks = (
                abi.MAUS_BLOB_UTF16_LIST,
                blob.list_size(items),
                blob.list_chunks(items),
            )
        else:
            return payload.value(value)
        token = self._bridge.upload_blob(
            kind, size, chunks, owner=dialog.identifier, revision=dialog.revision
        )
        tokens.append(token)
        result = abi.MausValueV1()
        result.kind = (
            abi.MAUS_VALUE_TEXT_TOKEN
            if kind == abi.MAUS_BLOB_UTF16
            else abi.MAUS_VALUE_TEXT_LIST_TOKEN
        )
        result.data.u64 = token
        return result

    def _release(self, tokens: list[int]) -> None:
        for token in tokens:
            try:
                self._bridge.release_blob(token)
            except Exception as error:
                self._on_error(str(error))

    def _preview(self, dialog: _Dialog, override: Preview | None = None) -> None:
        try:
            result = override or self._validate(dialog, dialog.values)
        except Exception as error:
            result = Preview(False, str(error))
        dialog.valid = result.valid
        fixed = abi.MausDialogPreviewV1(
            dialog.identifier, dialog.revision, int(result.valid), 0
        )
        payload = Payload(fixed)
        tokens: list[int] = []
        try:
            fixed.explanation = self._value(payload, result.text, dialog, tokens)
            self._apply(
                abi.MAUS_UPDATE_DIALOG_PREVIEW, payload.finish(), dialog.identity
            )
        finally:
            self._release(tokens)

    def _validate(self, dialog: _Dialog, values: Values) -> Preview:
        for spec in dialog.fields:
            value = values[spec.key]
            original = spec.value
            if type(value) is not type(original):
                raise ValueError(f'{spec.label}: value type changed')
            if spec.readonly and value != original:
                raise ValueError(f'{spec.label}: read-only value changed')
            if isinstance(value, list) and not all(isinstance(v, str) for v in value):
                raise ValueError(f'{spec.label}: expected an ordered text list')
            if spec.choices and value not in {item[0] for item in spec.choices}:
                raise ValueError(f'{spec.label}: select a listed choice')
            if type(value) in (int, float):
                number = cast(int | float, value)
                if spec.minimum is not None and number < spec.minimum:
                    raise ValueError(f'{spec.label}: below minimum {spec.minimum}')
                if spec.maximum is not None and number > spec.maximum:
                    raise ValueError(f'{spec.label}: above maximum {spec.maximum}')
        result = (
            dialog.validate(_copy_values(values))
            if dialog.validate
            else Preview(True, dialog.explanation)
        )
        if not isinstance(result, Preview) or type(result.valid) is not bool:
            raise ValueError('Dialog validator must return Preview')
        return result

    def _open(
        self,
        title: str,
        fields: Sequence[Field],
        accept: Callable[[Values], object],
        *,
        explanation: str = '',
        validate: Callable[[Values], Preview] | None = None,
        on_cancel: Callable[[], None] | None = None,
        kind: int = abi.MAUS_DIALOG_FORM,
        buttons: tuple[str, ...] = ('accept', 'cancel'),
        default: str = 'cancel',
        done: Callable[[str], object] | None = None,
        filters: tuple[tuple[str, str], ...] = (),
    ) -> int:
        if len(fields) > abi.MAUS_MAX_DIALOG_FIELDS or len(
            {f.key for f in fields}
        ) != len(fields):
            raise ValueError('Dialog fields must have unique keys within the ABI limit')
        if (
            not buttons
            or len(set(buttons)) != len(buttons)
            or any(b not in _BUTTONS for b in buttons)
            or default not in buttons
        ):
            raise ValueError('Invalid native dialog buttons/default')
        dialog = _Dialog(
            uint(self._next),
            self._identity(),
            tuple(fields),
            accept,
            on_cancel,
            validate,
            explanation,
            buttons,
            done,
        )
        self._next += 1
        dialog.values = _copy_values({f.key: f.value for f in fields})
        fixed = abi.MausDialogV1(dialog.identifier, 0, kind, 0)
        fixed.buttons = sum(_BUTTONS[b] for b in buttons)
        fixed.default_result = _RESULTS[default]
        fixed.preferred_width_dip, fixed.preferred_height_dip = 640, 520
        payload = Payload(fixed)
        tokens: list[int] = []
        native_fields = []
        try:
            fixed.title = payload.text(title)
            fixed.explanation = payload.text('')
            presented = list(fields)
            if filters:
                presented.append(
                    Field(
                        '_filters',
                        '',
                        [s for pair in filters for s in pair],
                        readonly=True,
                    )
                )
            for index, spec in enumerate(presented, 1):
                if spec.value is None or (
                    isinstance(spec.value, list)
                    and not all(isinstance(v, str) for v in spec.value)
                ):
                    raise ValueError(
                        'Native form fields require scalar or text-list values'
                    )
                item = abi.MausDialogFieldV1(index, 0)
                item.label, item.help = (
                    payload.text(spec.label),
                    payload.text(spec.help),
                )
                item.value = self._value(payload, spec.value, dialog, tokens)
                if spec.readonly:
                    item.flags |= abi.MAUS_FIELD_READONLY
                if spec.multiline:
                    item.flags |= abi.MAUS_FIELD_MULTILINE
                for name, flag in (
                    ('minimum', abi.MAUS_FIELD_HAS_MIN),
                    ('maximum', abi.MAUS_FIELD_HAS_MAX),
                    ('step', abi.MAUS_FIELD_HAS_STEP),
                ):
                    value = getattr(spec, name)
                    if value is not None:
                        setattr(item, name, payload.value(value))
                        item.flags |= flag
                choices = []
                for identifier, label in spec.choices:
                    choice = abi.MausChoiceV1(
                        uint(identifier), payload.text(label), 0, 0
                    )
                    choices.append(choice)
                item.choices = payload.array(choices, abi.MausChoiceV1)
                if choices:
                    item.flags |= abi.MAUS_FIELD_CHOICE
                native_fields.append(item)
            fixed.fields = payload.array(native_fields, abi.MausDialogFieldV1)
            self._apply(abi.MAUS_UPDATE_DIALOG, payload.finish(), dialog.identity)
            self._dialogs[dialog.identifier] = dialog
            self._release(tokens)
            tokens.clear()
            self._preview(dialog)
        except Exception:
            if dialog.identifier in self._dialogs:
                self._close(dialog)
            raise
        finally:
            self._release(tokens)
        return dialog.identifier

    def form(
        self,
        title: str,
        fields: Sequence[Field],
        on_accept: Callable[[Values], object],
        *,
        explanation: str = '',
        validate: Callable[[Values], Preview] | None = None,
        on_cancel: Callable[[], None] | None = None,
    ) -> int:
        return self._open(
            title,
            fields,
            on_accept,
            explanation=explanation,
            validate=validate,
            on_cancel=on_cancel,
        )

    def message(
        self,
        title: str,
        text: str,
        done: Callable[[str], object],
        *,
        buttons: tuple[str, ...] = ('accept', 'cancel'),
        default: str = 'cancel',
    ) -> int:
        return self._open(
            title,
            (),
            lambda values: None,
            explanation=text,
            kind=abi.MAUS_DIALOG_MESSAGE,
            buttons=buttons,
            default=default,
            done=done,
        )

    def open_file(
        self,
        title: str,
        done: Callable[[Path | None], object],
        *,
        filters: tuple[tuple[str, str], ...],
        start: str = '',
    ) -> int:
        return self._file(title, done, filters, start, abi.MAUS_DIALOG_OPEN_FILE)

    def save_file(
        self,
        title: str,
        done: Callable[[Path | None], object],
        *,
        filters: tuple[tuple[str, str], ...],
        start: str = '',
    ) -> int:
        return self._file(title, done, filters, start, abi.MAUS_DIALOG_SAVE_FILE)

    def _file(
        self,
        title: str,
        done: Callable[[Path | None], object],
        filters: tuple[tuple[str, str], ...],
        start: str,
        kind: int,
    ) -> int:
        def cancelled() -> None:
            done(None)

        return self._open(
            title,
            (Field('path', 'File', start),),
            lambda values: done(Path(cast(str, values['path']))),
            kind=kind,
            filters=filters,
            on_cancel=cancelled,
            validate=lambda values: Preview(bool(values['path']), 'Choose a file.'),
        )

    def _close(self, dialog: _Dialog) -> None:
        if dialog.identifier not in self._dialogs:
            return
        reply = abi.MausDialogReplyV1()
        reply.dialog_id, reply.input_revision = dialog.identifier, dialog.revision
        self._apply(abi.MAUS_UPDATE_DIALOG_CLOSE, bytes(reply), self._identity())
        self._dialogs.pop(dialog.identifier, None)

    def cancel_all(self) -> None:
        for dialog in tuple(self._dialogs.values()):
            try:
                self._close(dialog)
            except Exception as error:
                self._on_error(str(error))

    def handle(self, header: abi.MausPacketV1, reader: Reader) -> bool:
        if header.kind not in (
            abi.MAUS_COMMAND_DIALOG_CHANGE,
            abi.MAUS_COMMAND_DIALOG_RESULT,
        ):
            return False
        try:
            reply = reader.record(abi.MausDialogReplyV1)
            dialog = self._dialogs.get(reply.dialog_id)
            if dialog is None:
                return True
            if (
                header.document_token,
                header.view_revision,
                reply.context.edit_revision,
            ) != dialog.identity or dialog.identity != self._identity():
                self._close(dialog)
                return True
            fields = reader.array(reply.fields, abi.MausDialogFieldV1)
            values: Values = {}
            tokens = [
                f.value.data.u64
                for f in fields
                if f.value.kind
                in (abi.MAUS_VALUE_TEXT_TOKEN, abi.MAUS_VALUE_TEXT_LIST_TOKEN)
            ]
            try:
                for item in fields:
                    if not 1 <= item.field_id <= len(dialog.fields):
                        raise ValueError('Native dialog returned an unknown field')
                    spec = dialog.fields[item.field_id - 1]
                    if spec.key in values:
                        raise ValueError('Native dialog returned a duplicate field')
                    if item.value.kind in (
                        abi.MAUS_VALUE_TEXT_TOKEN,
                        abi.MAUS_VALUE_TEXT_LIST_TOKEN,
                    ):
                        kind, raw = self._bridge.read_blob(
                            item.value.data.u64,
                            owner=dialog.identifier,
                            revision=reply.input_revision,
                        )
                        expected = (
                            abi.MAUS_BLOB_UTF16
                            if item.value.kind == abi.MAUS_VALUE_TEXT_TOKEN
                            else abi.MAUS_BLOB_UTF16_LIST
                        )
                        if kind != expected:
                            raise ValueError('Native dialog blob type mismatch')
                        value = (
                            blob.decode_text(raw)
                            if kind == abi.MAUS_BLOB_UTF16
                            else blob.decode_list(raw)
                        )
                    else:
                        value = reader.value(item.value)
                    values[spec.key] = value
            finally:
                self._release(list(set(tokens)))
            if (
                reply.reserved
                or reply.context.flags
                or reply.input_revision < dialog.revision
            ):
                raise ValueError('Stale or invalid native dialog reply')
            changed = header.kind == abi.MAUS_COMMAND_DIALOG_CHANGE
            result = next(
                (key for key, value in _RESULTS.items() if value == reply.result), None
            )
            # WM_CLOSE is cancellation even when the form has no Cancel button.
            if result is None or (
                not changed and result != 'cancel' and result not in dialog.buttons
            ):
                raise ValueError('Native dialog returned an unavailable result')
            if result != 'cancel' and set(values) != set(dialog.values):
                raise ValueError('Native dialog reply omitted fields')
            if dialog.completed:
                # A successful continuation is final even if native close failed.
                # Later input or cancellation retries cleanup, never the workflow.
                self._close(dialog)
                return True
            if changed:
                if reply.input_revision <= dialog.revision:
                    raise ValueError('Dialog change did not advance input revision')
                dialog.revision, dialog.values = reply.input_revision, values
                self._preview(dialog)
                return True
            if result == 'cancel':
                self._close(dialog)
                if dialog.done:
                    dialog.done(result)
                elif dialog.cancel:
                    dialog.cancel()
                return True
            if reply.input_revision != dialog.revision or values != dialog.values:
                raise ValueError('Accept does not match the latest dialog preview')
            preview = self._validate(dialog, values)
            if result != 'discard' and (not dialog.valid or not preview.valid):
                self._preview(dialog, preview)
                return True
            try:
                accepted = (
                    dialog.done(result)
                    if dialog.done
                    else dialog.accept(_copy_values(values))
                )
                if accepted is False:
                    return True
                dialog.completed = True
            except Exception as error:
                self._on_error(str(error))
                self._preview(dialog, Preview(True, str(error)))
                return True
            self._close(dialog)
        except Exception as error:
            self._on_error(str(error))
        return True
