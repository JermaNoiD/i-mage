"""Photo formats I-Mage accepts, and how they are recognised and opened.

JPEG is the main format and the only one whose HDR is kept: gain-map JPEGs (Phocus, Lightroom, Ultra HDR)
go through gainmap.py untouched. Other common delivered formats are accepted and published as SDR
gain-map-free JPEG renditions; their originals are kept (and offered for download in shares) as uploaded.

  JPEG   .jpg .jpeg        HDR kept (gain map)
  HEIF   .heic .heif .hif  via pillow-heif (iPhone, Canon/Fuji HEIF)
  AVIF   .avif             Pillow
  PNG    .png              Pillow
  WebP   .webp             Pillow
  TIFF   .tif .tiff        Pillow (8-bit; 16-bit is reduced)

Raw camera files (3FR, CR3, DNG, …) are deliberately not supported.

The extension says what a file claims to be; the first bytes must agree (sniff), so a renamed file or a raw
with a .tif extension is refused with a clear message instead of failing somewhere in the pipeline.
"""
from __future__ import annotations

import io
import os

from PIL import Image, ImageOps

try:  # HEIC/HEIF. Optional so a missing wheel never takes JPEG down with it.
    import pillow_heif
    pillow_heif.register_heif_opener()
    HEIF_OK = True
except ImportError:  # pragma: no cover - the image and requirements include it
    HEIF_OK = False

FORMATS = {  # family -> (extensions, mime, label)
    'jpeg': (('.jpg', '.jpeg'), 'image/jpeg', 'JPEG'),
    'heif': (('.heic', '.heif', '.hif'), 'image/heic', 'HEIC'),
    'avif': (('.avif',), 'image/avif', 'AVIF'),
    'png': (('.png',), 'image/png', 'PNG'),
    'webp': (('.webp',), 'image/webp', 'WebP'),
    'tiff': (('.tif', '.tiff'), 'image/tiff', 'TIFF'),
}
PHOTO_EXTENSIONS = tuple(ext for exts, _m, _l in FORMATS.values() for ext in exts)
LABELS = ', '.join(label for _e, _m, label in FORMATS.values())
_BY_EXT = {ext: fam for fam, (exts, _m, _l) in FORMATS.items() for ext in exts}
_HEIF_BRANDS = {b'heic', b'heix', b'hevc', b'hevx', b'heim', b'heis', b'hevm', b'hevs', b'mif1', b'msf1'}
_AVIF_BRANDS = {b'avif', b'avis'}


def family_of(name: str) -> str | None:
    return _BY_EXT.get(os.path.splitext(name)[1].lower())


def is_photo_name(name: str) -> bool:
    return not name.startswith('.') and family_of(name) is not None


def mime_of(name: str) -> str:
    fam = family_of(name)
    return FORMATS[fam][1] if fam else 'application/octet-stream'


def sniff(head: bytes) -> str | None:
    """The format family from a file's first bytes (at least 32), or None."""
    if head[:3] == b'\xff\xd8\xff':
        return 'jpeg'
    if head[:8] == b'\x89PNG\r\n\x1a\n':
        return 'png'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'webp'
    if head[:4] in (b'II*\0', b'MM\0*'):
        return 'tiff'
    if head[4:8] == b'ftyp':
        size = int.from_bytes(head[:4], 'big')
        brands = {head[8:12]} | {head[i:i + 4] for i in range(16, min(size, len(head)) - 3, 4)}
        if brands & _AVIF_BRANDS:
            return 'avif'
        if brands & _HEIF_BRANDS:
            return 'heif'
    return None


def check(name: str, head: bytes) -> str:
    """Raise ValueError unless `name` is a supported photo whose bytes match its extension. Returns the family."""
    fam = family_of(name)
    if fam is None:
        raise ValueError(f'{name}: not a supported photo format ({LABELS}; raw files are not supported)')
    got = sniff(head)
    if got != fam:
        what = FORMATS[got][2] if got else 'an unknown or raw format'
        raise ValueError(f'{name} is not a {FORMATS[fam][2]} file (its contents look like {what})')
    if fam == 'heif' and not HEIF_OK:
        raise ValueError(f'{name}: HEIC support is not installed (pillow-heif)')
    return fam


def open_image(data: bytes) -> Image.Image:
    """A non-JPEG photo as 8-bit RGB with EXIF orientation applied; .info keeps 'icc_profile'."""
    img = Image.open(io.BytesIO(data))
    if getattr(img, 'n_frames', 1) > 1:
        img.seek(0)  # multi-page TIFF / image sequence: the first image
    icc = img.info.get('icc_profile')
    img = ImageOps.exif_transpose(img) or img
    if img.mode in ('RGBA', 'LA', 'PA') or (img.mode == 'P' and 'transparency' in img.info):
        rgba = img.convert('RGBA')
        flat = Image.new('RGB', rgba.size, (255, 255, 255))  # transparency becomes white
        flat.paste(rgba, mask=rgba.getchannel('A'))
        img = flat
    elif img.mode in ('I;16', 'I;16B', 'I;16L', 'I'):  # 16-bit greyscale
        img = img.convert('I').point(lambda v: v * (1 / 257)).convert('L').convert('RGB')
    elif img.mode != 'RGB':
        img = img.convert('RGB')
    img.load()
    if icc:
        img.info['icc_profile'] = icc
    return img


def read_xmp(path: str) -> str:
    """XMP packet of any supported file, as text ('' if none)."""
    fam = family_of(path)
    try:
        if fam == 'jpeg':
            from .gainmap import JpegPart, _app_segments
            with open(path, 'rb') as f:
                head = f.read(512 * 1024)
            return JpegPart(head, _app_segments(head)[0]).xmp
        with Image.open(path) as img:
            raw = img.info.get('xmp') or img.info.get('XML:com.adobe.xmp') or b''
            if not raw and hasattr(img, 'tag_v2'):
                raw = img.tag_v2.get(700, b'')  # TIFF XMP tag
    except (OSError, ValueError, SyntaxError):
        return ''
    if isinstance(raw, str):
        return raw
    if isinstance(raw, tuple):
        raw = bytes(raw)
    return bytes(raw).decode('utf-8', 'replace')
