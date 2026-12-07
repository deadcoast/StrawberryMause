"""MathMaus precision-preserving geometry and explicit timeline scaling."""

from __future__ import annotations

import math
from dataclasses import dataclass

from .session import MAX_INTEGER, Grid, _integer


def _number(value: float, name: str) -> None:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f'{name} must be finite')


@dataclass(frozen=True, slots=True)
class ScreenSpec:
    """A display rectangle in one explicit native coordinate space.

    Physical pixels are the legacy/default Windows convention. Quartz supplies
    logical points. Header-only legacy data has recorded-display-units because
    its originating platform and backing scale cannot be inferred reliably.
    """

    width: int
    height: int
    origin_x: int = 0
    origin_y: int = 0
    coordinate_space: str = 'physical-pixels'

    def __post_init__(self) -> None:
        _integer(self.width, 'width', 1)
        _integer(self.height, 'height', 1)
        _integer(self.origin_x, 'origin_x', -MAX_INTEGER)
        _integer(self.origin_y, 'origin_y', -MAX_INTEGER)
        if self.coordinate_space not in (
            'physical-pixels',
            'logical-points',
            'recorded-display-units',
        ):
            raise ValueError('Unknown display coordinate_space')

    def contains(self, x: float, y: float) -> bool:
        """Addressable display bounds; right and bottom are exclusive."""
        _number(x, 'x')
        _number(y, 'y')
        return (
            self.origin_x <= x < self.origin_x + self.width
            and self.origin_y <= y < self.origin_y + self.height
        )


def pixel_to_normalized(x: float, y: float, spec: ScreenSpec) -> tuple[float, float]:
    """Normalize inclusive mathematical edges, preserving precision.

    Native capture uses contains first to select a monitor without overlap.
    Exact right/bottom edges are supported for portable geometry transforms.
    The legacy function name also accepts logical points when spec declares them.
    """
    _number(x, 'x')
    _number(y, 'y')
    xn, yn = (x - spec.origin_x) / spec.width, (y - spec.origin_y) / spec.height
    Grid(xn, yn)
    return xn, yn


def normalized_to_pixel(xn: float, yn: float, spec: ScreenSpec) -> tuple[int, int]:
    """Return addressable coordinates in spec's units, without guessing a scale."""
    Grid(xn, yn)
    return (
        spec.origin_x + min(spec.width - 1, round(xn * spec.width)),
        spec.origin_y + min(spec.height - 1, round(yn * spec.height)),
    )


def normalized_to_grid(xn: float, yn: float, grid_size: int) -> tuple[int, int]:
    """Explicit snapping only; stored session values remain normalized."""
    Grid(xn, yn)
    _integer(grid_size, 'grid_size', 1)
    return int(xn * grid_size), int(yn * grid_size)


def map_timestamp_to_timeline(
    timestamp_ms: int, start_ms: int, time_scale: float
) -> float:
    _integer(timestamp_ms, 'timestamp_ms')
    _integer(start_ms, 'start_ms')
    _number(time_scale, 'time_scale')
    if time_scale <= 0 or timestamp_ms < start_ms:
        raise ValueError('Scale must be positive and timestamp cannot precede start')
    position = (timestamp_ms - start_ms) / time_scale
    if not math.isfinite(position) or position > MAX_INTEGER:
        raise ValueError('Scaled time exceeds the portable integer range')
    return position
