"""Automatic photo tags for the admin: camera, lens, date, shape, HDR, format.

Tags are derived from what the admin's preview cache already knows about a photo (EXIF summary, size, HDR),
so they cost nothing to compute, follow the file wherever it moves, and are never written to the photo or
shown on the public site. Each tag is a (kind, value) pair; the admin filters and sorts by them.
"""
from __future__ import annotations

import os
import re

KINDS = ('camera', 'lens', 'year', 'month', 'orientation', 'range', 'format')

_MONTHS = ('January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October',
           'November', 'December')
_MAKE_NOISE = re.compile(r'[\s,]+(corporation|corp\.?|co\.?,?\s*ltd\.?|ltd\.?|inc\.?|imaging|optical|'
                         r'electric|digital|company)\b.*$', re.I)
_FORMATS = {'.jpg': 'JPEG', '.jpeg': 'JPEG', '.heic': 'HEIC', '.heif': 'HEIC', '.avif': 'AVIF', '.png': 'PNG',
            '.webp': 'WebP', '.tif': 'TIFF', '.tiff': 'TIFF'}


def camera_name(make: str, model: str) -> str:
    """'NIKON CORPORATION' + 'NIKON Z 8' -> 'NIKON Z 8'; 'Hasselblad' + 'X2D II 100C' -> 'Hasselblad X2D II 100C'."""
    make = _MAKE_NOISE.sub('', (make or '').strip()).strip()
    model = (model or '').strip()
    if not model:
        return make
    if not make or model.lower().startswith(make.split()[0].lower()):
        return model
    return f'{make} {model}'


def orientation(w: int, h: int) -> str:
    if not w or not h:
        return ''
    r = w / h
    if r >= 2 or r <= 0.5:
        return 'panorama'
    if abs(r - 1) < 0.05:
        return 'square'
    return 'landscape' if r > 1 else 'portrait'


def auto_tags(info: dict, name: str) -> list[list[str]]:
    """[[kind, value], ...] for one photo. `info` is the admin's preview info (w, h, hdr, exif)."""
    exif = info.get('exif') or {}
    out: list[list[str]] = []

    def add(kind: str, value) -> None:
        value = str(value or '').strip()
        if value:
            out.append([kind, value])

    add('camera', camera_name(str(exif.get('make') or ''), str(exif.get('model') or '')))
    add('lens', exif.get('lens'))
    m = re.match(r'(\d{4})[:\-](\d{2})', str(exif.get('taken') or ''))
    if m and 1 <= int(m.group(2)) <= 12:
        add('year', m.group(1))
        add('month', f'{m.group(1)}-{m.group(2)} {_MONTHS[int(m.group(2)) - 1]}')
    if info.get('ready'):
        add('orientation', orientation(info.get('w') or 0, info.get('h') or 0))
        add('range', 'HDR' if info.get('hdr') else 'SDR')
    add('format', _FORMATS.get(os.path.splitext(name)[1].lower(), ''))
    return out
