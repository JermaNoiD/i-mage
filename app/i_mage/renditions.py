"""HDR renditions of one photo: a width ladder for srcset, and a deep-zoom tile pyramid.

Every output is a gain-map JPEG (when the source has one), so thumbnails, display sizes and zoom tiles all
keep HDR. Output folder (one per photo, keyed by content hash and pipeline settings):

  manifest.json        sizes, widths, tile levels, HDR parameters, selected EXIF
  w400.jpg … w3200.jpg  width ladder (never upscaled; the original's own width is the cap)
  tiles/<level>/<col>_<row>.jpg   Deep Zoom layout: level max = full resolution, each lower level halves

Renditions carry no EXIF (they get published); the manifest keeps the non-private camera fields.

A watermarked gallery gets its own folder per photo, <key>-wm<fingerprint>/, with the mark burned into the
full-resolution image before anything is scaled (watermark.py); the unmarked folder stays as it is.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import shutil
import tempfile
import threading
from dataclasses import dataclass

from PIL import ExifTags, Image

from . import __version__
from . import formats  # noqa: F401  (registers the HEIF opener for exif_summary)
from .gainmap import Decoded, scaled
from .watermark import Watermark

PIPELINE = 1  # bump when output changes, so cached renditions are rebuilt


@dataclass(frozen=True)
class Settings:
    widths: tuple[int, ...] = (400, 800, 1200, 1600, 2400, 3200)
    tile_size: int = 512
    quality: int = 90
    tile_quality: int = 85
    tiles: bool = True

    def fingerprint(self) -> str:
        return f'p{PIPELINE}-w{"_".join(map(str, self.widths))}-t{self.tile_size if self.tiles else 0}-q{self.quality}_{self.tile_quality}'


def content_key(path: str) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()[:24]


def ladder(width: int, widths: tuple[int, ...]) -> list[int]:
    """Widths to produce for an image `width` px wide: the configured ones below it, plus its own width
    (so the largest rendition is never upscaled and the original's full width is available)."""
    out = [w for w in widths if w < width]
    if width <= max(widths):
        out.append(width)
    return out


def tile_levels(width: int, height: int, tile: int) -> list[dict]:
    """Deep Zoom levels: max level = full size; level k has size ceil(full / 2**(max-k)). Levels smaller than
    one tile are skipped except the first that fits in a single tile."""
    max_level = math.ceil(math.log2(max(width, height))) if max(width, height) > 1 else 0
    levels = []
    for level in range(max_level, -1, -1):
        scale = 2 ** (max_level - level)
        w, h = math.ceil(width / scale), math.ceil(height / scale)
        levels.append({'level': level, 'width': w, 'height': h,
                       'cols': math.ceil(w / tile), 'rows': math.ceil(h / tile)})
        if w <= tile and h <= tile:
            break
    return levels[::-1]


_EXIF_KEEP = {
    'Make': 'make', 'Model': 'model', 'LensModel': 'lens', 'FNumber': 'aperture', 'ExposureTime': 'shutter',
    'ISOSpeedRatings': 'iso', 'PhotographicSensitivity': 'iso', 'FocalLength': 'focal_length',
    'DateTimeOriginal': 'taken', 'Artist': 'artist', 'Copyright': 'copyright',
}


def exif_summary(data: bytes) -> dict:
    """Camera/lens/exposure fields for captions. No GPS, no serial numbers."""
    try:
        exif = Image.open(io.BytesIO(data)).getexif()
    except Exception:
        return {}
    return _summarize(exif)


def exif_summary_file(path: str) -> dict:
    """exif_summary() for a file on disk, reading only its header (Pillow opens lazily: no pixel decode,
    so a 300 MB TIFF costs a few KB)."""
    try:
        with Image.open(path) as img:
            return _summarize(img.getexif())
    except Exception:
        return {}


def _summarize(exif) -> dict:
    merged = dict(exif)
    try:
        merged.update(exif.get_ifd(ExifTags.IFD.Exif))
    except Exception:
        pass
    out = {}
    for tag, value in merged.items():
        name = _EXIF_KEEP.get(ExifTags.TAGS.get(tag, ''))
        if not name or name in out:
            continue
        if isinstance(value, bytes):
            continue
        if isinstance(value, tuple) and len(value) == 1:
            value = value[0]
        if hasattr(value, 'numerator') and not isinstance(value, int):
            value = float(value)
        if isinstance(value, str):
            value = value.strip('\x00 ').strip()
            if not value:
                continue
        out[name] = value
    return out


def render_photo(path: str, out_dir: str, settings: Settings, progress=None, watermark: Watermark | None = None) -> dict:
    """Render all renditions of one photo into out_dir (atomically: built in a temp dir, then swapped in)."""
    with open(path, 'rb') as f:
        data = f.read()
    dec = Decoded(data)
    if watermark is not None:
        watermark.apply(dec.base)
    width, height = dec.size
    parent = os.path.dirname(out_dir.rstrip('/')) or '.'
    os.makedirs(parent, exist_ok=True)
    work = tempfile.mkdtemp(prefix='.render-', dir=parent)
    try:
        widths = []
        for w in ladder(width, settings.widths):
            h = max(1, round(height * w / width))
            gm = scaled(dec.gm, (max(1, round(w * dec.gm_ratio)), max(1, round(h * dec.gm_ratio)))) if dec.gm else None
            with open(os.path.join(work, f'w{w}.jpg'), 'wb') as f:
                f.write(dec.render(scaled(dec.base, (w, h)), gm, settings.quality))
            widths.append({'width': w, 'height': h, 'file': f'w{w}.jpg'})
            if progress:
                progress('width', w)
        levels = tile_levels(width, height, settings.tile_size) if settings.tiles else []
        if levels:
            _render_tiles(dec, levels, settings, os.path.join(work, 'tiles'), progress)
        manifest = {
            'version': __version__, 'pipeline': settings.fingerprint(), 'source': os.path.basename(path),
            'source_bytes': len(data), 'width': width, 'height': height, 'hdr': dec.src.is_hdr,
            'gain_map': dec.src.params() if dec.src.is_hdr else None,
            'gain_map_ratio': round(dec.gm_ratio, 4) if dec.gm else None,
            'widths': widths,
            'tiles': {'size': settings.tile_size, 'format': 'jpg', 'levels': levels} if levels else None,
            'exif': exif_summary(data),
            'watermark': watermark.fingerprint() if watermark is not None else None,
        }
        with open(os.path.join(work, 'manifest.json'), 'w') as f:
            json.dump(manifest, f, indent=1)
        if os.path.exists(out_dir):
            shutil.rmtree(out_dir)
        os.replace(work, out_dir)
        return manifest
    finally:
        if os.path.isdir(work):
            shutil.rmtree(work, ignore_errors=True)


def _render_tiles(dec: Decoded, levels: list[dict], s: Settings, root: str, progress=None) -> None:
    base, gm = dec.base, dec.gm
    for lv in reversed(levels):  # full size first, then halve
        w, h = lv['width'], lv['height']
        if base.size != (w, h):
            halving = (math.ceil(base.size[0] / 2), math.ceil(base.size[1] / 2)) == (w, h)
            base = base.reduce(2) if halving else scaled(base, (w, h))  # reduce(): exact 2x box filter, fast
            if gm is not None:
                gw, gh = max(1, round(w * dec.gm_ratio)), max(1, round(h * dec.gm_ratio))
                gm = scaled(gm, (gw, gh))
        folder = os.path.join(root, str(lv['level']))
        os.makedirs(folder, exist_ok=True)
        r = (gm.size[0] / base.size[0]) if gm is not None else 1.0
        t = s.tile_size
        for row in range(lv['rows']):
            for col in range(lv['cols']):
                box = (col * t, row * t, min(w, (col + 1) * t), min(h, (row + 1) * t))
                tile_gm = None
                if gm is not None:
                    gbox = (int(box[0] * r), int(box[1] * r), max(int(box[0] * r) + 1, round(box[2] * r)),
                            max(int(box[1] * r) + 1, round(box[3] * r)))
                    tile_gm = gm.crop(gbox)
                with open(os.path.join(folder, f'{col}_{row}.jpg'), 'wb') as f:
                    f.write(dec.render(base.crop(box), tile_gm, s.tile_quality))
        if progress:
            progress('level', lv['level'])


class RenditionStore:
    """Renditions on local disk, one folder per photo content: <data>/<subdir>/<key>/.

    The admin keeps its small previews in a second store (subdir='previews', its own key cache), so the
    two never fight over one folder with different settings."""

    def __init__(self, data_dir: str, settings: Settings, subdir: str = 'renditions', keys_file: str = 'photo-keys.json'):
        self.root = os.path.join(data_dir, subdir)
        self.settings = settings
        os.makedirs(self.root, exist_ok=True)
        self._keys_path = os.path.join(data_dir, keys_file)
        self._keys: dict | None = None
        self._lock = threading.Lock()

    def key_for(self, path: str) -> str:
        """Content key of a photo, cached by (size, mtime) so builds don't re-read 100 MB files.
        Thread-safe; call from one process only (the cache file is not shared between workers)."""
        with self._lock:
            return self._key_for(path)

    def known_keys(self) -> dict:
        """{content key: path} for cached photos whose file still exists."""
        with self._lock:
            self._key_for(None)
            items = list((self._keys or {}).items())
        return {e['key']: p for p, e in items if os.path.exists(p)}

    def remember(self, path: str, key: str) -> None:
        """Record a key computed elsewhere (e.g. while the file was being received)."""
        with self._lock:
            self._key_for(None)
            st = os.stat(path)
            assert self._keys is not None
            self._keys[os.path.abspath(path)] = {'sig': f'{st.st_size}:{st.st_mtime_ns}', 'key': key}
            self._save_keys()

    def moved(self, old: str, new: str) -> None:
        """A photo was renamed/moved (same bytes, same mtime): carry its cached key over instead of re-hashing."""
        with self._lock:
            self._key_for(None)
            entry = (self._keys or {}).pop(os.path.abspath(old), None)
            if entry is not None and self._keys is not None:
                self._keys[os.path.abspath(new)] = entry
                self._save_keys()

    def forget(self, path: str) -> None:
        with self._lock:
            self._key_for(None)
            if self._keys is not None and self._keys.pop(os.path.abspath(path), None) is not None:
                self._save_keys()

    def _save_keys(self) -> None:
        tmp = f'{self._keys_path}.tmp'
        with open(tmp, 'w') as f:
            json.dump(self._keys, f)
        os.replace(tmp, self._keys_path)

    def _key_for(self, path: str | None) -> str:
        keys = self._keys
        if keys is None:
            try:
                with open(self._keys_path) as f:
                    keys = json.load(f)
            except (OSError, ValueError):
                keys = {}
            self._keys = keys
        if path is None:
            return ''
        st = os.stat(path)
        sig = f'{st.st_size}:{st.st_mtime_ns}'
        entry = keys.get(os.path.abspath(path))
        if entry and entry.get('sig') == sig:
            return entry['key']
        key = content_key(path)
        keys[os.path.abspath(path)] = {'sig': sig, 'key': key}
        self._save_keys()
        return key

    @staticmethod
    def variant(key: str, watermark: Watermark | None) -> str:
        """The rendition folder name for a photo, with or without a watermark."""
        return f'{key}-wm{watermark.fingerprint()}' if watermark is not None else key

    def folder(self, key: str) -> str:
        return os.path.join(self.root, key)

    def manifest(self, key: str) -> dict | None:
        try:
            with open(os.path.join(self.folder(key), 'manifest.json')) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def is_current(self, key: str) -> bool:
        m = self.manifest(key)
        return bool(m and m.get('pipeline') == self.settings.fingerprint())

    def ensure(self, path: str, key: str | None = None, force: bool = False, progress=None,
               watermark: Watermark | None = None) -> tuple[str, dict, bool]:
        """(folder key, manifest, rendered_now). Renders only when missing, outdated or forced.
        `key` is the photo's content key; with a watermark the folder is its marked variant."""
        folder_key = self.variant(key or content_key(path), watermark)
        if not force and self.is_current(folder_key):
            return folder_key, self.manifest(folder_key) or {}, False
        return folder_key, render_photo(path, self.folder(folder_key), self.settings, progress, watermark), True
