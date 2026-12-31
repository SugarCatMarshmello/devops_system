from __future__ import annotations

import math
from pathlib import Path
import struct
import zlib
from typing import List, Optional, Sequence, Tuple

Point = Tuple[float, float]


def _cubic(p0: Point, p1: Point, p2: Point, p3: Point, t: float) -> Point:
    u = 1.0 - t
    return (
        u**3 * p0[0] + 3 * u**2 * t * p1[0] + 3 * u * t**2 * p2[0] + t**3 * p3[0],
        u**3 * p0[1] + 3 * u**2 * t * p1[1] + 3 * u * t**2 * p2[1] + t**3 * p3[1],
    )


def _sample_beziers(segments: Sequence[Sequence[Point]], steps: int = 20) -> List[Point]:
    pts: List[Point] = []
    for seg in segments:
        if len(seg) == 4:
            for i in range(steps):
                pts.append(_cubic(seg[0], seg[1], seg[2], seg[3], i / steps))
        else:
            pts.append(seg[0])
    return pts


_PEBBLE_POLY = _sample_beziers(
    [
        ((35.0, 3.0), (50.0, 3.0), (59.0, 13.0), (59.0, 28.0)),
        ((59.0, 28.0), (59.0, 44.0), (48.0, 59.0), (30.0, 59.0)),
        ((30.0, 59.0), (13.0, 59.0), (3.0, 48.0), (3.0, 33.0)),
        ((3.0, 33.0), (3.0, 15.0), (17.0, 3.0), (35.0, 3.0)),
    ],
    steps=20,
)

_CLOUD_POLY = _sample_beziers(
    [
        ((19.0, 40.5), (14.8, 40.5), (12.0, 37.5), (12.0, 33.6)),
        ((12.0, 33.6), (12.0, 30.0), (14.5, 27.1), (18.1, 26.7)),
        ((18.1, 26.7), (19.6, 21.2), (24.6, 17.5), (30.6, 17.5)),
        ((30.6, 17.5), (36.8, 17.5), (41.8, 21.6), (43.0, 27.3)),
        ((43.0, 27.3), (46.7, 27.8), (49.5, 30.8), (49.5, 34.5)),
        ((49.5, 34.5), (49.5, 38.1), (46.6, 40.5), (42.5, 40.5)),
        ((42.5, 40.5), (19.0, 40.5)),
    ],
    steps=16,
)

_DOT_POLY = _sample_beziers(
    [
        ((51.0, 43.0), (56.5, 43.0), (60.0, 46.8), (60.0, 52.0)),
        ((60.0, 52.0), (60.0, 57.0), (56.0, 60.0), (51.5, 60.0)),
        ((51.5, 60.0), (46.5, 60.0), (43.0, 56.5), (43.0, 51.2)),
        ((43.0, 51.2), (43.0, 46.5), (46.5, 43.0), (51.0, 43.0)),
    ],
    steps=14,
)

_NOTCH_POLY: List[Point] = []
for _px, _py in _DOT_POLY:
    _dx, _dy = _px - 51.5, _py - 51.5
    _dist = math.hypot(_dx, _dy) or 1.0
    _NOTCH_POLY.append((_px + _dx / _dist * 2.4, _py + _dy / _dist * 2.4))


