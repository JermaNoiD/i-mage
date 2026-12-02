import io
import os
import struct
import sys

import pytest
from PIL import Image, ImageCms

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'app'))

from i_mage import gainmap as gmod  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
SAMPLE_JPEG = os.path.join(ROOT, 'Scotland_0213.jpg')  # the user's real X2D II HDR export (git-ignored)

GM_XMP = (gmod.XMP_NS + b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
          b'<rdf:Description xmlns:hdrgm="http://ns.adobe.com/hdr-gain-map/1.0/" hdrgm:Version="1.0" '
          b'hdrgm:GainMapMin="0" hdrgm:GainMapMax="3" hdrgm:Gamma="1" hdrgm:OffsetSDR="0.015625" '
          b'hdrgm:OffsetHDR="0.015625" hdrgm:HDRCapacityMin="0" hdrgm:HDRCapacityMax="3" '
          b'hdrgm:BaseRenditionIsHDR="False"/></rdf:RDF></x:xmpmeta>')
ISO_PARAMS = gmod.ISO_NS + bytes(range(64))  # opaque payload: must survive byte for byte
PRIMARY_XMP = (gmod.XMP_NS + b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
               b'<rdf:Description xmlns:Container="http://ns.google.com/photos/1.0/container/" '
               b'xmlns:Item="http://ns.google.com/photos/1.0/container/item/" xmlns:hdrgm="http://ns.adobe.com/hdr-gain-map/1.0/" '
               b'hdrgm:Version="1.0"><Container:Directory><rdf:Seq><rdf:li rdf:parseType="Resource"><Container:Item '
               b'Item:Semantic="Primary" Item:Mime="image/jpeg"/></rdf:li><rdf:li rdf:parseType="Resource">'
               b'<Container:Item Item:Semantic="GainMap" Item:Mime="image/jpeg" Item:Length="1"/></rdf:li></rdf:Seq>'
               b'</Container:Directory></rdf:Description></rdf:RDF></x:xmpmeta>')


def icc_bytes() -> bytes:
    return ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes()


def exif_segment(orientation=1, model='X2D II 100C') -> gmod.Segment:
    exif = Image.Exif()
    exif[0x0112] = orientation
    exif[0x010F] = 'Hasselblad'
    exif[0x0110] = model
    body = exif.tobytes()
    if not body.startswith(b'Exif\0\0'):
        body = b'Exif\0\0' + body
    return gmod.Segment(0xE1, body)


