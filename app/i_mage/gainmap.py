"""Gain-map JPEGs (ISO 21496-1 / Ultra HDR): parse, resize, crop and rebuild without losing HDR.

A gain-map JPEG is an ordinary SDR JPEG (the "primary") plus a second JPEG (the gain map) that tells HDR
displays how much to brighten each area. Everything else is metadata:

  primary:  XMP (Google container: names the gain map and its byte length), ISO 21496-1 version box,
            MPF index (byte offsets of the images), ICC profile, EXIF
  gain map: XMP hdrgm:* (min/max boost, gamma, offsets, headroom), ISO 21496-1 parameters

Ordinary resizers decode the primary and drop the rest, which is why thumbnails lose HDR. The gain-map
parameters are ratios, independent of pixel dimensions, so a resized copy keeps them byte for byte:
resize both images, re-encode, copy the metadata, fix the container length and the MPF offsets.

Files straight from the X2D II hold four JPEGs (full-size SDR + gain map, and a reduced pair); the gain map
is found by its metadata, not by position. See the i-mage-app skill's references/gainmap-jpeg.md.
"""
from __future__ import annotations

import io
import re
import struct
from dataclasses import dataclass, field

from PIL import Image

# 100 MP is normal here; Pillow's bomb guard (89 MP warning, 179 MP error) would trip on panoramas.
Image.MAX_IMAGE_PIXELS = 1_000_000_000

SOI = b'\xff\xd8'
XMP_NS = b'http://ns.adobe.com/xap/1.0/\0'
ISO_NS = b'urn:iso:std:iso:ts:21496:-1\0'
MPF_NS = b'MPF\0'
ICC_NS = b'ICC_PROFILE\0'
EXIF_NS = b'Exif\0\0'
ICC_CHUNK = 65519


class GainMapError(ValueError):
    pass


@dataclass
class Segment:
    marker: int  # 0xE0..0xEF (APPn)
    body: bytes  # without the marker and length

    def encode(self) -> bytes:
        if len(self.body) + 2 > 0xFFFF:
            raise GainMapError('APP segment too large')
        return bytes([0xFF, self.marker]) + struct.pack('>H', len(self.body) + 2) + self.body


@dataclass
class JpegPart:
    data: bytes  # this JPEG's bytes (SOI..EOI)
    segments: list[Segment] = field(default_factory=list)  # its APPn metadata, in order

    def find(self, ns: bytes) -> list[Segment]:
        return [s for s in self.segments if s.body.startswith(ns)]

    @property
    def xmp(self) -> str:
        return b''.join(s.body[len(XMP_NS):] for s in self.find(XMP_NS)).decode('utf-8', 'replace')


@dataclass
class GainMapJpeg:
    primary: JpegPart
    gainmap: JpegPart | None

    @property
    def is_hdr(self) -> bool:
        return self.gainmap is not None

    @property
    def icc(self) -> bytes | None:
        chunks = sorted(self.primary.find(ICC_NS), key=lambda s: s.body[len(ICC_NS)])
        return b''.join(s.body[len(ICC_NS) + 2:] for s in chunks) or None

    @property
    def orientation(self) -> int:
        exif = self.primary.find(EXIF_NS)
        return _exif_orientation(exif[0].body) if exif else 1

    def params(self) -> dict:
        """The gain map's HDR parameters from its XMP (for display/manifests; the bytes are what get copied)."""
        if not self.gainmap:
            return {}
        x = self.gainmap.xmp
        out = {}
        for name in ('HDRCapacityMin', 'HDRCapacityMax', 'BaseRenditionIsHDR', 'Version'):
            m = re.search(rf'hdrgm:{name}="([^"]*)"', x) or re.search(rf'<hdrgm:{name}>([^<]*)<', x)
            if m:
                out[name] = m.group(1)
        for name in ('GainMapMin', 'GainMapMax', 'Gamma'):
            m = re.search(rf'hdrgm:{name}="([^"]*)"', x)
            if m:
                out[name] = [float(m.group(1))]
            else:
                m = re.search(rf'<hdrgm:{name}>(.*?)</hdrgm:{name}>', x, re.S)
                if m:
                    out[name] = [float(v) for v in re.findall(r'<rdf:li>([^<]*)</rdf:li>', m.group(1))]
        return out


