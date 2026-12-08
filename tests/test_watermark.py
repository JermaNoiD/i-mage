"""Watermarks: the pattern, per-gallery marked renditions (site, zoom tiles, shares), settings and the admin."""
import io
import json
import os

import pytest
from PIL import Image, ImageChops, ImageDraw

from conftest import make_hdr_jpeg
from i_mage import gainmap as gmod
from i_mage.cli import main
from i_mage.renditions import RenditionStore
from i_mage.site_config import SiteConfig, SiteConfigError
from i_mage.watermark import Watermark, WatermarkError, check_logo, logo_mask
from test_admin import Api, api, app, cfg, csrf, services, setup_account  # noqa: F401
from test_shares import create, obj, unlock
from test_site import env, read_tree  # noqa: F401


def png_logo(path, transparent=True):
    """A ring + bar logo: transparent PNG (shape in alpha) or dark-on-white opaque."""
    img = Image.new('RGBA' if transparent else 'RGB', (200, 80), (0, 0, 0, 0) if transparent else 'white')
    d = ImageDraw.Draw(img)
    d.ellipse((5, 5, 75, 75), outline=(20, 20, 20, 255), width=10)
    d.rectangle((95, 30, 195, 50), fill=(20, 20, 20, 255))
    img.save(path, 'PNG')
    return str(path)


def decode(data: bytes) -> Image.Image:
    return Image.open(io.BytesIO(gmod.parse(data).primary.data)).convert('RGB')


# ----- the pattern ------------------------------------------------------------------------------------

def test_pattern_is_faint_tiled_and_deterministic(tmp_path):
    logo = png_logo(tmp_path / 'logo.png')
    wm = Watermark(logo, color='white', opacity=20, size=20)
    a = wm.apply(Image.new('RGB', (1200, 800), (60, 60, 60)))
    b = wm.apply(Image.new('RGB', (1200, 800), (60, 60, 60)))
    assert ImageChops.difference(a, b).getbbox() is None  # same input, same output
    diff = ImageChops.difference(a, Image.new('RGB', a.size, (60, 60, 60))).convert('L')
    assert diff.getextrema()[1] <= round((255 - 60) * 0.2) + 2  # faint: never more than the opacity allows
    # repeats across the whole frame: marked pixels in every quarter
    for box in ((0, 0, 600, 400), (600, 0, 1200, 400), (0, 400, 600, 800), (600, 400, 1200, 800)):
        assert diff.crop(box).getbbox(), box


def test_auto_colour_contrasts_with_the_photo(tmp_path):
    wm = Watermark(png_logo(tmp_path / 'logo.png'), color='auto', opacity=30)
    bright = wm.apply(Image.new('RGB', (800, 800), (235, 235, 235)))
    dark = wm.apply(Image.new('RGB', (800, 800), (20, 20, 20)))
    assert bright.convert('L').getextrema()[0] < 235  # black stamps on a bright photo
    assert dark.convert('L').getextrema()[1] > 20  # white stamps on a dark one


def test_opaque_logo_uses_its_dark_shape(tmp_path):
    mask = logo_mask(png_logo(tmp_path / 'flat.png', transparent=False))
    assert mask.getextrema()[0] == 0 and mask.getextrema()[1] >= 250
    assert mask.getpixel((35, 35)) < 50  # inside the ring: white background, not part of the mark
    assert mask.getpixel((120, 30)) > 200  # the dark bar is the mark


