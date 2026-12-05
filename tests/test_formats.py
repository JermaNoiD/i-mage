"""Formats beyond JPEG: HEIC, AVIF, PNG, WebP, TIFF in, ordinary JPEG renditions out. JPEG stays the HDR path."""
import io
import json
import os
import re

import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from conftest import icc_bytes, make_hdr_jpeg
from i_mage import formats
from i_mage import gainmap as gmod
from i_mage import sharecrypto as sc
from i_mage.cli import main
from i_mage.library import Library
from i_mage.renditions import Settings, exif_summary, render_photo
from i_mage.site_builder import photo_text
from test_admin import Api, setup_account  # noqa: F401
from test_site import env, read_tree  # noqa: F401

XMP = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
       '<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title><rdf:Alt><rdf:li xml:lang="x-default">'
       'Loch at dusk</rdf:li></rdf:Alt></dc:title></rdf:Description></rdf:RDF></x:xmpmeta>')


ICC = icc_bytes()  # made once: the profile embeds its creation time


def exif(orientation=1, taken='2026:06:14 19:30:00') -> Image.Exif:
    e = Image.Exif()
    e[0x0112] = orientation
    e[0x010F] = 'Apple'
    e[0x0110] = 'iPhone 17 Pro'
    e.get_ifd(0x8769)[0x9003] = taken  # DateTimeOriginal
    return e