def _exif_orientation(body: bytes) -> int:
    """Orientation (tag 0x0112) from an APP1 Exif body, without decoding the image."""
    t = body[len(EXIF_NS):]
    if len(t) < 8 or t[:2] not in (b'II', b'MM'):
        return 1
    e = '<' if t[:2] == b'II' else '>'
    ifd = struct.unpack(e + 'I', t[4:8])[0]
    if ifd + 2 > len(t):
        return 1
    n = struct.unpack(e + 'H', t[ifd:ifd + 2])[0]
    for k in range(n):
        p = ifd + 2 + 12 * k
        if p + 12 > len(t):
            break
        tag, typ = struct.unpack(e + 'HH', t[p:p + 4])
        if tag == 0x0112:
            v = struct.unpack(e + 'H', t[p + 8:p + 10])[0]
            return v if 1 <= v <= 8 else 1
    return 1


# ----- parsing --------------------------------------------------------------------------------------

def _app_segments(data: bytes) -> tuple[list[Segment], list[int]]:
    """APPn segments at the start of a JPEG, and the byte position of each."""
    i, segs, pos = 2, [], []
    while i + 4 <= len(data) and data[i] == 0xFF and 0xE0 <= data[i + 1] <= 0xEF:
        ln = struct.unpack('>H', data[i + 2:i + 4])[0]
        segs.append(Segment(data[i + 1], data[i + 4:i + 2 + ln]))
        pos.append(i)
        i += 2 + ln
    return segs, pos


def _mpf_images(seg: Segment, header_pos: int) -> list[tuple[int, int]]:
    """(absolute offset, size) of each image in an MPF index. Entry 0 (the primary) is at offset 0."""
    t = seg.body[len(MPF_NS):]
    if t[:2] not in (b'II', b'MM'):
        return []
    e = '<' if t[:2] == b'II' else '>'
    ifd = struct.unpack(e + 'I', t[4:8])[0]
    n = struct.unpack(e + 'H', t[ifd:ifd + 2])[0]
    entries = count = None
    for k in range(n):
        tag, _typ, cnt, val = struct.unpack(e + 'HHII', t[ifd + 2 + 12 * k:ifd + 14 + 12 * k])
        if tag == 0xB002:
            entries, count = val, cnt // 16
    out = []
    if entries is None or count is None:
        return out
    for k in range(count):
        _attr, size, off, _a, _b = struct.unpack(e + 'IIIHH', t[entries + 16 * k:entries + 16 * k + 16])
        out.append((0 if k == 0 else header_pos + off, size))
    return out


def _is_gainmap(part: JpegPart) -> bool:
    if any(len(s.body) > len(ISO_NS) + 8 for s in part.find(ISO_NS)):  # parameters, not just a version box
        return True
    return 'hdrgm:GainMapMax' in part.xmp


def parse(data: bytes) -> GainMapJpeg:
    if data[:2] != SOI:
        raise GainMapError('not a JPEG')
    segs, positions = _app_segments(data)
    primary = JpegPart(data, segs)
    candidates: list[tuple[int, int]] = []
    for seg, pos in zip(segs, positions):
        if seg.body.startswith(MPF_NS):
            candidates = _mpf_images(seg, pos + 4 + len(MPF_NS))[1:]
            break
    if not candidates:
        # Ultra HDR without MPF: the XMP container gives the gain map's length; it sits at the end.
        m = re.search(r'Item:Semantic="GainMap"[^>]*?Item:Length="(\d+)"', primary.xmp)
        if m:
            ln = int(m.group(1))
            candidates = [(len(data) - ln, ln)]
    for off, size in candidates:
        if off <= 0 or off + size > len(data) or data[off:off + 2] != SOI:
            continue
        gm_data = data[off:off + size]
        part = JpegPart(gm_data, _app_segments(gm_data)[0])
        if _is_gainmap(part):
            # The primary ends where the first extra image starts.
            first = min(o for o, _ in candidates if 0 < o <= len(data))
            primary.data = data[:first]
            return GainMapJpeg(primary, part)
    return GainMapJpeg(primary, None)


