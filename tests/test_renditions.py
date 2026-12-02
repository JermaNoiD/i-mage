import io
import json
import os

import pytest
from PIL import Image

from conftest import SAMPLE_JPEG, make_hdr_jpeg, make_sdr_jpeg, mean_rgb
from i_mage import gainmap as gmod
from i_mage.renditions import RenditionStore, Settings, content_key, ladder, render_photo, tile_levels


def test_ladder_never_upscales():
    widths = (400, 800, 1600, 3200)
    assert ladder(11656, widths) == [400, 800, 1600, 3200]
    assert ladder(1000, widths) == [400, 800, 1000]
    assert ladder(800, widths) == [400, 800]
    assert ladder(300, widths) == [300]


def test_tile_levels():
    levels = tile_levels(11656, 8742, 512)
    top = levels[-1]
    assert top['width'] == 11656 and top['height'] == 8742 and top['cols'] == 23 and top['rows'] == 18
    assert levels[0]['width'] <= 512 and levels[0]['height'] <= 512 and levels[0]['cols'] == levels[0]['rows'] == 1
    assert [lv['level'] for lv in levels] == list(range(levels[0]['level'], top['level'] + 1))
    for a, b in zip(levels, levels[1:]):  # each level halves (rounding up)
        assert a['width'] == -(-b['width'] // 2) and a['height'] == -(-b['height'] // 2)
    assert tile_levels(300, 200, 512) == [{'level': 9, 'width': 300, 'height': 200, 'cols': 1, 'rows': 1}]


def _write(tmp_path, data, name='p.jpg'):
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


def test_render_photo_keeps_hdr_everywhere(tmp_path):
    src = _write(tmp_path, make_hdr_jpeg(2000, 1300, gm_ratio=0.5, gm_mode='L'))
    out = str(tmp_path / 'out')
    m = render_photo(src, out, Settings(widths=(400, 800, 1600), tile_size=512))
    assert m['hdr'] and m['width'] == 2000 and m['height'] == 1300 and m['gain_map_ratio'] == 0.5
    assert [w['width'] for w in m['widths']] == [400, 800, 1600]
    assert m['exif']['make'] == 'Hasselblad' and m['exif']['model'] == 'X2D II 100C'
    for w in m['widths']:
        data = open(os.path.join(out, w['file']), 'rb').read()
        r = gmod.parse(data)
        assert r.is_hdr, w
        size = Image.open(io.BytesIO(r.primary.data)).size
        gsize = Image.open(io.BytesIO(r.gainmap.data)).size
        assert size == (w['width'], w['height'])
        assert abs(gsize[0] / size[0] - 0.5) < 0.01  # gain-map ratio preserved
        assert not r.primary.find(gmod.EXIF_NS)  # nothing private published
    # Every tile exists, is HDR, and the tiles of each level cover it exactly.
    levels = m['tiles']['levels']
    for lv in levels:
        widths = []
        for col in range(lv['cols']):
            t = gmod.parse(open(os.path.join(out, 'tiles', str(lv['level']), f'{col}_0.jpg'), 'rb').read())
            assert t.is_hdr
            widths.append(Image.open(io.BytesIO(t.primary.data)).size[0])
        assert sum(widths) == lv['width']
    assert len(os.listdir(os.path.join(out, 'tiles', str(levels[-1]['level'])))) == levels[-1]['cols'] * levels[-1]['rows']
    assert json.load(open(os.path.join(out, 'manifest.json')))['pipeline'] == m['pipeline']


def test_tiles_stay_aligned_with_their_gain_map(tmp_path):
    src = _write(tmp_path, make_hdr_jpeg(2048, 1024))
    m = render_photo(src, str(tmp_path / 'o'), Settings(widths=(400,), tile_size=512))
    top = m['tiles']['levels'][-1]
    for col in range(top['cols']):
        t = gmod.parse(open(tmp_path / 'o' / 'tiles' / str(top['level']) / f'{col}_0.jpg', 'rb').read())
        base = Image.open(io.BytesIO(t.primary.data))
        gm = Image.open(io.BytesIO(t.gainmap.data))
        r, _g, b = mean_rgb(base, (0, 0, base.size[0], base.size[1]))
        assert (b > r) == (mean_rgb(gm, (0, 0, gm.size[0], gm.size[1]))[0] > 128), col


def test_portrait_orientation_is_baked_in(tmp_path):
    src = _write(tmp_path, make_hdr_jpeg(1200, 800, orientation=6))
    m = render_photo(src, str(tmp_path / 'o'), Settings(widths=(400,), tiles=False))
    assert (m['width'], m['height']) == (800, 1200) and m['tiles'] is None
    assert Image.open(tmp_path / 'o' / 'w400.jpg').size == (400, 600)


def test_sdr_source(tmp_path):
    src = _write(tmp_path, make_sdr_jpeg(1000, 700))
    m = render_photo(src, str(tmp_path / 'o'), Settings(widths=(400,), tile_size=512))
    assert not m['hdr'] and m['gain_map'] is None
    assert not gmod.parse(open(tmp_path / 'o' / 'w400.jpg', 'rb').read()).is_hdr


def test_store_renders_once_and_rebuilds_when_settings_change(tmp_path):
    src = _write(tmp_path, make_hdr_jpeg(900, 600))
    store = RenditionStore(str(tmp_path / 'data'), Settings(widths=(400,), tiles=False))
    key, _m, fresh = store.ensure(src)
    assert fresh and key == content_key(src)
    assert store.ensure(src)[2] is False
    assert store.ensure(src, force=True)[2] is True
    other = RenditionStore(str(tmp_path / 'data'), Settings(widths=(400, 800), tiles=False))
    assert other.ensure(src)[2] is True  # different settings -> rebuilt
    leftovers = [n for n in os.listdir(tmp_path / 'data' / 'renditions') if n.startswith('.render-')]
    assert leftovers == []


@pytest.mark.skipif(not os.path.exists(SAMPLE_JPEG), reason='real X2D II sample not present')
def test_real_x2d_sample(tmp_path):
    m = render_photo(SAMPLE_JPEG, str(tmp_path / 'o'), Settings(widths=(400, 1600), tile_size=2048))
    assert m['hdr'] and (m['width'], m['height']) == (11656, 8742)
    assert float(m['gain_map']['HDRCapacityMax']) > 3.9
    src = gmod.parse(open(SAMPLE_JPEG, 'rb').read())
    for name in ('w400.jpg', 'w1600.jpg', 'tiles/14/2_2.jpg'):
        r = gmod.parse(open(tmp_path / 'o' / name, 'rb').read())
        assert r.is_hdr, name
        assert r.gainmap.find(gmod.ISO_NS)[0].body == src.gainmap.find(gmod.ISO_NS)[0].body
        assert r.icc == src.icc
