import io
import re
import struct

import pytest
from PIL import Image

from conftest import (GM_XMP, ISO_PARAMS, make_camera_style_jpeg, make_hdr_jpeg, make_sdr_jpeg, mean_rgb)
from i_mage import gainmap as gmod


def _mpf_targets(data: bytes) -> list[tuple[int, int]]:
    src_segs, pos = gmod._app_segments(data)
    for seg, p in zip(src_segs, pos):
        if seg.body.startswith(gmod.MPF_NS):
            return gmod._mpf_images(seg, p + 4 + len(gmod.MPF_NS))
    return []


def test_parse_synthetic_hdr():
    src = gmod.parse(make_hdr_jpeg())
    assert src.is_hdr
    assert src.params()['HDRCapacityMax'] == '3' and src.params()['GainMapMax'] == [3.0]
    assert src.icc and src.orientation == 1
    assert Image.open(io.BytesIO(src.gainmap.data)).size == (1200, 800)


def test_rebuild_keeps_metadata_and_fixes_offsets():
    data = make_hdr_jpeg()
    dec = gmod.Decoded(data)
    out = dec.render(dec.base.resize((300, 200)), dec.gm.resize((300, 200)))
    new = gmod.parse(out)
    assert new.is_hdr
    # Gain-map parameters copied byte for byte.
    assert new.gainmap.find(gmod.XMP_NS)[0].body == GM_XMP
    assert new.gainmap.find(gmod.ISO_NS)[0].body == ISO_PARAMS
    # Container length and MPF offsets point exactly at the new gain map.
    length = int(re.search(r'Item:Semantic="GainMap"[^>]*Item:Length="(\d+)"', new.primary.xmp).group(1))
    assert length == len(new.gainmap.data) and out.endswith(new.gainmap.data)
    (p0, s0), (p1, s1) = _mpf_targets(out)
    assert p0 == 0 and s0 == len(out) - length and p1 == s0 and out[p1:p1 + 2] == gmod.SOI and s1 == length
    # The primary keeps its colour profile; no EXIF in renditions.
    assert new.icc == gmod.parse(data).icc
    assert not new.primary.find(gmod.EXIF_NS)


def test_sdr_jpeg_stays_sdr():
    data = make_sdr_jpeg()
    src = gmod.parse(data)
    assert not src.is_hdr and src.icc
    dec = gmod.Decoded(data)
    out = gmod.parse(dec.render(dec.base.resize((300, 200)), None))
    assert not out.is_hdr and out.icc == src.icc and not out.primary.find(gmod.MPF_NS)


def test_iso_only_source_gets_a_container_for_chrome():
    data = make_hdr_jpeg(xmp=False)
    src = gmod.parse(data)
    assert src.is_hdr  # found via MPF + ISO payload
    dec = gmod.Decoded(data)
    out = dec.render(dec.base.resize((300, 200)), dec.gm.resize((300, 200)))
    new = gmod.parse(out)
    length = int(re.search(r'Item:Length="(\d+)"', new.primary.xmp).group(1))
    assert new.is_hdr and length == len(new.gainmap.data)
    assert new.gainmap.find(gmod.ISO_NS)[0].body == ISO_PARAMS


def test_camera_style_file_finds_gain_map_by_metadata():
    data = make_camera_style_jpeg()
    src = gmod.parse(data)
    assert src.is_hdr
    assert src.gainmap.find(gmod.ISO_NS)[0].body == ISO_PARAMS
    # The primary is cut before the extra images.
    assert Image.open(io.BytesIO(src.primary.data)).size == (1200, 800)
    assert len(src.primary.data) < len(data) - len(src.gainmap.data)


@pytest.mark.parametrize('orientation, displayed', [(1, (1200, 800)), (6, (800, 1200)), (3, (1200, 800)), (8, (800, 1200))])
def test_orientation_applies_to_base_and_gain_map_together(orientation, displayed):
    dec = gmod.Decoded(make_hdr_jpeg(1200, 800, orientation=orientation))
    assert dec.size == displayed and dec.gm.size == displayed
    # Wherever the base is blue, the gain map must be bright (they stay aligned after rotation).
    w, h = dec.size
    for box in [(0, 0, w // 4, h // 4), (w * 3 // 4, h * 3 // 4, w, h)]:
        r, _g, b = mean_rgb(dec.base, box)
        gm_level = mean_rgb(dec.gm, box)[0]
        assert (b > r) == (gm_level > 128), (orientation, box)


def test_garbage_is_rejected():
    with pytest.raises(gmod.GainMapError):
        gmod.parse(b'not a jpeg')
    broken = bytearray(make_hdr_jpeg())
    # Corrupt the gain map's SOI: parse falls back to SDR instead of crashing.
    p1 = _mpf_targets(bytes(broken))[1][0]
    broken[p1:p1 + 2] = b'\0\0'
    assert not gmod.parse(bytes(broken)).is_hdr


def test_mpf_segment_is_fixed_size():
    assert len(gmod._mpf_segment(0, 0, 0).encode()) == len(gmod._mpf_segment(2 ** 31, 2 ** 31, 2 ** 31).encode())
    assert struct.unpack('>H', gmod._mpf_segment(1, 2, 3).encode()[2:4])[0] == 2 + len(gmod._mpf_segment(1, 2, 3).body)