# ----- encoding --------------------------------------------------------------------------------------

def _encode_core(img: Image.Image, quality: int) -> bytes:
    """JPEG scan data (everything after the APPn segments) for an image."""
    buf = io.BytesIO()
    img.save(buf, 'JPEG', quality=quality, optimize=True, progressive=False,
             subsampling='4:2:0' if quality < 95 else '4:4:4')
    data = buf.getvalue()
    _segs, positions = _app_segments(data)
    if positions:
        last = positions[-1]
        return data[last + 2 + struct.unpack('>H', data[last + 2:last + 4])[0]:]
    return data[2:]


def _icc_segments(icc: bytes | None) -> list[Segment]:
    if not icc:
        return []
    n = (len(icc) + ICC_CHUNK - 1) // ICC_CHUNK
    return [Segment(0xE2, ICC_NS + bytes([k + 1, n]) + icc[k * ICC_CHUNK:(k + 1) * ICC_CHUNK]) for k in range(n)]


def _mpf_segment(primary_size: int, gm_size: int, gm_offset: int) -> Segment:
    """Big-endian MPF index with two images (primary, gain map), as Ultra HDR writers emit it."""
    e = '>'
    entries_off = 8 + 2 + 3 * 12 + 4
    ifd = struct.pack(e + 'H', 3)
    ifd += struct.pack(e + 'HHI4s', 0xB000, 7, 4, b'0100')
    ifd += struct.pack(e + 'HHII', 0xB001, 4, 1, 2)
    ifd += struct.pack(e + 'HHII', 0xB002, 7, 32, entries_off)
    ifd += struct.pack(e + 'I', 0)
    entries = struct.pack(e + 'IIIHH', 0x030000, primary_size, 0, 0, 0)
    entries += struct.pack(e + 'IIIHH', 0, gm_size, gm_offset, 0, 0)
    return Segment(0xE2, MPF_NS + b'MM\0*' + struct.pack(e + 'I', 8) + ifd + entries)


def _primary_xmp(src: GainMapJpeg, gm_size: int) -> list[Segment]:
    xmp = src.primary.find(XMP_NS)
    if not xmp or b'Item:Semantic="GainMap"' not in xmp[0].body:
        # No Google container (ISO-only file): write a minimal one so Chrome finds the gain map too.
        body = (XMP_NS + b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
                b'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description '
                b'xmlns:Container="http://ns.google.com/photos/1.0/container/" '
                b'xmlns:Item="http://ns.google.com/photos/1.0/container/item/" '
                b'xmlns:hdrgm="http://ns.adobe.com/hdr-gain-map/1.0/" hdrgm:Version="1.0"><Container:Directory>'
                b'<rdf:Seq><rdf:li rdf:parseType="Resource"><Container:Item Item:Semantic="Primary" '
                b'Item:Mime="image/jpeg"/></rdf:li><rdf:li rdf:parseType="Resource"><Container:Item '
                b'Item:Semantic="GainMap" Item:Mime="image/jpeg" Item:Length="0"/></rdf:li></rdf:Seq>'
                b'</Container:Directory></rdf:Description></rdf:RDF></x:xmpmeta>')
        xmp = [Segment(0xE1, body)]
    seg = xmp[0]
    body = re.sub(rb'(Item:Semantic="GainMap"[^>]*?Item:Length=")\d+(")', rb'\g<1>%d\2' % gm_size, seg.body)
    return [Segment(seg.marker, body)]