def render_icon_png(size: int, ss: int = 4, bg: Optional[Tuple[int, int, int]] = None) -> bytes:
    """Render the Natural Organic brand icon to RGBA PNG bytes using stdlib only."""
    grid = size * ss
    scale = 64.0 / grid

    def raster_mask(poly: Sequence[Point]) -> List[bytearray]:
        mask = [bytearray(grid) for _ in range(grid)]
        n = len(poly)
        for gy in range(grid):
            y = (gy + 0.5) * scale
            xs: List[float] = []
            j = n - 1
            for i in range(n):
                xi, yi = poly[i]
                xj, yj = poly[j]
                if (yi > y) != (yj > y):
                    xs.append((xj - xi) * (y - yi) / (yj - yi) + xi)
                j = i
            xs.sort()
            row = mask[gy]
            for k in range(0, len(xs) - 1, 2):
                x0 = max(0, int(xs[k] / scale))
                x1 = min(grid, int(xs[k + 1] / scale) + 1)
                for gx in range(x0, x1):
                    xc = (gx + 0.5) * scale
                    if xs[k] <= xc < xs[k + 1]:
                        row[gx] = 1
        return mask

    m_pebble = raster_mask(_PEBBLE_POLY)
    m_cloud = raster_mask(_CLOUD_POLY)
    m_dot = raster_mask(_DOT_POLY)
    m_notch = raster_mask(_NOTCH_POLY)

    sage = (139 / 255.0, 157 / 255.0, 119 / 255.0)
    cream = (250 / 255.0, 246 / 255.0, 241 / 255.0)
    pill = (
        (0.55 * 250 + 0.45 * 139) / 255.0,
        (0.55 * 246 + 0.45 * 157) / 255.0,
        (0.55 * 241 + 0.45 * 119) / 255.0,
    )
    terra = (212 / 255.0, 163 / 255.0, 115 / 255.0)

    bg_r = (bg[0] / 255.0) if bg else 0.0
    bg_g = (bg[1] / 255.0) if bg else 0.0
    bg_b = (bg[2] / 255.0) if bg else 0.0
    has_bg = bg is not None

    raw = bytearray()
    inv_ss2 = 1.0 / (ss * ss)
    for py in range(size):
        raw.append(0)
        gy0 = py * ss
        for px in range(size):
            gx0 = px * ss
            tr = tg = tb = ta = 0.0
            for sy in range(ss):
                gy = gy0 + sy
                y = (gy + 0.5) * scale
                in_y_pill = 45.0 <= y <= 48.2
                rp = m_pebble[gy]
                rc = m_cloud[gy]
                rd = m_dot[gy]
                rn = m_notch[gy]
                for sx in range(ss):
                    gx = gx0 + sx
                    if rd[gx]:
                        tr += terra[0]
                        tg += terra[1]
                        tb += terra[2]
                        ta += 1.0
                    elif not rn[gx] and rp[gx]:
                        if rc[gx]:
                            tr += cream[0]
                            tg += cream[1]
                            tb += cream[2]
                            ta += 1.0
                        else:
                            if in_y_pill:
                                x = (gx + 0.5) * scale
                                cx = 21.6 if x < 21.6 else (35.4 if x > 35.4 else x)
                                if (x - cx) ** 2 + (y - 46.6) ** 2 <= 2.56:
                                    tr += pill[0]
                                    tg += pill[1]
                                    tb += pill[2]
                                    ta += 1.0
                                    continue
                            tr += sage[0]
                            tg += sage[1]
                            tb += sage[2]
                            ta += 1.0
                    elif has_bg:
                        tr += bg_r
                        tg += bg_g
                        tb += bg_b
                        ta += 1.0
            tr *= inv_ss2
            tg *= inv_ss2
            tb *= inv_ss2
            ta *= inv_ss2
            if ta > 1e-6:
                ur = min(255, max(0, int(round((tr / ta) * 255))))
                ug = min(255, max(0, int(round((tg / ta) * 255))))
                ub = min(255, max(0, int(round((tb / ta) * 255))))
                ua = min(255, max(0, int(round(ta * 255))))
            else:
                ur = ug = ub = ua = 0
            raw.extend((ur, ug, ub, ua))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + _chunk(b"IEND", b"")
    )


def build_favicon_ico() -> bytes:
    """Build a multi-resolution (16x16, 32x32, 48x48) ICO binary."""
    frames = [(sz, render_icon_png(sz, ss=4)) for sz in (16, 32, 48)]
    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries: List[bytes] = []
    blobs: List[bytes] = []
    for sz, data in frames:
        entries.append(struct.pack("<BBBBHHII", sz, sz, 0, 0, 1, 32, len(data), offset))
        blobs.append(data)
        offset += len(data)
    return header + b"".join(entries) + b"".join(blobs)


def ensure_favicon_assets(static_dir: Path) -> Tuple[Path, Path]:
    """Ensure favicon.ico and apple-touch-icon.png exist under static_dir."""
    static_dir.mkdir(parents=True, exist_ok=True)
    ico_path = static_dir / "favicon.ico"
    apple_path = static_dir / "apple-touch-icon.png"

    if not ico_path.exists() or ico_path.stat().st_size == 0:
        ico_path.write_bytes(build_favicon_ico())
    if not apple_path.exists() or apple_path.stat().st_size == 0:
        apple_path.write_bytes(render_icon_png(180, ss=3, bg=(250, 246, 241)))

    return ico_path, apple_path
