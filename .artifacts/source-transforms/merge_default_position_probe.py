"""Probe merge default after ordinary duration-expanding edit, seek and undo."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'tests'))

from PySide6.QtCore import QCoreApplication
from test_merge_proposal_review import respond
from test_native_dialogs import Bridge

from maus.application.controller import DesktopController
from maus.application.storage import save_session
from maus.domain.session import Action, Event, Grid
from maus.ui.windows import blob
from maus.ui.windows.presenter import NativePresenter


def main():
    application = QCoreApplication.instance() or QCoreApplication([])
    assert application
    with TemporaryDirectory() as directory:
        folder = Path(directory)
        controller = DesktopController(None, (), folder / 'recovery')
        controller.edit(
            controller.editor.insert,
            Event('a', 100, Grid(0.5, 0.5), Action('move', 'left', ())),
        )
        incoming = folder / 'incoming.maus'
        save_session(incoming, controller.editor.session)
        bridge = Bridge()
        presenter = NativePresenter(
            controller, bridge_factory=lambda *args: bridge, quit_on_close=False
        )
        try:
            controller.edit(controller.editor.update, 'a', time=1000)
            controller.seek(1000)
            controller.edit(controller.editor.undo)
            controller.select(())
            position = {
                'duration_after_undo': controller.editor.session.header.duration,
                'controller_position': controller.position,
                'displayed_position': presenter.position,
            }
            presenter.workflows.merge()
            picker = next(iter(presenter.dialogs._dialogs))
            respond(presenter.dialogs, picker, [str(incoming)], revision=1, changed=True)
            respond(presenter.dialogs, picker, [str(incoming)], revision=1)
            form = next(iter(presenter.dialogs._dialogs.values()))
            print(json.dumps({
                'scope': 'Real controller/presenter/dialog service; inert bridge; '
                'temporary local file; no desktop or native input',
                **position,
                'initial_values': form.values,
                'initial_valid': form.valid,
                'form_explanation': blob.decode_text(bridge.transfers[-1]),
            }, indent=2))
        finally:
            presenter.close_resources()


if __name__ == '__main__':
    main()