def picture(w=900, h=600, mode='RGB'):
    img = Image.new(mode, (w, h), (200, 30, 30) if mode == 'RGB' else (200, 30, 30, 255))
    img.paste((30, 30, 200) if mode == 'RGB' else (30, 30, 200, 255), (w // 2, 0, w, h))
    return img


def encode(fmt: str, img=None, **kw) -> bytes:
    img = img or picture()
    buf = io.BytesIO()
    img.save(buf, fmt, **kw)
    return buf.getvalue()


def heic(**kw) -> bytes:
    return encode('HEIF', quality=80, **kw)


SAMPLES = {
    'a.heic': lambda: heic(exif=exif().tobytes(), icc_profile=ICC),
    'b.avif': lambda: encode('AVIF', quality=70, exif=exif().tobytes(), icc_profile=ICC),
    'c.png': lambda: encode('PNG', icc_profile=ICC),
    'd.webp': lambda: encode('WEBP', quality=85, exif=exif().tobytes(), icc_profile=ICC),
    'e.tif': lambda: encode('TIFF', compression='tiff_lzw', icc_profile=ICC),
}


# ----- recognising formats --------------------------------------------------------------------------

@pytest.mark.parametrize('name', sorted(SAMPLES))
def test_sniff_matches_extension(name):
    data = SAMPLES[name]()
    assert formats.check(name, data[:4096]) == formats.family_of(name)


def test_check_refuses_raws_renames_and_unknowns():
    png = SAMPLES['c.png']()
    with pytest.raises(ValueError, match='not a JPEG file .*PNG'):
        formats.check('photo.jpg', png[:4096])
    for raw in ('Scotland_0213.3FR', 'IMG_1.CR3', 'x.dng', 'x.nef', 'x.gif'):
        with pytest.raises(ValueError, match='raw files are not supported'):
            formats.check(raw, b'II*\0' + b'\0' * 100)
    with pytest.raises(ValueError, match='unknown or raw'):
        formats.check('x.tif', b'\0' * 64)
    cr3_head = b'\0\0\0\x18ftypcrx \0\0\0\x01crx isom'  # Canon raw is ISO-BMFF too: must not pass as HEIF
    with pytest.raises(ValueError):
        formats.check('x.heic', cr3_head)
    assert formats.sniff(b'\0\0\0\x1cftypmif1\0\0\0\0mif1heic' + b'\0' * 8) == 'heif'
    assert formats.sniff(b'\0\0\0\x1cftypavif\0\0\0\0avifmif1' + b'\0' * 8) == 'avif'
    assert formats.mime_of('a.HEIC') == 'image/heic' and formats.mime_of('x.bin') == 'application/octet-stream'


# ----- rendering ------------------------------------------------------------------------------------

@pytest.mark.parametrize('name', sorted(SAMPLES))
def test_other_formats_render_to_sdr_jpeg_renditions(tmp_path, name):
    src = tmp_path / name
    src.write_bytes(SAMPLES[name]())
    m = render_photo(str(src), str(tmp_path / 'out'), Settings(widths=(400, 1600), tile_size=256))
    assert (m['width'], m['height'], m['hdr'], m['gain_map']) == (900, 600, False, None)
    assert [w['width'] for w in m['widths']] == [400, 900]
    w = (tmp_path / 'out' / 'w400.jpg').read_bytes()
    parsed = gmod.parse(w)
    assert not parsed.is_hdr and parsed.icc == ICC  # colour profile kept, no gain map invented
    img = Image.open(io.BytesIO(w))
    assert img.format == 'JPEG' and img.size == (400, 267)
    r, _g, b = img.convert('RGB').getpixel((50, 130))
    assert r > 150 and b < 80  # left half red: decoded, not garbage
    assert (tmp_path / 'out' / 'tiles').is_dir()
    assert b'Exif' not in w[:2000]  # renditions never carry EXIF
    if name != 'c.png' and name != 'e.tif':
        assert m['exif'].get('model') == 'iPhone 17 Pro' and m['exif'].get('taken') == '2026:06:14 19:30:00'


def test_orientation_is_applied(tmp_path):
    src = tmp_path / 'rot.heic'
    src.write_bytes(heic(exif=exif(orientation=6).tobytes()))
    m = render_photo(str(src), str(tmp_path / 'o'), Settings(widths=(400,), tiles=False))
    assert (m['width'], m['height']) == (600, 900)


def test_alpha_and_16_bit(tmp_path):
    rgba = picture(mode='RGBA')
    rgba.paste((0, 0, 0, 0), (0, 0, 100, 100))
    (tmp_path / 'a.png').write_bytes(encode('PNG', rgba))
    render_photo(str(tmp_path / 'a.png'), str(tmp_path / 'o1'), Settings(widths=(400, 1600), tiles=False))
    img = Image.open(tmp_path / 'o1' / 'w900.jpg').convert('RGB')
    assert all(c > 240 for c in img.getpixel((20, 20)))  # transparency -> white
    grey = Image.new('I;16', (300, 200), 40000)
    (tmp_path / 'g.tif').write_bytes(encode('TIFF', grey))
    render_photo(str(tmp_path / 'g.tif'), str(tmp_path / 'o2'), Settings(widths=(400, 1600), tiles=False))
    v = Image.open(tmp_path / 'o2' / 'w300.jpg').convert('L').getpixel((150, 100))
    assert abs(v - 40000 / 257) < 4


def test_jpeg_keeps_its_gain_map(tmp_path):
    (tmp_path / 'h.jpg').write_bytes(make_hdr_jpeg(1200, 800))
    m = render_photo(str(tmp_path / 'h.jpg'), str(tmp_path / 'o'), Settings(widths=(400,), tiles=False))
    assert m['hdr'] and gmod.parse((tmp_path / 'o' / 'w400.jpg').read_bytes()).is_hdr


def test_titles_and_capture_time_from_other_formats(tmp_path):
    info = PngInfo()
    info.add_itxt('XML:com.adobe.xmp', XMP)
    (tmp_path / 't.png').write_bytes(encode('PNG', pnginfo=info))
    assert photo_text(str(tmp_path / 't.png')) == ('Loch at dusk', '')
    (tmp_path / 't.webp').write_bytes(encode('WEBP', xmp=XMP.encode()))
    assert photo_text(str(tmp_path / 't.webp'))[0] == 'Loch at dusk'
    (tmp_path / 't.tif').write_bytes(encode('TIFF', tiffinfo={700: XMP.encode()}))
    assert photo_text(str(tmp_path / 't.tif'))[0] == 'Loch at dusk'
    assert exif_summary(heic(exif=exif(taken='2025:01:02 03:04:05').tobytes()))['taken'] == '2025:01:02 03:04:05'


# ----- library, site and shares ---------------------------------------------------------------------

def _mixed_gallery(library):
    g = library / 'mixed'
    g.mkdir()
    (g / 'gallery.yaml').write_text('title: Mixed\nvisibility: public\nsort: taken\n')
    (g / 'phone.heic').write_bytes(heic(exif=exif(taken='2026:01:01 10:00:00').tobytes()))
    (g / 'web.avif').write_bytes(SAMPLES['b.avif']())  # taken 2026:06:14
    (g / 'scan.tif').write_bytes(SAMPLES['e.tif']())  # no date: last
    (g / 'hdr.jpg').write_bytes(make_hdr_jpeg(800, 600))  # no date: last (by name)
    (g / 'raw.3FR').write_bytes(b'II*\0raw')  # ignored
    return g


def test_library_and_public_site_with_mixed_formats(env, capsys):
    _mixed_gallery(env['library'])
    gal = Library(str(env['library'])).gallery('mixed')
    assert [p.name for p in gal.photos] == ['phone.heic', 'web.avif', 'hdr.jpg', 'scan.tif']
    assert main(['build']) == 0
    tree = read_tree(env['site'])
    page = tree['mixed/index.html'].decode()
    data = json.loads(re.search(r'id="photo-data"[^>]*>(.*?)</script>', page, re.S).group(1))
    assert [p['id'] for p in data['photos']] == ['phone', 'web', 'hdr', 'scan']
    assert [p['hdr'] for p in data['photos']] == [False, False, True, False]
    published = [k for k in tree if k.startswith('r/')]
    assert published and all(k.endswith('.jpg') for k in published)
    assert not any(k.endswith(('.heic', '.avif', '.tif')) for k in tree)  # originals never go public


def test_share_offers_originals_in_their_own_format(env, capsys):
    g = env['library'] / 'clients' / 'smith'
    original = SAMPLES['a.heic']()
    (g / 'p2.heic').write_bytes(original)
    assert main(['share', 'create', 'clients/smith', '--downloads', 'yes']) == 0
    link = re.search(r'Link: (\S+)', capsys.readouterr().out).group(1)
    share_id = re.search(r'/shares/([\w-]+)/#k=', link).group(1)
    assert main(['build']) == 0
    tree = read_tree(env['site'] / 'shares')
    meta = json.loads(tree[f'{share_id}/meta.json'])
    keys = sc.ShareKeys(sc.unwrap(meta, share_id, sc.unb64u(link.split('#k=')[1]), None))
    index = json.loads(keys.decrypt('index', tree[f'{share_id}/index.bin']))
    o = {p['o']['n']: p['o'] for p in index['photos']}
    assert o['p2.heic']['m'] == 'image/heic' and o['p1.jpg']['m'] == 'image/jpeg'
    k, n = o['p2.heic']['k'], o['p2.heic']['c']
    logical = ['o/%s/%d' % (k, i) for i in range(n)]
    got = b''.join(keys.decrypt(lg, tree['%s/o/%s.bin' % (share_id, keys.name(lg))]) for lg in logical)
    assert got == original  # byte for byte, still HEIC


# ----- admin ----------------------------------------------------------------------------------------

def test_admin_upload_of_other_formats(api, services, cfg):
    batch = api.post('/api/inbox/batches', {})['batch']
    for name in sorted(SAMPLES):
        assert api.upload(name.upper().replace('.', '_x.'), SAMPLES[name](), batch)['status'] == 'added'
    assert 'is not a JPEG file' in api.upload('fake.jpg', SAMPLES['c.png'](), batch, status=400)['error']
    assert 'raw files are not supported' in api.upload('A.3FR', b'II*\0' + b'\0' * 64, batch, status=400)['error']
    inbox = api.get('/api/inbox')
    assert inbox['formats']['labels'].startswith('JPEG, HEIC')
    assert '.heic' in inbox['formats']['extensions']
    names = sorted(p['name'] for p in inbox['batches'][0]['photos'])
    assert names == ['A_x.heic', 'B_x.avif', 'C_x.png', 'D_x.webp', 'E_x.tif']
    services.previews.drain()
    for p in api.get('/api/inbox')['batches'][0]['photos']:
        assert p['ready'] and not p['hdr'] and (p['w'], p['h']) == (900, 600), p
        r = api.c.get(f'/media/p/{p["key"]}/w400.jpg')
        assert r.status_code == 200 and Image.open(io.BytesIO(r.data)).format == 'JPEG'
    page = api.c.get('/inbox').data.decode()
    assert 'accept=".jpg,.jpeg,.heic' in page


def test_date_grouping_reads_heic_capture_time(api, services):
    services.settings.update({'inbox.grouping': 'date'})
    r = api.upload('IMG_0001.HEIC', heic(exif=exif(taken='2026:06:14 19:30:00').tobytes()))
    assert r['batch'] == '2026-06-14'


def test_ingest_takes_other_formats_and_leaves_raws(services, cfg):
    ing = cfg.ingest_dir
    (open(os.path.join(ing, 'phone.heic'), 'wb')).write(SAMPLES['a.heic']())
    (open(os.path.join(ing, 'cam.CR3'), 'wb')).write(b'\0\0\0\x18ftypcrx ')
    for n in ('phone.heic', 'cam.CR3'):
        os.utime(os.path.join(ing, n), (1, 1))
    services.ws.ingest_once()
    r = services.ws.ingest_once()
    assert r['added'] == 1 and r['skipped'] == 1
    assert sorted(os.listdir(ing)) == ['cam.CR3']


# fixtures shared with test_admin
from test_admin import api, app, cfg, services  # noqa: E402,F401,F811
