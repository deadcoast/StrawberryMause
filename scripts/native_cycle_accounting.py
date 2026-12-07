"""Opt-in diagnostic CPU cycles, with independent nesting for each calling thread.

Cycles are never converted to seconds or used to replace acceptance CPU readings.
QueryThreadCycleTime includes user/kernel work; CPU frequency semantics vary.
https://learn.microsoft.com/windows/win32/api/realtimeapiset/
nf-realtimeapiset-querythreadcycletime
"""

from __future__ import annotations

import ctypes
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache, wraps
from typing import TYPE_CHECKING, ParamSpec, TypeVar

if TYPE_CHECKING:
    from PySide6.QtWidgets import QApplication

P = ParamSpec('P')
R = TypeVar('R')


@dataclass
class _Frame:
    started: int
    children: int = 0


class CycleAccounting:
    def __init__(
        self,
        clock: Callable[[], int],
        thread_id: Callable[[], int] = threading.get_ident,
    ) -> None:
        self.clock = clock
        self.thread_id = thread_id
        self._stacks: dict[int, list[_Frame]] = {}
        self._totals: dict[int, dict[str, dict[str, int]]] = {}
        self.active = True

    @contextmanager
    def measure(self, label: str) -> Iterator[None]:
        if not self.active:
            yield
            return
        identifier = self.thread_id()
        stack = self._stacks.setdefault(identifier, [])
        frame = _Frame(self.clock())
        stack.append(frame)
        try:
            yield
        finally:
            elapsed = self.clock() - frame.started
            assert stack.pop() is frame
            exclusive = elapsed - frame.children
            if elapsed < 0 or exclusive < 0:
                raise ValueError('Thread cycle counter order is invalid')
            if stack:
                stack[-1].children += elapsed
            row = self._totals.setdefault(identifier, {}).setdefault(
                label,
                {
                    'count': 0,
                    'inclusive_cycles': 0,
                    'exclusive_cycles': 0,
                    'maximum_inclusive_cycles': 0,
                },
            )
            row['count'] += 1
            row['inclusive_cycles'] += elapsed
            row['exclusive_cycles'] += exclusive
            row['maximum_inclusive_cycles'] = max(
                row['maximum_inclusive_cycles'], elapsed
            )

    def snapshot(self) -> dict[str, dict[str, dict[str, int]]]:
        return {
            str(identifier): {label: dict(row) for label, row in labels.items()}
            for identifier, labels in self._totals.items()
        }


def windows_thread_clock() -> Callable[[], int]:
    """Query only the calling thread; no other process/thread enumeration."""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentThread.argtypes = []
    kernel.GetCurrentThread.restype = ctypes.c_void_p
    kernel.QueryThreadCycleTime.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint64),
    ]
    kernel.QueryThreadCycleTime.restype = ctypes.c_int

    def read() -> int:
        value = ctypes.c_uint64()
        if not kernel.QueryThreadCycleTime(
            kernel.GetCurrentThread(), ctypes.byref(value)
        ):
            raise OSError(ctypes.get_last_error(), 'QueryThreadCycleTime failed')
        return value.value

    return read


def trace(
    accounting: CycleAccounting | None,
    label: str,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """The default path returns the original callable, adding no per-call wrapper."""

    def decorate(function: Callable[P, R]) -> Callable[P, R]:
        if accounting is None:
            return function
        owner = accounting

        @wraps(function)
        def measured(*args: P.args, **kwargs: P.kwargs) -> R:
            with owner.measure(label):
                return function(*args, **kwargs)

        return measured

    return decorate


@lru_cache(maxsize=1)
def _event_buckets() -> dict[int, str]:
    from PySide6.QtCore import QEvent

    return {
        int(kind): f'notify.{kind.name}[{int(kind)}]'
        for kind in QEvent.Type
        if int(kind) < int(QEvent.Type.User)
    }


def event_bucket(event_type: int) -> str:
    """Finite built-in type names; arbitrary application event IDs share one bucket."""
    if event_type >= 1000:
        return 'notify.User'
    return _event_buckets().get(event_type, 'notify.Other')


def application_class(accounting: CycleAccounting | None) -> type[QApplication]:
    """Return the unchanged QApplication unless notification diagnostics are enabled.

    Instantiate only after the native backend establishes per-monitor DPI awareness.
    notify measures delivery through the real superclass; it never filters events.
    """
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtWidgets import QApplication

    if accounting is None:
        return QApplication
    owner = accounting

    class MeasuredApplication(QApplication):
        def notify(self, receiver: QObject, event: QEvent) -> bool:
            if not owner.active:
                return super().notify(receiver, event)
            with owner.measure(event_bucket(int(event.type()))):
                return super().notify(receiver, event)

    return MeasuredApplication
