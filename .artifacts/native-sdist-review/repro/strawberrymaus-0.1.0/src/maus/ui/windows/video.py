"""Worker-owned native GDI+ reference frames for the existing MP4 service."""

from __future__ import annotations

import ctypes as c
from threading import Event as StopEvent
from threading import get_ident

from maus.application.video import RgbFrame, VideoExportError, VideoOptions, _check_stop
from maus.application.video_scene import VideoSceneBuilder
from maus.domain.session import MausDataMap
from maus.ui.windows import abi
from maus.ui.windows.packets import frame_scene


class NativeFrameRenderer:
    """A single native raster plus reusable caller-owned RGB copy buffer.

    An explicitly supplied library is for owned integration probes. Normal
    application construction uses the verified packaged-library loader.
    """

    def __init__(
        self,
        session: MausDataMap,
        options: VideoOptions,
        *,
        library: c.CDLL | None = None,
    ) -> None:
        options.__post_init__()
        if library is None:
            from maus.ui.windows.loader import load_native

            library = load_native()
        self._library = library
        self._owner = get_ident()
        self.options = options
        self._scenes = VideoSceneBuilder(session)
        self._handle = c.c_void_p()
        self._pixels = bytearray()
        signatures = {
            'maus_frame_create': [
                c.POINTER(abi.MausFrameOptionsV1),
                c.POINTER(c.c_void_p),
            ],
            'maus_frame_render': [c.c_void_p, c.c_void_p, c.c_uint32],
            'maus_frame_get_info': [c.c_void_p, c.POINTER(abi.MausFrameInfoV1)],
            'maus_frame_copy': [
                c.c_void_p,
                c.c_void_p,
                c.c_uint64,
                c.POINTER(c.c_uint64),
            ],
            'maus_frame_copy_error': [
                c.c_void_p,
                c.POINTER(c.c_uint16),
                c.c_uint32,
                c.POINTER(c.c_uint32),
            ],
            'maus_frame_destroy': [c.POINTER(c.c_void_p)],
        }
        for name, arguments in signatures.items():
            function = getattr(library, name)
            function.argtypes, function.restype = arguments, c.c_int32
        native_options = abi.MausFrameOptionsV1(
            c.sizeof(abi.MausFrameOptionsV1),
            abi.MAUS_ABI_V1,
            options.width,
            options.height,
            abi.MAUS_RGB8,
            0,
            options.width * options.height * 4,
        )
        self._check(
            library.maus_frame_create(c.byref(native_options), c.byref(self._handle))
        )
        if not self._handle.value:
            raise VideoExportError('Native renderer returned an empty handle')

    @property
    def closed(self) -> bool:
        return self._handle.value is None

    def _check(self, result: int) -> None:
        if result == abi.MAUS_OK:
            return
        count = c.c_uint32()
        self._library.maus_frame_copy_error(self._handle, None, 0, c.byref(count))
        if count.value > abi.MAUS_MAX_PACKET_BYTES // 2:
            raise VideoExportError(
                f'Native renderer failed ({result}); invalid error length'
            )
        message = ''
        if count.value:
            buffer = (c.c_uint16 * count.value)()
            copied = self._library.maus_frame_copy_error(
                self._handle, buffer, len(buffer), c.byref(count)
            )
            if copied == abi.MAUS_OK:
                message = bytes(buffer).decode('utf-16-le', errors='surrogatepass')
        raise VideoExportError(message or f'Native renderer failed ({result})')

    def _require_owner(self) -> None:
        if get_ident() != self._owner:
            raise VideoExportError('Native frame renderer belongs to its export worker')

    def render(self, timestamp_ms: int, *, stop: StopEvent) -> RgbFrame:
        self._require_owner()
        if self.closed:
            raise VideoExportError('Native frame renderer is closed')
        _check_stop(stop)
        scene = frame_scene(self._scenes.advance(timestamp_ms, stop=stop))
        self._check(self._library.maus_frame_render(self._handle, scene, len(scene)))
        _check_stop(stop)
        info = abi.MausFrameInfoV1(c.sizeof(abi.MausFrameInfoV1), abi.MAUS_ABI_V1)
        self._check(self._library.maus_frame_get_info(self._handle, c.byref(info)))
        if (
            info.struct_bytes != c.sizeof(info)
            or info.abi_version != abi.MAUS_ABI_V1
            or info.pixel_format != abi.MAUS_RGB8
            or (info.width, info.height) != (self.options.width, self.options.height)
            or info.timestamp_ms != timestamp_ms
            or info.stride_bytes < info.width * 3
            or info.required_bytes != info.stride_bytes * info.height
            or info.required_bytes > info.width * info.height * 4
            or info.owned_raster_bytes > info.width * info.height * 4
        ):
            raise VideoExportError('Native renderer returned an invalid frame layout')
        if len(self._pixels) != info.required_bytes:
            self._pixels = bytearray(info.required_bytes)
        buffer = (c.c_ubyte * len(self._pixels)).from_buffer(self._pixels)
        written = c.c_uint64()
        self._check(
            self._library.maus_frame_copy(
                self._handle, buffer, len(buffer), c.byref(written)
            )
        )
        if written.value != info.required_bytes:
            raise VideoExportError('Native renderer did not copy a complete frame')
        return RgbFrame(info.width, info.height, info.stride_bytes, self._pixels)

    def close(self) -> None:
        self._require_owner()
        if not self.closed:
            self._check(self._library.maus_frame_destroy(c.byref(self._handle)))
            if not self.closed:
                raise VideoExportError('Native renderer did not release its handle')
        self._pixels = bytearray()
