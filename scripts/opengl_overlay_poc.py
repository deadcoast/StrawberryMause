"""Opt-in Windows overlay comparison; no production renderer or input injection.

Run each renderer in a fresh process. Pixel observations are restricted to a
small process-owned underlay. Memory includes the actual process working set;
GPU driver allocations are not subtracted. Framebuffer reads are four bytes,
never full-screen CPU images. Coordinate and capture data are not involved.

Qt references: https://doc.qt.io/qt-6/qopenglwindow.html
https://doc.qt.io/qt-6/qwindow.html
https://doc.qt.io/qt-6/qsurfaceformat.html
"""

from __future__ import annotations

import argparse
import ctypes as c
import hashlib
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def check(renderer: str, output: Path) -> dict[str, Any]:
    if sys.platform != 'win32':
        raise RuntimeError('This standalone POC requires native Windows')
    from PySide6 import __version__
    from PySide6.QtCore import QRect, QRectF, Qt
    from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen
    from PySide6.QtWidgets import QApplication, QWidget

    from maus.platforms.windows import POINT, RECT, WindowsBackend

    if __package__:
        from .benchmark_capture import memory
    else:
        from benchmark_capture import memory

    root = Path(__file__).resolve().parents[1]
    paths = [Path(__file__).resolve(), root / 'pyproject.toml', root / 'uv.lock']

    def hashes() -> dict[str, str]:
        return {
            str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in paths
        }

    source_before = hashes()
    WindowsBackend().displays()  # Establish physical DPI awareness before Qt windows.
    baseline = memory()
    app = QApplication([])
    if app.platformName() != 'windows':
        raise RuntimeError('Set QT_QPA_PLATFORM=windows')
    screen = app.primaryScreen()
    if screen is None:
        raise RuntimeError('No primary screen')
    area = screen.geometry()
    flags = (
        Qt.WindowType.Tool
        | Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.WindowStaysOnTopHint
        | Qt.WindowType.WindowTransparentForInput
        | Qt.WindowType.WindowDoesNotAcceptFocus
    )
    samples = {'blank': (33, 33), 'half_alpha': (100, 100), 'opaque': (240, 100)}
    errors: list[str] = []
    paints = 0
    read_requested = False
    gl_details: dict[str, Any] = {}
    framebuffer: dict[str, list[int]] = {}

    class Underlay(QWidget):
        def paintEvent(self, event: QPaintEvent) -> None:
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor(32, 64, 96))
            painter.end()

    underlay = Underlay(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
    underlay.setWindowTitle('StrawberryMaus owned GPU reference canvas')
    underlay.setGeometry(area.x() + 120, area.y() + 120, 360, 200)
    overlay: Any = None

    def draw(painter: QPainter) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(150, 160, 170, 32), 1))
        for x in range(0, area.width(), 100):
            painter.drawLine(x, 0, x, area.height())
        for y in range(0, area.height(), 100):
            painter.drawLine(0, y, area.width(), y)
        # Samples lie away from grid lines; these patches test compositor alpha.
        painter.fillRect(QRect(200, 200, 40, 40), QColor(240, 40, 60, 128))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(40, 220, 80))
        painter.drawEllipse(QRectF(346, 206, 28, 28))

    try:
        underlay.show()
        underlay.raise_()
        app.processEvents()
        before_overlay = memory()
        if renderer == 'opengl':
            from PySide6.QtGui import QSurfaceFormat
            from PySide6.QtOpenGL import QOpenGLWindow

            class GLOverlay(QOpenGLWindow):
                def __init__(self) -> None:
                    super().__init__(QOpenGLWindow.UpdateBehavior.NoPartialUpdate)
                    self.setFlags(flags)
                    format_ = QSurfaceFormat()
                    format_.setAlphaBufferSize(8)
                    format_.setDepthBufferSize(0)
                    format_.setStencilBufferSize(8)  # QPainter path clipping.
                    format_.setSamples(0)
                    self.setFormat(format_)

                def initializeGL(self) -> None:
                    context = self.context()
                    assert context is not None
                    functions = context.functions()
                    gl_details.update(
                        vendor=functions.glGetString(0x1F00),
                        renderer=functions.glGetString(0x1F01),
                        version=functions.glGetString(0x1F02),
                        alpha_bits=context.format().alphaBufferSize(),
                        framebuffer=self.defaultFramebufferObject(),
                        context_valid=context.isValid(),
                    )

                def paintGL(self) -> None:
                    nonlocal paints
                    try:
                        context = self.context()
                        assert context is not None
                        functions = context.functions()
                        functions.glClearColor(0, 0, 0, 0)
                        functions.glClear(0x4000 | 0x0400)
                        painter = QPainter(self)
                        draw(painter)
                        painter.end()
                        ratio = self.devicePixelRatio()
                        for name, (x, y) in samples.items() if read_requested else ():
                            pixel = (c.c_ubyte * 4)()
                            # PySide's generated glReadPixels binding rejects the
                            # 64-bit buffer address. Resolve Qt's actual context
                            # function; do not assume a particular GL driver DLL.
                            address = context.getProcAddress(b'glReadPixels')
                            if not address:
                                raise RuntimeError('No context glReadPixels function')
                            read_pixel = c.WINFUNCTYPE(
                                None,
                                c.c_int,
                                c.c_int,
                                c.c_int,
                                c.c_int,
                                c.c_uint,
                                c.c_uint,
                                c.c_void_p,
                            )(int(address))
                            read_pixel(
                                round((120 + x) * ratio),
                                round((self.height() - 120 - y) * ratio) - 1,
                                1,
                                1,
                                0x1908,
                                0x1401,
                                c.addressof(pixel),
                            )
                            framebuffer[name] = list(pixel)
                        paints += 1
                    except Exception as error:
                        errors.append(str(error))

            overlay = GLOverlay()
        else:

            class RasterOverlay(QWidget):
                def __init__(self) -> None:
                    super().__init__(None, flags)
                    self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
                    self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

                def paintEvent(self, event: QPaintEvent) -> None:
                    nonlocal paints
                    painter = QPainter(self)
                    draw(painter)
                    painter.end()
                    paints += 1

            overlay = RasterOverlay()
        after_renderer_import = memory()
        overlay.setGeometry(area)
        overlay.show()
        overlay.raise_()
        started = time.perf_counter()
        while paints < 30 and time.perf_counter() - started < 5 and not errors:
            overlay.update()
            app.processEvents()
            time.sleep(0.01)
        after_paint = memory()
        if errors or paints < 1:
            raise RuntimeError('Overlay did not paint: ' + '; '.join(errors))
        if renderer == 'opengl':
            read_requested = True
            deadline = time.monotonic() + 2
            while not framebuffer and time.monotonic() < deadline and not errors:
                overlay.update()
                app.processEvents()
                time.sleep(0.01)
        after_readback = memory()

        user = c.WinDLL('user32', use_last_error=True)
        gdi = c.WinDLL('gdi32', use_last_error=True)
        dwm = c.WinDLL('dwmapi', use_last_error=True)
        for name, args, result in (
            ('WindowFromPoint', [POINT], c.c_void_p),
            ('GetAncestor', [c.c_void_p, c.c_uint], c.c_void_p),
            ('GetWindowThreadProcessId', [c.c_void_p, c.POINTER(c.c_ulong)], c.c_ulong),
            ('GetWindowRect', [c.c_void_p, c.POINTER(RECT)], c.c_int),
            ('GetDC', [c.c_void_p], c.c_void_p),
            ('ReleaseDC', [c.c_void_p, c.c_void_p], c.c_int),
        ):
            function = getattr(user, name)
            function.argtypes, function.restype = args, result
        gdi.GetPixel.argtypes = [c.c_void_p, c.c_int, c.c_int]
        gdi.GetPixel.restype = c.c_ulong
        dwm.DwmFlush.argtypes, dwm.DwmFlush.restype = [], c.c_long
        dwm.DwmFlush()
        bounds = RECT()
        if not user.GetWindowRect(int(underlay.winId()), c.byref(bounds)):
            raise RuntimeError('Cannot locate owned reference canvas')
        actual_overlay = RECT()
        user.GetWindowRect(int(overlay.winId()), c.byref(actual_overlay))
        dc = user.GetDC(None)
        if not dc:
            raise RuntimeError('Cannot acquire read-only screen DC')
        observed: dict[str, Any] = {}
        try:
            for name, (x, y) in samples.items():
                px = bounds.left + round(x * (bounds.right - bounds.left) / 360)
                py = bounds.top + round(y * (bounds.bottom - bounds.top) / 200)
                hit = user.GetAncestor(user.WindowFromPoint(POINT(px, py)), 2)
                owner = c.c_ulong()
                user.GetWindowThreadProcessId(hit, c.byref(owner))
                if owner.value != os.getpid() or hit not in (
                    int(underlay.winId()),
                    int(overlay.winId()),
                ):
                    raise RuntimeError('Sample is not inside this POC owned windows')
                pixel = gdi.GetPixel(dc, px, py)
                observed[name] = {
                    'physical_point': [px, py],
                    'get_pixel_valid': pixel != 0xFFFFFFFF,
                    'rgb': [pixel & 255, pixel >> 8 & 255, pixel >> 16 & 255],
                    'hit_underlay': hit == int(underlay.winId()),
                }
        finally:
            user.ReleaseDC(None, dc)
        expected = {
            'blank': [32, 64, 96],
            'half_alpha': [136, 52, 78],
            'opaque': [40, 220, 80],
        }
        gates = {
            'all_samples_pass_input': all(
                item['hit_underlay'] for item in observed.values()
            ),
            'transparent_background': observed['blank']['rgb'] == expected['blank'],
            'half_alpha_composited': all(
                abs(a - b) <= 3
                for a, b in zip(
                    observed['half_alpha']['rgb'], expected['half_alpha'], strict=True
                )
            ),
            'opaque_node_visible': observed['opaque']['rgb'] == expected['opaque'],
        }
        gates['screen_pixel_reads_valid'] = all(
            item['get_pixel_valid'] for item in observed.values()
        )
        # This cropped artifact is separate from steady-state memory observations.
        preview = output.with_suffix('.png')
        # All four corners must remain covered by this process before reading
        # the composited screen rectangle; no unrelated desktop pixels saved.
        for x, y in (
            (bounds.left + 1, bounds.top + 1),
            (bounds.right - 2, bounds.top + 1),
            (bounds.left + 1, bounds.bottom - 2),
            (bounds.right - 2, bounds.bottom - 2),
        ):
            hit = user.GetAncestor(user.WindowFromPoint(POINT(x, y)), 2)
            if hit != int(underlay.winId()):
                raise RuntimeError('Reference crop is no longer owned and unobscured')
        crop = screen.grabWindow(
            0, underlay.x(), underlay.y(), underlay.width(), underlay.height()
        )
        crop.save(str(preview))
        return {
            'renderer': renderer,
            'qt_version': __version__,
            'verified_at': datetime.now(UTC).isoformat(),
            'memory': {
                'before_app': baseline,
                'before_overlay': before_overlay,
                'after_renderer_import_and_creation': after_renderer_import,
                'after_30_paints': after_paint,
                'after_four_byte_pixel_diagnostics': after_readback,
                'after_preview': memory(),
            },
            'paint_count': paints,
            'elapsed_seconds': time.perf_counter() - started,
            'geometry': [
                actual_overlay.left,
                actual_overlay.top,
                actual_overlay.right - actual_overlay.left,
                actual_overlay.bottom - actual_overlay.top,
            ],
            'logical_screen': [area.x(), area.y(), area.width(), area.height()],
            'device_pixel_ratio': screen.devicePixelRatio(),
            'gl': gl_details,
            'framebuffer_rgba': framebuffer,
            'compositor_samples': observed,
            'gates': gates,
            'source_sha256': source_before,
            'source_stable': source_before == hashes(),
            'preview': str(preview),
            'limitations': [
                'Standalone renderer POC, not full application acceptance',
                'No mouse, key, focus or capture input is injected',
                'GPU memory is not measured; process working set is not adjusted',
                'Frame count is not a latency or sustained-rate benchmark',
            ],
        }
    finally:
        if overlay is not None:
            overlay.close()
        underlay.close()
        app.processEvents()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--renderer', choices=('raster', 'opengl'), required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = check(args.renderer, args.output)
    except Exception as error:
        result = {'renderer': args.renderer, 'error': str(error)}
    args.output.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, indent=2))
    return 1 if 'error' in result else 0


if __name__ == '__main__':
    raise SystemExit(main())
