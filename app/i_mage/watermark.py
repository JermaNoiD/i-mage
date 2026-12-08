"""Watermarks: a faint, repeating logo pattern burned into a gallery's renditions.

The mark is drawn once into the full-resolution base image, before any scaling, so every rendition width
and every deep-zoom tile carries the same pattern at the same place. It is burned into the pixels (not a
page overlay), so opening an image URL directly doesn't remove it.

The logo becomes a single-colour stamp: its transparency (PNG/WebP) is the shape; a logo without
transparency uses its brightness against the background instead. Each stamp is white or black: fixed, or
`auto`, which picks whichever contrasts with the photo underneath that stamp (black on bright sky, white on
shadows), so the mark stays faint but visible everywhere.

Only the SDR base image is marked; the gain map is left as is, so HDR still works (in bright HDR areas the
mark is boosted along with the photo).
"""
from __future__ import annotations

import hashlib
import math
import os
import threading
from dataclasses import dataclass

from PIL import Image, ImageColor, ImageOps, ImageStat

from . import formats  # noqa: F401  (registers AVIF/HEIF openers, for logos in those formats)

COLORS = ('auto', 'white', 'black')
RASTER_EXTS = ('.png', '.webp', '.jpg', '.jpeg', '.gif', '.avif')


class WatermarkError(ValueError):
    pass


@dataclass(frozen=True)
class Watermark:
    logo: str  # absolute path to a raster image
    color: str = 'auto'  # auto | white | black
    opacity: int = 15  # percent
    size: int = 20  # stamp width, percent of the photo's shorter side
    spacing: float = 1.0  # gap between stamps, in stamp widths
    angle: int = -30  # degrees (negative = rising to the right)

    def fingerprint(self) -> str:
        """Changes whenever the marked pixels could change (logo bytes or any parameter)."""
        st = os.stat(self.logo)
        cache_key = (self, st.st_mtime_ns, st.st_size)
        fp = _fingerprints.get(cache_key)
        if fp is None:
            h = hashlib.sha256()
            with open(self.logo, 'rb') as f:
                h.update(f.read())
            h.update(f'{self.color}|{self.opacity}|{self.size}|{self.spacing:g}|{self.angle}'.encode())
            fp = _fingerprints[cache_key] = h.hexdigest()[:10]
        return fp

    def apply(self, img: Image.Image) -> Image.Image:
        """Burn the pattern into img (modified in place and returned)."""
        return apply(img, self)


_masks: dict = {}
_masks_lock = threading.Lock()
_fingerprints: dict = {}


def logo_mask(path: str) -> Image.Image:
    """The logo's shape as an 'L' mask (255 = logo), cropped to its content. Cached per file."""
    with open(path, 'rb') as f:
        data = f.read()
    key = hashlib.sha256(data).hexdigest()
    with _masks_lock:
        if key in _masks:
            return _masks[key]
    try:
        logo = Image.open(path)
        logo.load()
    except Exception as e:
        raise WatermarkError(f'{path}: not an image Pillow can read ({e}); use a PNG or WebP logo') from e
    logo = ImageOps.exif_transpose(logo)
    rgba = logo.convert('RGBA')
    alpha = rgba.getchannel('A')
    if alpha.getextrema()[0] < 250:  # has real transparency: that is the shape
        mask = alpha
    else:  # opaque logo: dark-on-light or light-on-dark, judged by the corners
        lum = rgba.convert('L')
        w, h = lum.size
        corners = [lum.getpixel(p) for p in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
        background_is_light = sorted(corners)[1] >= 128
        mask = ImageOps.invert(lum) if background_is_light else lum
        mask = ImageOps.autocontrast(mask)
    box = mask.point(lambda v: 255 if v > 8 else 0).getbbox()
    if not box:
        raise WatermarkError(f'{path}: the logo is empty (fully transparent or one flat colour)')
    mask = mask.crop(box)
    with _masks_lock:
        _masks[key] = mask
    return mask


def apply(img: Image.Image, wm: Watermark) -> Image.Image:
    W, H = img.size
    shape = logo_mask(wm.logo)
    sw = max(8, round(min(W, H) * wm.size / 100))
    sh = max(1, round(shape.size[1] * sw / shape.size[0]))
    stamp = shape.resize((sw, sh), Image.Resampling.LANCZOS)
    stamp = stamp.rotate(wm.angle, resample=Image.Resampling.BICUBIC, expand=True)
    stamp = stamp.point(lambda v, k=wm.opacity / 100: round(v * k))
    mw, mh = stamp.size

    # Lattice in the rotated frame: rows of stamps, every other row shifted half a step (a brick pattern),
    # covering the whole image whatever the angle.
    dx = sw * (1 + wm.spacing)
    dy = sh * (1 + wm.spacing) + sw * 0.25
    a = math.radians(-wm.angle)  # PIL rotates counter-clockwise; image y points down
    ux, uy = math.cos(a), math.sin(a)  # along a row
    vx, vy = -math.sin(a), math.cos(a)  # across rows
    cx, cy = W / 2, H / 2
    reach = math.hypot(W, H) / 2 + max(mw, mh)
    n_i = int(reach / dx) + 2
    n_j = int(reach / dy) + 2

    lum = None
    scale = 1.0
    if wm.color == 'auto':
        scale = min(1.0, 512 / max(W, H))
        lum = img.convert('L').resize((max(1, round(W * scale)), max(1, round(H * scale))), Image.Resampling.BOX)
    fixed = None if wm.color == 'auto' else ImageColor.getcolor(wm.color, img.mode)
    white, black = ImageColor.getcolor('white', img.mode), ImageColor.getcolor('black', img.mode)

    for j in range(-n_j, n_j + 1):
        shift = dx / 2 if j % 2 else 0.0
        for i in range(-n_i, n_i + 1):
            s, t = i * dx + shift, j * dy
            px, py = cx + s * ux + t * vx, cy + s * uy + t * vy
            x0, y0 = round(px - mw / 2), round(py - mh / 2)
            # clip the stamp to the image
            l, tp, r, b = max(0, x0), max(0, y0), min(W, x0 + mw), min(H, y0 + mh)
            if l >= r or tp >= b:
                continue
            m = stamp.crop((l - x0, tp - y0, r - x0, b - y0))
            if not m.getbbox():
                continue
            if fixed is not None:
                color = fixed
            else:
                region = lum.crop((int(l * scale), int(tp * scale), max(int(l * scale) + 1, math.ceil(r * scale)),
                                   max(int(tp * scale) + 1, math.ceil(b * scale))))
                small_mask = m.resize(region.size, Image.Resampling.BOX)
                mean = ImageStat.Stat(region, mask=small_mask.point(lambda v: 255 if v else 0)).mean[0] \
                    if small_mask.getbbox() else ImageStat.Stat(region).mean[0]
                color = black if mean > 150 else white
            img.paste(color, (l, tp, r, b), m)
    return img


def check_logo(path: str) -> None:
    """Raise WatermarkError unless path is a logo the watermark can use."""
    if not path.lower().endswith(RASTER_EXTS):
        raise WatermarkError('the watermark needs a PNG or WebP logo (SVG logos only work on the loading screen); '
                             'upload one under Site → Images and pick it as the watermark image')
    logo_mask(path)


__all__ = ['Watermark', 'WatermarkError', 'COLORS', 'RASTER_EXTS', 'apply', 'check_logo', 'logo_mask']
