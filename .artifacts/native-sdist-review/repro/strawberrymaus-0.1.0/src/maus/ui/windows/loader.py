"""Load only the packaged x64 DLL whose bytes and frozen ABI match its manifest.

The build manifest establishes integrity and provenance, not publisher trust.
No search through PATH/CWD, compilation, installation or frontend fallback occurs
at runtime. Native exports use cdecl. The bridge binds operation signatures;
this module binds only the ABI query required before returning the library.
"""

from __future__ import annotations

import ctypes as c
import hashlib
import json
import re
import struct
import sys
from pathlib import Path
from typing import Any

from maus.ui.windows import abi

_EXPORTS = (
    'maus_ui_get_abi',
    'maus_ui_create',
    'maus_ui_apply',
    'maus_ui_next_command',
    'maus_ui_copy_error',
    'maus_ui_get_diagnostics',
    'maus_ui_destroy',
    'maus_ui_blob_begin',
    'maus_ui_blob_append',
    'maus_ui_blob_seal',
    'maus_ui_blob_info',
    'maus_ui_blob_read',
    'maus_ui_blob_release',
    'maus_frame_create',
    'maus_frame_render',
    'maus_frame_get_info',
    'maus_frame_copy',
    'maus_frame_copy_error',
    'maus_frame_destroy',
)


class NativeLoadError(RuntimeError):
    """Native package is missing, stale or incompatible; no frontend was started."""


def _hash(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify_artifact(directory: Path) -> dict[str, Any]:
    """Verify immutable package inputs and, in a checkout, current native sources."""
    directory = directory.resolve()
    dll, manifest = directory / 'maus_host.dll', directory / 'build.json'
    if dll.is_symlink() or manifest.is_symlink():
        raise NativeLoadError('Native artifact must be a package file, not a symlink')
    if not dll.is_file() or not manifest.is_file():
        raise NativeLoadError(
            'Missing native build: run python scripts/build_native.py in a checkout '
            'or reinstall the complete Windows package'
        )
    try:
        data = json.loads(manifest.read_text(encoding='utf-8'))
        if (
            data['schema'] != 1
            or data['architecture'] != 'win_amd64'
            or data['abi_version'] != abi.MAUS_ABI_V1
            or data['abi_header_sha256'] != abi.ABI_HEADER_SHA256
            or tuple(data['required_exports']) != _EXPORTS
        ):
            raise NativeLoadError('Native manifest ABI or architecture mismatch')
        sources = data['sources']
        if (
            not isinstance(sources, dict)
            or not sources
            or any(
                not isinstance(key, str)
                or not isinstance(value, str)
                or not re.fullmatch('[0-9a-f]{64}', value)
                or Path(key).drive
                or Path(key).is_absolute()
                or '..' in Path(key).parts
                for key, value in sources.items()
            )
        ):
            raise NativeLoadError('Native manifest contains invalid source identities')
        digest = hashlib.sha256(
            json.dumps(
                sources,
                sort_keys=True,
                separators=(',', ':'),
            ).encode('utf-8')
        ).hexdigest()
        if digest != data['source_fingerprint']:
            raise NativeLoadError('Native manifest source fingerprint mismatch')
        if sources['src/maus/native/windows/abi.h'] != abi.ABI_HEADER_SHA256:
            raise NativeLoadError('Native manifest ABI source mismatch')
        for filename in ('abi.py', 'loader.py'):
            if sources[f'src/maus/ui/windows/{filename}'] != _hash(
                Path(__file__).with_name(filename)
            ):
                raise NativeLoadError(f'Native build is stale for {filename}')
        if _hash(dll) != data['dll_sha256']:
            raise NativeLoadError('Native DLL hash mismatch; rebuild or reinstall')
        with dll.open('rb') as stream:
            header = stream.read(64)
            if len(header) != 64 or header[:2] != b'MZ':
                raise NativeLoadError('Native DLL is not a Windows PE image')
            offset = struct.unpack_from('<I', header, 60)[0]
            if offset > dll.stat().st_size - 6:
                raise NativeLoadError('Native DLL PE header is truncated')
            stream.seek(offset)
            if stream.read(6) != b'PE\0\0\x64\x86':
                raise NativeLoadError('Native DLL is not Windows x64')
        # Explicit source-layout detection; never infer a checkout from cwd.
        root = Path(__file__).resolve().parents[4]
        source_loader = (root / 'src/maus/ui/windows/loader.py').resolve()
        if source_loader == Path(__file__).resolve():
            for relative, expected in sources.items():
                path = root / relative
                if not path.is_file() or _hash(path) != expected:
                    raise NativeLoadError(f'Native build is stale for {relative}')
        return data
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise NativeLoadError(f'Invalid native build manifest: {error}') from error


def load_native() -> c.CDLL:
    """Load the verified package library; never create windows or native workers."""
    if sys.platform != 'win32' or c.sizeof(c.c_void_p) != 8:
        raise NativeLoadError('Native frontend requires Windows x64 Python')
    package = Path(__file__).resolve().parent
    directory = (package / 'bin/win_amd64').resolve()
    if not directory.is_relative_to(package):
        raise NativeLoadError('Native artifact directory escapes the package')
    verify_artifact(directory)
    path = (directory / 'maus_host.dll').resolve()
    try:
        # LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32.
        library = c.CDLL(str(path), use_last_error=True, winmode=0x00000100 | 0x800)
        for name in _EXPORTS:
            getattr(library, name)
        query = library.maus_ui_get_abi
        query.argtypes = [c.POINTER(abi.MausAbiInfoV1)]
        query.restype = c.c_int32
        info = abi.MausAbiInfoV1()
        info.struct_bytes = c.sizeof(info)
        info.abi_version = abi.MAUS_ABI_V1
        if query(c.byref(info)) != 0 or (
            info.struct_bytes != c.sizeof(info)
            or info.abi_version != abi.MAUS_ABI_V1
            or info.pointer_bits != 64
            or info.little_endian != 1
            or info.max_packet_bytes != abi.MAUS_MAX_PACKET_BYTES
            or info.max_command_bytes != abi.MAUS_MAX_COMMAND_BYTES
            or info.max_event_batch != abi.MAUS_MAX_EVENT_BATCH
            or info.max_queue_bytes != abi.MAUS_MAX_QUEUE_BYTES
        ):
            raise NativeLoadError('Native DLL ABI query rejected the frozen contract')
        return library
    except (OSError, AttributeError) as error:
        raise NativeLoadError(
            f'Cannot load verified native DLL {path}: {error}'
        ) from error
