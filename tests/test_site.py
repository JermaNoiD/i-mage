import hashlib
import io
import json
import os
import re
import threading

import pytest
from botocore.exceptions import ClientError

from conftest import make_hdr_jpeg
from i_mage import gainmap as gmod
from i_mage.cli import main
from i_mage.library import Library
from i_mage.publish import FolderTarget, PublishError, S3Target, make_plan, Existing
from i_mage.renditions import RenditionStore, Settings
from i_mage.site_builder import IMMUTABLE, MARKER, Obj, SiteBuilder, photo_text
from i_mage.site_config import SiteConfig, SiteConfigError

SETTINGS = Settings(widths=(400, 800), tile_size=256)


@pytest.fixture
def env(library, tmp_path, monkeypatch):
    config = tmp_path / 'config'
    (config / 'assets').mkdir(parents=True)
    monkeypatch.setenv('LIBRARY_DIR', str(library))
    monkeypatch.setenv('DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.setenv('CONFIG_DIR', str(config))
    monkeypatch.setenv('RENDITION_WIDTHS', '400,800')
    monkeypatch.setenv('TILE_SIZE', '256')
    for var in ('S3_ENDPOINT', 'S3_BUCKET', 'S3_KEY', 'S3_SECRET', 'S3_PREFIX', 'SHARE_PASSWORD', 'ADMIN_PASSWORD'):
        monkeypatch.delenv(var, raising=False)  # tests never talk to a real bucket, whatever the shell has set
    return {'library': library, 'config': config, 'data': tmp_path / 'data', 'site': tmp_path / 'data' / 'site'}


def read_tree(root):
    out = {}
    for dirpath, _d, files in os.walk(root):
        for f in files:
            full = os.path.join(dirpath, f)
            out[os.path.relpath(full, root)] = open(full, 'rb').read()
    return out


def page_data(html: str) -> dict:
    m = re.search(r'<script type="application/json" id="photo-data" data-root="([^"]*)">(.*?)</script>', html, re.S)
    return dict(json.loads(m.group(2)), root=m.group(1))


def test_home_cover_keeps_its_own_shape(env):
    """A vertical cover makes a tall card instead of being cropped to landscape."""
    (env['library'] / 'portfolio' / 'gallery.yaml').write_text('title: Portfolio\nvisibility: public\ncover: v.jpg\n')
    (env['library'] / 'portfolio' / 'v.jpg').write_bytes(make_hdr_jpeg(600, 900))
    assert main(['build', '--workers', '1']) == 0
    home = read_tree(env['site'])['index.html'].decode()
    assert '<span class="gallery-cover" style="--ar:0.6667">' in home


def test_build_publishes_only_public_galleries(env, capsys):
    assert main(['build', '--workers', '1']) == 0
    tree = read_tree(env['site'])
    assert 'index.html' in tree and 'portfolio/index.html' in tree and MARKER in tree
    assert not any(k.startswith('clients') for k in tree)
    # The private photo's renditions are not published, nor even rendered.
    private_key = RenditionStore(str(env['data']), SETTINGS).key_for(str(env['library'] / 'clients' / 'smith' / 'p1.jpg'))
    assert not any(private_key in k for k in tree)
    assert not os.path.exists(env['data'] / 'renditions' / private_key)
    blob = b'\n'.join(tree.values())
    for secret in (b'smith', b'p1.jpg', private_key.encode(), b'b_hdr.jpg', str(env['library']).encode()):
        assert secret not in blob, secret  # no private names, no source file names or paths
    assert not any(k.endswith('manifest.json') for k in tree)


def test_gallery_page_structure(env):
    assert main(['build', '--workers', '1']) == 0
    html = (env['site'] / 'portfolio' / 'index.html').read_text()
    data = page_data(html)
    assert data['root'] == '../'
    assert [p['id'] for p in data['photos']] == ['a-sdr', 'b-hdr']
    sdr, hdr = data['photos']
    assert (hdr['w'], hdr['h'], hdr['hdr'], hdr['ws']) == (1600, 1000, True, [400, 800])  # never above the configured max
    assert sdr['hdr'] is False and sdr['ws'] == [400, 800]
    assert hdr['tl']['s'] == 256 and hdr['tl']['lv'][-1][1:3] == [1600, 1000]
    assert ('Camera', 'Hasselblad X2D II 100C') in [tuple(x) for x in hdr['x']]
    # Every referenced file exists, relative to the page.
    for p in data['photos']:
        for w in p['ws']:
            assert (env['site'] / p['p'] / f'w{w}.jpg').exists()
        top = p['tl']['lv'][-1]
        assert len(os.listdir(env['site'] / p['p'] / 'tiles' / str(top[0]))) == top[3] * top[4]
    for ref in re.findall(r'(?:src|href|srcset)="([^"]+)"', html):
        for part in ref.split(', '):
            target = part.split(' ')[0]
            if target.startswith(('http', '#')) or target == '../':
                continue
            assert (env['site'] / 'portfolio' / target).resolve().exists(), target
    assert 'srcset="../r/' in html and 'loading="lazy"' not in html.split('class="tile"')[1]  # first tiles load eagerly
    home = (env['site'] / 'index.html').read_text()
    assert 'href="portfolio/"' in home and '2 photos' in home and 'Smith' not in home


def test_build_is_deterministic_and_incremental(env, capsys):
    assert main(['build', '--workers', '1']) == 0
    first = read_tree(env['site'])
    capsys.readouterr()
    assert main(['build', '--workers', '1']) == 0
    assert '0 to upload' in capsys.readouterr().out
    assert read_tree(env['site']) == first


def test_making_a_gallery_private_removes_it(env, capsys):
    assert main(['build', '--workers', '1']) == 0
    assert (env['site'] / 'portfolio' / 'index.html').exists()
    shares_before = {k: v for k, v in read_tree(env['site']).items() if k.startswith('shares/')}
    assert 'shares/.i-mage-shares' in shares_before
    (env['library'] / 'portfolio' / 'gallery.yaml').write_text('visibility: private\n')
    assert main(['build', '--workers', '1']) == 0
    tree = read_tree(env['site'])
    assert not any(k.startswith(('portfolio', 'r/')) for k in tree)
    assert {k: v for k, v in tree.items() if k.startswith('shares/')} == shares_before  # site prune skips shares/
    assert 'Nothing here yet' in tree['index.html'].decode()
    assert not (env['site'] / 'r').exists()  # empty folders cleaned up


def test_refuses_to_take_over_a_foreign_folder(env, capsys):
    env['site'].mkdir(parents=True)
    (env['site'] / 'precious.txt').write_text('not ours')
    assert main(['build', '--workers', '1']) == 2
    assert 'did not publish' in capsys.readouterr().err
    assert (env['site'] / 'precious.txt').exists()
    assert main(['build', '--workers', '1', '--adopt']) == 0
    assert not (env['site'] / 'precious.txt').exists()


def test_titles_and_captions_from_xmp_are_escaped(env):
    xmp = (gmod.XMP_NS + b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
           b'<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title><rdf:Alt><rdf:li xml:lang="x-default">'
           b'Loch &amp; &lt;/script&gt;&lt;img src=x onerror=alert(1)&gt;</rdf:li></rdf:Alt></dc:title><dc:description><rdf:Alt>'
           b'<rdf:li xml:lang="x-default">Misty morning</rdf:li></rdf:Alt></dc:description></rdf:Description></rdf:RDF></x:xmpmeta>')
    data = make_hdr_jpeg(900, 600)
    path = env['library'] / 'portfolio' / 'c_titled.jpg'
    path.write_bytes(data[:2] + gmod.Segment(0xE1, xmp).encode() + data[2:])
    assert photo_text(str(path)) == ('Loch & </script><img src=x onerror=alert(1)>', 'Misty morning')
    assert main(['build', '--workers', '1']) == 0
    html = (env['site'] / 'portfolio' / 'index.html').read_text()
    assert '</script><img' not in html and '<img src=x' not in html
    titled = [p for p in page_data(html)['photos'] if p['id'] == 'c-titled'][0]
    assert titled['t'].startswith('Loch & </script>') and titled['c'] == 'Misty morning'  # intact once parsed


def test_site_config_and_theme(env):
    (env['config'] / 'assets' / 'logo.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    (env['config'] / 'assets' / 'fonts').mkdir()
    (env['config'] / 'assets' / 'fonts' / 'Brand.woff2').write_bytes(b'wOF2fake')
    (env['config'] / 'themes' / 'mine').mkdir(parents=True)
    (env['config'] / 'themes' / 'mine' / 'theme.css').write_text(':root{--bg:#123456}')
    (env['config'] / 'custom.css').write_text('.site-title{color:hotpink}')
    (env['config'] / 'site.yaml').write_text(
        'title: Jermanoid\nbase_url: https://photos.example.com/\ntheme: mine\ncustom_css: custom.css\n'
        'fonts:\n  - {family: Brand, file: fonts/Brand.woff2, weight: 300}\n'
        'loading:\n  text: JERMANOID\n  subtext: photography\n  logo: logo.svg\n  font: Brand\n  background: "#111"\n'
        '  color: rgb(240, 240, 240)\n  hold: 2\n  once: always\n')
    assert main(['build', '--workers', '1']) == 0
    tree = read_tree(env['site'])
    css = [v.decode() for k, v in tree.items() if k.startswith('assets/site-')][0]
    assert '--bg:#123456' in css and 'hotpink' in css and 'font-family:"Brand"' in css and 'font-weight:300' in css
    font = [k for k in tree if k.endswith('-Brand.woff2')][0]
    assert f'url("u/{os.path.basename(font)}")' in css and tree[font] == b'wOF2fake'
    home = tree['index.html'].decode()
    assert 'class="has-intro" data-intro-once="always"' in home and 'JERMANOID' in home and 'data-hold="2.0"' in home
    assert '--intro-bg:#111;--intro-fg:rgb(240, 240, 240);--intro-font:Brand;' in home
    assert re.search(r'<img class="intro-logo" src="assets/u/[0-9a-f]{10}-logo.svg"', home)
    gallery = tree['portfolio/index.html'].decode()
    assert '<meta property="og:image" content="https://photos.example.com/r/' in gallery
    assert '<meta property="og:url" content="https://photos.example.com/portfolio/">' in gallery


def test_no_intro_without_content(env):
    (env['config'] / 'site.yaml').write_text('title: Plain\nloading:\n  hold: 1\n')
    assert main(['build', '--workers', '1']) == 0
    home = (env['site'] / 'index.html').read_text()
    assert 'has-intro' not in home and 'id="intro"' not in home
    (env['config'] / 'site.yaml').write_text('loading: false\n')
    assert SiteConfig.load(str(env['config'])).loading.enabled is False


@pytest.mark.parametrize('yaml_text, message', [
    ('titel: x\n', 'unknown setting'),
    ('loading:\n  background: "red;}body{display:none"\n', 'CSS colour'),
    ('loading:\n  font: "x;}</style>"\n', 'font name'),
    ('loading:\n  logo: ../../etc/passwd\n', 'inside assets'),
    ('loading:\n  logo: missing.svg\n', 'does not exist'),
    ('loading:\n  hold: 99\n', 'between 0 and 10'),
    ('loading:\n  once: forever\n', 'session or always'),
    ('loading:\n  colour: red\n', 'unknown setting'),
    ('theme: neon\n', 'not built in'),
    ('theme: ../x\n', 'not built in'),
    ('base_url: photos.example.com\n', 'base_url'),
    ('fonts:\n  - {family: X, file: fonts/none.woff2}\n', 'does not exist'),
    ('show_exif: maybe\n', 'true or false'),
    ('- just\n- a list\n', 'key: value'),
])
def test_site_config_validation(env, yaml_text, message):
    (env['config'] / 'site.yaml').write_text(yaml_text)
    with pytest.raises(SiteConfigError, match=message):
        SiteConfig.load(str(env['config']))


def test_show_exif_off(env):
    (env['config'] / 'site.yaml').write_text('show_exif: false\n')
    assert main(['build', '--workers', '1']) == 0
    assert all(p['x'] == [] for p in page_data((env['site'] / 'portfolio' / 'index.html').read_text())['photos'])


# ----- publish planning and S3 ------------------------------------------------------------------------

def _obj(key, data, immutable=True):
    return Obj(key, 'image/jpeg', IMMUTABLE if immutable else 'public, max-age=0, must-revalidate', data=data)


def test_plan():
    objects = {k: o for k, o in [('r/a/w400.jpg', _obj('r/a/w400.jpg', b'aaaa')), ('r/b/w400.jpg', _obj('r/b/w400.jpg', b'bb')),
                                 ('index.html', _obj('index.html', b'<new>', False)), ('p/index.html', _obj('p/index.html', b'<same>', False))]}
    existing = {'r/a/w400.jpg': Existing(4, 'whatever'), 'index.html': Existing(5, hashlib.md5(b'<old>').hexdigest()),
                'p/index.html': Existing(6, hashlib.md5(b'<same>').hexdigest()), 'r/gone/w400.jpg': Existing(1),
                'shares/x/data.bin': Existing(9)}
    plan = make_plan(objects, existing, prune=True)
    assert [o.key for o in plan.uploads] == ['r/b/w400.jpg', 'index.html']  # immutable first, pages last
    assert plan.unchanged == 2 and plan.deletes == ['r/gone/w400.jpg']
    assert make_plan(objects, existing, prune=False).deletes == []


class FakeS3:
    def __init__(self):
        self.objects, self.log, self.policy, self.buckets = {}, [], None, set()
        self.lock = threading.Lock()

    def get_paginator(self, _name):
        return self

    def paginate(self, Bucket, Prefix):
        keys = sorted(k for k in self.objects if k.startswith(Prefix))
        for i in range(0, max(1, len(keys)), 2):  # tiny pages: exercise pagination
            yield {'Contents': [{'Key': k, 'Size': len(self.objects[k]['Body']),
                                 'ETag': '"%s"' % hashlib.md5(self.objects[k]['Body']).hexdigest()} for k in keys[i:i + 2]]}

    def put_object(self, Bucket, Key, Body, **kw):
        data = Body.read() if hasattr(Body, 'read') else Body
        with self.lock:
            self.objects[Key] = dict(kw, Body=data)
            self.log.append(('put', Key))

    def delete_objects(self, Bucket, Delete):
        for o in Delete['Objects']:
            self.objects.pop(o['Key'], None)
            self.log.append(('delete', o['Key']))
        return {}

    def head_bucket(self, Bucket):
        if Bucket not in self.buckets:
            raise ClientError({'Error': {'Code': '404'}}, 'HeadBucket')

    def create_bucket(self, Bucket):
        self.buckets.add(Bucket)

    def get_bucket_policy(self, Bucket):
        if self.policy is None:
            raise ClientError({'Error': {'Code': 'NoSuchBucketPolicy'}}, 'GetBucketPolicy')
        return {'Policy': self.policy}

    def put_bucket_policy(self, Bucket, Policy):
        self.policy = Policy


def _site_objects(env):
    from i_mage.cli import _build, Config

    class A:
        workers = 1
    return _build(Config.from_env(), A())[0]


def test_s3_sync(env):
    fake = FakeS3()
    fake.objects['site/shares/abc/x.bin'] = {'Body': b'share'}
    fake.objects['other/thing'] = {'Body': b'outside the prefix'}
    target = S3Target('', '', 'photos', '', '', prefix='/site/', client=fake)
    objects = _site_objects(env)
    with pytest.raises(PublishError, match='did not publish'):
        fake.objects['site/stray.txt'] = {'Body': b'x'}
        target.sync(objects)
    del fake.objects['site/stray.txt']
    plan = target.sync(objects, workers=4)
    assert len(plan.uploads) == len(objects)
    puts = [k for op, k in fake.log if op == 'put']
    first_html = min(i for i, k in enumerate(puts) if k.endswith('.html'))
    assert all(not k.endswith('.html') for k in puts[:first_html]) and all(k.endswith('.html') for k in puts[first_html:])
    page = fake.objects['site/portfolio/index.html']
    assert page['ContentType'] == 'text/html; charset=utf-8' and 'must-revalidate' in page['CacheControl']
    assert any(k.startswith('site/r/') and v['CacheControl'] == IMMUTABLE and v['ContentType'] == 'image/jpeg'
               for k, v in fake.objects.items())
    fake.log.clear()
    assert target.sync(objects).uploads == [] and fake.log == []  # nothing changed, nothing sent
    (env['library'] / 'portfolio' / 'gallery.yaml').write_text('visibility: private\n')
    target.sync(_site_objects(env))
    assert not any(k.startswith(('site/portfolio', 'site/r/')) for k in fake.objects)
    assert fake.objects['site/shares/abc/x.bin']['Body'] == b'share' and 'other/thing' in fake.objects


def test_setup_bucket_policy(capsys):
    fake = FakeS3()
    fake.policy = json.dumps({'Statement': [
        {'Sid': 'Keep', 'Effect': 'Allow', 'Principal': {'AWS': ['arn:aws:iam:::user/me']}, 'Action': 's3:PutObject', 'Resource': '*'},
        {'Sid': 'OpenList', 'Effect': 'Allow', 'Principal': '*', 'Action': ['s3:ListBucket'], 'Resource': 'arn:aws:s3:::photos'},
        {'Sid': 'IMagePublicRead', 'Effect': 'Allow', 'Principal': '*', 'Action': 's3:GetObject', 'Resource': 'old'}]})
    S3Target('', '', 'photos', '', '', prefix='site', client=fake).setup(log=print)
    assert 'photos' in fake.buckets
    policy = json.loads(fake.policy)
    sids = [s['Sid'] for s in policy['Statement']]
    assert sids == ['Keep', 'OpenList', 'IMagePublicRead']
    ours = policy['Statement'][-1]
    assert ours['Action'] == ['s3:GetObject'] and ours['Resource'] == ['arn:aws:s3:::photos/site/*']
    assert 'lets anyone LIST' in capsys.readouterr().out


def test_publish_needs_s3_settings(env, capsys, monkeypatch):
    for name in ('S3_ENDPOINT', 'S3_BUCKET', 'S3_KEY', 'S3_SECRET'):
        monkeypatch.delenv(name, raising=False)
    assert main(['publish']) == 2
    assert 'S3_ENDPOINT, S3_BUCKET, S3_KEY, S3_SECRET' in capsys.readouterr().err
    monkeypatch.setenv('S3_ENDPOINT', 'http://rustfs:9000/bucket')
    assert main(['publish']) == 2
    assert 'no path' in capsys.readouterr().err


def test_serve_refuses_without_a_site(env, capsys):
    assert main(['serve', '--dir', str(env['site'])]) == 2
    assert 'run build first' in capsys.readouterr().err