def build(primary: Image.Image, gainmap: Image.Image | None, src: GainMapJpeg, quality: int = 90,
          gm_quality: int = 85, extra_segments: list[Segment] | None = None) -> bytes:
    """A JPEG from (resized) images with src's colour profile and, if both exist, its gain-map metadata.

    No EXIF is written (renditions are public; camera/GPS data stays out). `extra_segments` (tests only)
    are placed first in the primary.
    """
    extra = list(extra_segments or [])
    icc_segs = _icc_segments(src.icc)
    core = _encode_core(primary, quality)
    if gainmap is None or src.gainmap is None:
        return SOI + b''.join(s.encode() for s in extra + icc_segs) + core
    gm_meta = [s for s in src.gainmap.segments if s.body.startswith((XMP_NS, ISO_NS))]
    gm_bytes = SOI + b''.join(s.encode() for s in gm_meta) + _encode_core(gainmap, gm_quality)
    iso = src.primary.find(ISO_NS)[:1] or [Segment(0xE2, ISO_NS + b'\0\0\0\0')]
    head = SOI + b''.join(s.encode() for s in extra + _primary_xmp(src, len(gm_bytes)) + iso)
    rest = b''.join(s.encode() for s in icc_segs) + core
    mpf_len = len(_mpf_segment(0, 0, 0).encode())  # fixed size: sizes/offsets don't change its length
    header_pos = len(head) + 4 + len(MPF_NS)
    primary_size = len(head) + mpf_len + len(rest)
    mpf = _mpf_segment(primary_size, len(gm_bytes), primary_size - header_pos)
    return head + mpf.encode() + rest + gm_bytes


# ----- decoded images -------------------------------------------------------------------------------

class Decoded:
    """A photo decoded once (orientation applied to both images) for many renditions/tiles.

    JPEGs keep their gain map. Other formats (formats.py) become a plain SDR source with their colour
    profile, so the same rendering path writes ordinary JPEG renditions for them."""

    def __init__(self, data: bytes):
        if data[:2] != SOI:
            from .formats import open_image
            img = open_image(data)
            self.src = GainMapJpeg(JpegPart(b'', _icc_segments(img.info.get('icc_profile'))), None)
            self.base = img
            self.gm = None
            return
        self.src = parse(data)
        base = Image.open(io.BytesIO(self.src.primary.data))
        orientation = self.src.orientation
        self.base = _orient(base.convert('RGB'), orientation)
        self.gm: Image.Image | None = None
        if self.src.gainmap:
            g = Image.open(io.BytesIO(self.src.gainmap.data))
            g = g.convert('L') if g.mode in ('L', 'I', 'I;16') else g.convert('RGB')
            self.gm = _orient(g, orientation)

    @property
    def size(self) -> tuple[int, int]:
        return self.base.size

    @property
    def gm_ratio(self) -> float:
        """Gain-map width / primary width (1, 1/2, 1/4…). Kept in every rendition."""
        return self.gm.size[0] / self.base.size[0] if self.gm else 1.0

    def render(self, base: Image.Image, gm: Image.Image | None, quality: int = 90) -> bytes:
        return build(base, gm, self.src, quality=quality)


def _orient(img: Image.Image, orientation: int) -> Image.Image:
    method = {2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180, 4: Image.Transpose.FLIP_TOP_BOTTOM,
              5: Image.Transpose.TRANSPOSE, 6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE,
              8: Image.Transpose.ROTATE_90}.get(orientation)
    return img.transpose(method) if method else img


def scaled(img: Image.Image, size: tuple[int, int]) -> Image.Image:
    if img.size == size:
        return img
    return img.resize(size, Image.Resampling.LANCZOS, reducing_gap=3.0)


__all__ = ['GainMapError', 'GainMapJpeg', 'JpegPart', 'Segment', 'Decoded', 'parse', 'build', 'scaled']
