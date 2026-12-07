"""Same-directory text publication with explicit stream and pathname ownership."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TextIO, cast


def publish_text(
    path: Path, write: Callable[[TextIO], object], *, overwrite: bool = True
) -> str | None:
    """Write, flush, close, then publish; failures preserve the existing target.

    The writer can stream large documents. A no-overwrite publication uses a
    hard link and returns a warning only if its redundant temporary link cannot
    be removed after publication. Errors before publication raise, preserving
    the original error when stream close or temporary-file removal also fail.
    fsync covers the written file; directory power-loss durability depends on
    the host filesystem.
    """
    target = Path(path)
    staged: Path | None = None
    try:
        stream = tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            newline='\n',
            dir=target.parent,
            prefix=f'.{target.name}.',
            suffix='.tmp',
            delete=False,
        )
        try:
            staged = Path(stream.name)
            write(cast(TextIO, stream))
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException as error:
            try:
                stream.close()
            except BaseException as cleanup:
                error.add_note(f'Temporary file close also failed: {cleanup}')
            raise
        else:
            stream.close()
        if overwrite:
            os.replace(staged, target)
            staged = None
        else:
            os.link(staged, target)
    except BaseException as error:
        if staged is not None:
            try:
                staged.unlink(missing_ok=True)
            except OSError as cleanup:
                error.add_note(
                    f'Temporary file cleanup also failed: {staged}: {cleanup}'
                )
        raise
    if staged is not None:
        try:
            staged.unlink(missing_ok=True)
        except OSError as cleanup:
            return f'File saved. Could not remove temporary file {staged}: {cleanup}'
    return None
