from __future__ import annotations

from maus.python.core.mathematic_grid import (
    ScreenSpec,
    map_timestamp_to_timeline,
    normalized_to_grid,
    pixel_to_normalized,
)


def test_pixel_to_normalized_bounds() -> None:
    spec = ScreenSpec(1920, 1080)
    xn, yn = pixel_to_normalized(0, 0, spec)
    assert xn == 0.0 and yn == 0.0
    xn, yn = pixel_to_normalized(1920, 1080, spec)
    assert 0.99 <= xn <= 1.0 and 0.99 <= yn <= 1.0


def test_normalized_to_grid() -> None:
    gx, gy = normalized_to_grid(0.5, 0.5, 100)
    assert gx == 50 and gy == 50


def test_map_timestamp_to_timeline() -> None:
    t = map_timestamp_to_timeline(1100, 1000, 1.0)
    assert t == 100.0
    t2 = map_timestamp_to_timeline(2000, 1000, 2.0)
    assert t2 == 500.0


def test_origin_inverse_and_addressable_endpoint() -> None:
    from maus.domain.geometry import normalized_to_pixel

    screen = ScreenSpec(1920, 1080, -1920, -100)
    assert pixel_to_normalized(-960, 440, screen) == (0.5, 0.5)
    assert normalized_to_pixel(0.5, 0.5, screen) == (-960, 440)
    assert normalized_to_pixel(1, 1, screen) == (-1, 979)
    assert screen.contains(-1920, -100)
    assert not screen.contains(0, 980)


def test_invalid_dimensions_and_scales() -> None:
    import pytest

    for width in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            ScreenSpec(width, 1080)  # type: ignore[arg-type] -- invalid input
    for scale in (0, -1, float('nan'), float('inf')):
        with pytest.raises(ValueError):
            map_timestamp_to_timeline(1100, 1000, scale)
    assert map_timestamp_to_timeline(1100, 1000, 0.5) == 200
    with pytest.raises(ValueError):
        normalized_to_grid(0.5, 0.5, 0)


def test_timeline_rejects_overflow_from_tiny_positive_scale() -> None:
    import pytest

    with pytest.raises(ValueError):
        map_timestamp_to_timeline(1100, 1000, 5e-324)


def test_all_pixel_centers_roundtrip_exactly() -> None:
    from maus.domain.geometry import normalized_to_pixel

    screen = ScreenSpec(1920, 1080, -1920, -100)
    for offset in range(screen.width):
        point = (screen.origin_x + offset, screen.origin_y)
        assert (
            normalized_to_pixel(*pixel_to_normalized(*point, screen), screen) == point
        )
    for offset in range(screen.height):
        point = (screen.origin_x, screen.origin_y + offset)
        assert (
            normalized_to_pixel(*pixel_to_normalized(*point, screen), screen) == point
        )
