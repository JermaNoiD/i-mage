"""Photo tags for the admin: your own (TagStore) plus automatic ones (camera, lens, date, shape, HDR, format).

Tags are derived from what the admin's preview cache already knows about a photo (EXIF summary, size, HDR),
so they cost nothing to compute, follow the file wherever it moves, and are never written to the photo or
shown on the public site. Each tag is a (kind, value) pair; the admin filters and sorts by them.
"""
from __future__ import annotations

import json
import os
import re
import threading

KINDS = ('tag', 'camera', 'lens', 'year', 'month', 'orientation', 'range', 'format')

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


# ----- your own tags --------------------------------------------------------------------------------------------

MAX_TAG = 40
MAX_TAGS_PER_PHOTO = 50


def clean_tag(text) -> str:
    tag = re.sub(r'\s+', ' ', str(text or '')).strip()
    if not tag:
        raise ValueError('a tag needs some text')
    if len(tag) > MAX_TAG:
        raise ValueError(f'tags are at most {MAX_TAG} characters')
    return tag


class TagStore:
    """Tags you add to photos, in <DATA>/admin/tags.json, keyed by the photo's CONTENT (the admin's content key),
    so they follow a photo through every move and rename. Admin only: never written to the file, never
    published. Identical copies of a photo share their tags."""

    def __init__(self, data_dir: str):
        self.path = os.path.join(data_dir, 'admin', 'tags.json')
        self._lock = threading.Lock()
        self._data: dict | None = None

    def _load(self) -> dict:
        if self._data is None:
            try:
                with open(self.path, encoding='utf-8') as f:
                    self._data = json.load(f)
            except (OSError, ValueError):
                self._data = {}
        return self._data

    def _save(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(self._data, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def get(self, key: str | None) -> list[str]:
        if not key:
            return []
        with self._lock:
            return list(self._load().get(key, []))

    def all_tags(self) -> dict:
        """{tag: number of photos (content keys) carrying it}"""
        out: dict = {}
        with self._lock:
            for tags in self._load().values():
                for t in tags:
                    out[t] = out.get(t, 0) + 1
        return out

    def change(self, keys: list[str], add=(), remove=()) -> None:
        add = [clean_tag(t) for t in add]
        drop = {clean_tag(t).lower() for t in remove}
        with self._lock:
            data = self._load()
            known = {t.lower(): t for tags in data.values() for t in tags}  # reuse existing spelling
            add = [known.get(t.lower(), t) for t in add]
            for key in keys:
                tags = [t for t in data.get(key, []) if t.lower() not in drop]
                for t in add:
                    if t.lower() not in {x.lower() for x in tags}:
                        tags.append(t)
                if len(tags) > MAX_TAGS_PER_PHOTO:
                    raise ValueError(f'a photo can carry at most {MAX_TAGS_PER_PHOTO} tags')
                if tags:
                    data[key] = sorted(tags, key=str.lower)
                else:
                    data.pop(key, None)
            self._save()