def split_images(w, h, gm_ratio=1.0, gm_mode='RGB'):
    """Base: left half red, right half blue. Gain map: left dark (no boost), right bright (full boost)."""
    base = Image.new('RGB', (w, h), (200, 30, 30))
    base.paste((30, 30, 200), (w // 2, 0, w, h))
    gw, gh = max(1, round(w * gm_ratio)), max(1, round(h * gm_ratio))
    fill_dark, fill_bright = (0, 0, 0) if gm_mode == 'RGB' else 0, (255, 255, 255) if gm_mode == 'RGB' else 255
    gm = Image.new(gm_mode, (gw, gh), fill_dark)
    gm.paste(fill_bright, (gw // 2, 0, gw, gh))
    return base, gm


def make_hdr_jpeg(w=1200, h=800, gm_ratio=1.0, gm_mode='RGB', orientation=1, xmp=True, iso=True) -> bytes:
    base, gm = split_images(w, h, gm_ratio, gm_mode)
    primary_segs = []
    if xmp:
        primary_segs.append(gmod.Segment(0xE1, PRIMARY_XMP))
    if iso:
        primary_segs.append(gmod.Segment(0xE2, gmod.ISO_NS + b'\0\0\0\0'))
    primary_segs += gmod._icc_segments(icc_bytes())
    gm_segs = ([gmod.Segment(0xE1, GM_XMP)] if xmp else []) + ([gmod.Segment(0xE2, ISO_PARAMS)] if iso else [])
    src = gmod.GainMapJpeg(gmod.JpegPart(b'', primary_segs), gmod.JpegPart(b'', gm_segs))
    return gmod.build(base, gm, src, extra_segments=[exif_segment(orientation)])


def make_sdr_jpeg(w=1200, h=800) -> bytes:
    base, _ = split_images(w, h)
    buf = io.BytesIO()
    base.save(buf, 'JPEG', quality=90, icc_profile=icc_bytes(), exif=Image.Exif().tobytes())
    return buf.getvalue()


def make_camera_style_jpeg(w=1200, h=800) -> bytes:
    """Like a straight-from-camera X2D II file: MPF lists [primary, a reduced SDR copy, the gain map], so the
    gain map is NOT the second image and must be found by its metadata."""
    base, gm = split_images(w, h)
    def enc(img, segs=()):
        return gmod.SOI + b''.join(s.encode() for s in segs) + gmod._encode_core(img, 85)
    reduced = enc(base.resize((w // 3, h // 3)))
    gm_bytes = enc(gm, [gmod.Segment(0xE1, GM_XMP), gmod.Segment(0xE2, ISO_PARAMS)])
    core = gmod._encode_core(base, 85)
    head = gmod.SOI + gmod.Segment(0xE2, gmod.ISO_NS + b'\0\0\0\0').encode()
    icc = b''.join(s.encode() for s in gmod._icc_segments(icc_bytes()))

    def mpf(sizes_offsets, primary_size):
        e = '>'
        entries_off = 8 + 2 + 3 * 12 + 4
        n = len(sizes_offsets) + 1
        ifd = struct.pack(e + 'H', 3) + struct.pack(e + 'HHI4s', 0xB000, 7, 4, b'0100')
        ifd += struct.pack(e + 'HHII', 0xB001, 4, 1, n) + struct.pack(e + 'HHII', 0xB002, 7, 16 * n, entries_off)
        ifd += struct.pack(e + 'I', 0)
        entries = struct.pack(e + 'IIIHH', 0x030000, primary_size, 0, 0, 0)
        for size, off in sizes_offsets:
            entries += struct.pack(e + 'IIIHH', 0, size, off, 0, 0)
        return gmod.Segment(0xE2, gmod.MPF_NS + b'MM\0*' + struct.pack(e + 'I', 8) + ifd + entries).encode()

    mpf_len = len(mpf([(0, 0), (0, 0)], 0))
    header_pos = len(head) + 4 + len(gmod.MPF_NS)
    primary_size = len(head) + mpf_len + len(icc) + len(core)
    rel = primary_size - header_pos
    seg = mpf([(len(reduced), rel), (len(gm_bytes), rel + len(reduced))], primary_size)
    return head + seg + icc + core + reduced + gm_bytes


def mean_rgb(img: Image.Image, box):
    region = img.crop(box).convert('RGB')
    px = list(region.getdata())
    return tuple(sum(c[i] for c in px) / len(px) for i in range(3))


@pytest.fixture
def library(tmp_path):
    lib = tmp_path / 'library'
    (lib / 'portfolio').mkdir(parents=True)
    (lib / 'portfolio' / 'gallery.yaml').write_text('title: Portfolio\nvisibility: public\n')
    (lib / 'portfolio' / 'b_hdr.jpg').write_bytes(make_hdr_jpeg(1600, 1000))
    (lib / 'portfolio' / 'a_sdr.jpg').write_bytes(make_sdr_jpeg(800, 600))
    (lib / 'clients' / 'smith').mkdir(parents=True)
    (lib / 'clients' / 'smith' / 'p1.jpg').write_bytes(make_hdr_jpeg(900, 1200, gm_ratio=0.5, gm_mode='L'))
    (lib / '@eaDir').mkdir()
    (lib / '@eaDir' / 'junk.jpg').write_bytes(b'not a photo')
    return lib
