"""Real merge dialog continuations with inert native packets and file storage."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest
from PySide6.QtCore import QCoreApplication
from test_native_dialogs import Bridge

from maus.application.controller import DesktopController
from maus.application.storage import save_session
from maus.domain.conflicts import ConflictProposal
from maus.domain.session import Action, Event, Grid, Header, MausDataMap, Metadata
from maus.ui.windows import abi, blob, workflows
from maus.ui.windows.bridge import NativeBridge
from maus.ui.windows.dialogs import DialogService, Identity, Values
from maus.ui.windows.packets import Payload, Reader, Value
from maus.ui.windows.presenter import NativePresenter


def respond(
    service: DialogService,
    identifier: int,
    values: list[Value],
    *,
    revision: int = 0,
    changed: bool = False,
    result: int = abi.MAUS_DIALOG_ACCEPT,
    identity: Identity | None = None,
) -> None:
    document, view, edit = identity or service._dialogs[identifier].identity
    fixed = abi.MausDialogReplyV1()
    fixed.context.edit_revision = edit
    fixed.dialog_id, fixed.input_revision, fixed.result = identifier, revision, result
    payload = Payload(fixed)
    fields = []
    for index, value in enumerate(values, 1):
        item = abi.MausDialogFieldV1(index, 0)
        item.value = payload.value(value)
        fields.append(item)
    fixed.fields = payload.array(fields, abi.MausDialogFieldV1)
    header = abi.MausPacketV1()
    header.document_token, header.view_revision = document, view
    header.kind = (
        abi.MAUS_COMMAND_DIALOG_CHANGE if changed else abi.MAUS_COMMAND_DIALOG_RESULT
    )
    assert service.handle(header, Reader(payload.finish()))


@dataclass
class Review:
    controller: DesktopController
    presenter: NativePresenter
    bridge: Bridge
    source: Path
    incoming: Path
    before: MausDataMap
    proposals: list[ConflictProposal]

    @property
    def dialogs(self) -> DialogService:
        return self.presenter.dialogs

    def open(self) -> int:
        self.presenter.workflows.merge()
        picker = next(iter(self.dialogs._dialogs))
        respond(self.dialogs, picker, [str(self.incoming)], revision=1, changed=True)
        respond(self.dialogs, picker, [str(self.incoming)], revision=1)
        return next(iter(self.dialogs._dialogs))


@pytest.fixture
def review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Review]:
    application = QCoreApplication.instance() or QCoreApplication([])
    assert application
    before = MausDataMap(
        Header('1.0', 'review', 100, (100, 100)),
        (Event('shared', 0, Grid(0.5, 0.5), Action('move', 'left', ())),),
        Metadata(('source',), 'original description', 'author'),
    )
    source, incoming = tmp_path / 'base.maus', tmp_path / 'incoming.maus'
    save_session(source, before)
    save_session(incoming, before)
    controller = DesktopController(None, (), tmp_path / 'recovery')
    controller.open(source)
    bridge = Bridge()
    presenter = NativePresenter(
        controller,
        bridge_factory=lambda *args: cast(NativeBridge, bridge),
        quit_on_close=False,
    )
    proposals: list[ConflictProposal] = []
    original = workflows.merge_proposal

    def observe(
        base: MausDataMap,
        incoming: MausDataMap,
        offset_ms: int | None = None,
        policy: str | None = None,
    ) -> ConflictProposal:
        result = original(base, incoming, offset_ms=offset_ms, policy=policy)
        proposals.append(result)
        return result

    identifiers = (UUID(int=index) for index in range(1, 100))
    monkeypatch.setattr('maus.domain.timeline.uuid.uuid4', lambda: next(identifiers))
    monkeypatch.setattr(workflows, 'merge_proposal', observe)
    try:
        yield Review(
            controller,
            presenter,
            bridge,
            source,
            incoming,
            controller.editor.session,
            proposals,
        )
    finally:
        controller._state('idle', 'Inert review completed')
        presenter.close_resources()


def test_accept_applies_exact_displayed_ids_and_diagnostics_once(
    review: Review,
) -> None:
    source_bytes, incoming_bytes = (
        review.source.read_bytes(),
        review.incoming.read_bytes(),
    )
    identifier = review.open()
    respond(review.dialogs, identifier, [1, 0, 0, 0], revision=1, changed=True)
    proposal = review.proposals[-1]
    displayed = blob.decode_text(review.bridge.transfers[-1])
    assert proposal.diagnostics == (
        f'Event {UUID(int=2)} moved from 0 to 1 ms to avoid a collision.',
    )
    assert proposal.diagnostics[0] in displayed
    count = len(review.proposals)
    assert review.controller.editor.session is review.before
    respond(review.dialogs, identifier, [1, 0, 0, 0], revision=1)
    assert len(review.proposals) == count
    assert review.controller.editor.session is proposal.preview
    assert review.controller.editor.session.events[-1].id == str(UUID(int=2))
    assert len(review.controller.editor._undo) == 1
    assert review.source.read_bytes() == source_bytes
    assert review.incoming.read_bytes() == incoming_bytes
    review.controller.edit(review.controller.editor.undo)
    assert review.controller.editor.session is review.before
    assert not review.controller.editor.dirty


def test_changed_values_replace_cache_and_invalid_values_allow_same_candidate_retry(
    review: Review,
) -> None:
    identifier = review.open()
    respond(review.dialogs, identifier, [1, 0, 0, 0], revision=1, changed=True)
    successful = review.proposals[-1]
    count = len(review.proposals)
    # Both anchors are in bounds, but this placement creates a negative event.
    respond(review.dialogs, identifier, [2, 50, 0, 0], revision=2, changed=True)
    assert not review.dialogs._dialogs[identifier].valid
    respond(review.dialogs, identifier, [2, 50, 0, 0], revision=2)
    assert review.controller.editor.session is review.before
    assert len(review.proposals) == count
    respond(review.dialogs, identifier, [1, 0, 0, 0], revision=3, changed=True)
    assert review.dialogs._dialogs[identifier].valid
    assert review.proposals[-1] is successful and len(review.proposals) == count
    respond(review.dialogs, identifier, [2, 0, 50, 0], revision=4, changed=True)
    replacement = review.proposals[-1]
    assert replacement is not successful and len(review.proposals) == count + 1
    respond(review.dialogs, identifier, [2, 0, 50, 0], revision=4)
    assert review.controller.editor.session is replacement.preview
    assert review.controller.editor.session.events[-1].time == 50


def test_caller_value_mutation_cannot_change_the_cache_key(review: Review) -> None:
    identifier = review.open()
    validate = review.dialogs._dialogs[identifier].validate
    assert validate is not None
    values: Values = {'alignment': 1, 'source_ms': 0, 'target_ms': 0, 'policy': 0}
    assert validate(values).valid
    first = review.proposals[-1]
    count = len(review.proposals)
    values['alignment'] = 0
    assert validate(values).valid
    assert len(review.proposals) == count + 1 and review.proposals[-1] is not first
    assert review.proposals[-1].preview.events[-1].time == 100
    assert validate(values).valid
    assert len(review.proposals) == count + 1


@pytest.mark.parametrize('stage', ['picker', 'proposal'])
def test_cancel_does_not_change_document_history_or_source(
    review: Review, stage: str
) -> None:
    source_bytes, incoming_bytes = (
        review.source.read_bytes(),
        review.incoming.read_bytes(),
    )
    if stage == 'proposal':
        identifier = review.open()
    else:
        review.presenter.workflows.merge()
        identifier = next(iter(review.dialogs._dialogs))
    respond(review.dialogs, identifier, [], result=abi.MAUS_DIALOG_CANCEL)
    assert not review.dialogs._dialogs
    assert review.controller.editor.session is review.before
    assert not review.controller.editor.can_undo
    assert review.source.read_bytes() == source_bytes
    assert review.incoming.read_bytes() == incoming_bytes


@pytest.mark.parametrize('replacement', [False, True])
def test_stale_document_reply_cannot_apply_reviewed_proposal(
    review: Review, replacement: bool
) -> None:
    identifier = review.open()
    identity = review.dialogs._dialogs[identifier].identity
    if replacement:
        review.controller.open(review.source)
    else:
        review.controller.edit(
            review.controller.editor.set_metadata, Metadata(('later',), '', '')
        )
    current = review.controller.editor.session
    history = len(review.controller.editor._undo)
    assert identifier not in review.dialogs._dialogs
    respond(review.dialogs, identifier, [0, 0, 0, 0], identity=identity)
    assert review.controller.editor.session is current
    assert len(review.controller.editor._undo) == history


def test_busy_acceptance_keeps_candidate_without_edit_and_reuses_it_when_idle(
    review: Review,
) -> None:
    identifier = review.open()
    proposal = review.proposals[-1]
    count = len(review.proposals)
    # A held playback startup has changed state but has not published a preview.
    review.controller._state('playing', 'Held playback startup')
    respond(review.dialogs, identifier, [0, 0, 0, 0])
    assert review.controller.editor.session is review.before
    assert not review.controller.editor.can_undo
    assert 'Stop the current operation' in review.presenter.status
    assert identifier in review.dialogs._dialogs
    review.controller._state('idle', 'Held startup discarded')
    respond(review.dialogs, identifier, [0, 0, 0, 0])
    assert review.controller.editor.session is proposal.preview
    assert len(review.proposals) == count