def test_svg_and_empty_logos_are_refused(tmp_path):
    (tmp_path / 'logo.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    with pytest.raises(WatermarkError, match='PNG or WebP'):
        check_logo(str(tmp_path / 'logo.svg'))
    Image.new('RGBA', (20, 20), (0, 0, 0, 0)).save(tmp_path / 'empty.png')
    with pytest.raises(WatermarkError, match='empty'):
        check_logo(str(tmp_path / 'empty.png'))


# ----- builds -----------------------------------------------------------------------------------------

def watermark_on(env, gallery='portfolio', **settings):
    png_logo(env['config'] / 'assets' / 'logo.png')
    lines = ['watermark:', '  image: logo.png'] + [f'  {k}: {v}' for k, v in settings.items()]
    (env['config'] / 'site.yaml').write_text('\n'.join(lines) + '\n')
    path = env['library'] / gallery / 'gallery.yaml'
    text = path.read_text() if path.exists() else ''
    path.write_text(text + 'watermark: true\n')


def test_watermarked_gallery_gets_its_own_marked_renditions(env):
    assert main(['build', '--workers', '1']) == 0
    plain = read_tree(env['site'])
    watermark_on(env, opacity=30)
    assert main(['build', '--workers', '1']) == 0
    tree = read_tree(env['site'])
    data = json.loads(__import__('re').search(r'id="photo-data"[^>]*>(.*?)</script>',
                                              tree['portfolio/index.html'].decode(), 2).group(1))
    for p in data['photos']:
        assert '-wm' in p['p']  # r/<key>-wm<fingerprint>-<pipeline>/
        marked = decode(tree[p['p'] + 'w400.jpg'])
        twin = [k for k in plain if k.endswith('/w400.jpg') and k.split('/')[1].split('-')[0] == p['p'].split('/')[1].split('-')[0]][0]
        assert ImageChops.difference(marked, decode(plain[twin])).getbbox()  # the pixels really changed
        assert gmod.parse(tree[p['p'] + 'w400.jpg']).is_hdr == p['hdr']  # gain map kept
        tiles = [k for k in tree if k.startswith(p['p'] + 'tiles/')]
        assert tiles  # zoom tiles come from the marked image too
    # the plain renditions are still cached (the admin and unmarked galleries use them)
    store = RenditionStore(str(env['data']), None)
    folders = os.listdir(store.root)
    assert any('-wm' in f for f in folders) and any('-wm' not in f for f in folders)


def test_changing_the_watermark_renders_a_new_variant(env):
    watermark_on(env, opacity=20)
    assert main(['build', '--workers', '1']) == 0
    first = {k.split('/')[1] for k in read_tree(env['site']) if k.startswith('r/')}
    (env['config'] / 'site.yaml').write_text('watermark:\n  image: logo.png\n  opacity: 35\n')
    assert main(['build', '--workers', '1']) == 0
    second = {k.split('/')[1] for k in read_tree(env['site']) if k.startswith('r/')}
    assert first.isdisjoint(second)  # new folders, so caches and browsers never mix old and new


def test_watermark_on_without_a_logo_stops_the_build(env, capsys):
    path = env['library'] / 'portfolio' / 'gallery.yaml'
    path.write_text(path.read_text() + 'watermark: true\n')
    assert main(['build', '--workers', '1']) == 2  # configuration error
    out = capsys.readouterr()
    assert 'no logo' in out.out + out.err


def test_shares_of_a_watermarked_gallery_are_marked_but_originals_are_not(env, capsys):
    watermark_on(env, gallery='clients/smith')
    share_id, link = create(env, capsys, '--downloads', 'yes')
    assert main(['build', '--workers', '1']) == 0
    keys, index, tree = unlock(env, share_id, link)
    p = index['photos'][0]
    assert '-wm' in p['ck']
    w = p['ws'][0]
    marked = decode(obj(keys, tree, share_id, f'w/{p["ck"]}/{w}'))
    assert marked.size[0] == w
    original = b''.join(obj(keys, tree, share_id, 'o/%s/%d' % (p['o']['k'], i)) for i in range(p['o']['c']))
    assert original == (env['library'] / 'clients' / 'smith' / 'p1.jpg').read_bytes()


# ----- settings ---------------------------------------------------------------------------------------

@pytest.mark.parametrize('yaml_text, message', [
    ('watermark:\n  color: red\n', 'watermark.color must be auto, white or black'),
    ('watermark:\n  opacity: 90\n', 'watermark.opacity must be between 2 and 60'),
    ('watermark:\n  size: big\n', 'watermark.size must be a whole number'),
    ('watermark:\n  image: logo.svg\n', 'not SVG'),
    ('watermark:\n  blur: 3\n', 'unknown setting'),
])
def test_bad_watermark_settings(tmp_path, yaml_text, message):
    (tmp_path / 'assets').mkdir()
    (tmp_path / 'assets' / 'logo.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    (tmp_path / 'site.yaml').write_text(yaml_text)
    with pytest.raises(SiteConfigError, match=message):
        SiteConfig.load(str(tmp_path))


def test_watermark_falls_back_to_the_loading_logo(tmp_path):
    (tmp_path / 'assets').mkdir()
    png_logo(tmp_path / 'assets' / 'brand.png')
    (tmp_path / 'site.yaml').write_text('loading:\n  logo: brand.png\n')
    spec = SiteConfig.load(str(tmp_path)).watermark_spec()
    assert spec.logo.endswith('brand.png') and (spec.color, spec.opacity, spec.size) == ('auto', 15, 20)


# ----- admin ------------------------------------------------------------------------------------------

def test_admin_gallery_switch_and_site_sample(api, cfg, services):
    lib = cfg.library_dir
    os.makedirs(os.path.join(lib, 'portfolio'), exist_ok=True)
    with open(os.path.join(lib, 'portfolio', 'a.jpg'), 'wb') as f:
        f.write(make_hdr_jpeg(900, 600))
    r = api.send('PATCH', '/api/gallery?rel=portfolio', {'settings': {'watermark': True}})
    assert r['settings']['watermark'] is True
    assert 'watermark: true' in open(os.path.join(lib, 'portfolio', 'gallery.yaml')).read()
    # no logo yet: the sample explains why
    r = api.c.get('/api/site/watermark-sample')
    assert r.status_code == 400 and 'no logo' in r.get_json()['error']
    os.makedirs(os.path.join(cfg.config_dir, 'assets'), exist_ok=True)
    png_logo(os.path.join(cfg.config_dir, 'assets', 'logo.png'))
    v = api.get('/api/site')['version']
    st = api.send('PATCH', '/api/site', {'version': v, 'values': {'watermark.image': 'logo.png', 'watermark.opacity': 25}})
    assert st['values']['watermark.opacity'] == 25 and 'site-watermark' in [s['id'] for s in st['schema']]
    api.get('/api/gallery?rel=portfolio')  # queues the preview render
    services.previews.drain()
    r = api.c.get('/api/site/watermark-sample')
    assert r.status_code == 200 and r.mimetype == 'image/jpeg'
    assert Image.open(io.BytesIO(r.data)).size[0] == 900
