import json
import os
import re
import stat
from datetime import datetime, timedelta, timezone

import pytest

from i_mage import gainmap as gmod
from i_mage import sharecrypto as sc
from i_mage.cli import main
from i_mage.shares import ShareError, ShareStore, parse_expiry
from test_site import FakeS3, read_tree  # noqa: F401  (fixtures/helpers)
from test_site import env  # noqa: F401


def create(env, capsys, *extra) -> tuple[str, str]:
    assert main(['share', 'create', 'clients/smith', *extra]) == 0
    out = capsys.readouterr().out
    link = re.search(r'Link: (\S+)', out).group(1)
    share_id = re.search(r'/shares/([\w-]+)/#k=', link).group(1)
    return share_id, link


def obj(keys, tree, share_id, logical) -> bytes:
    return keys.decrypt(logical, tree[share_id + '/o/' + keys.name(logical) + '.bin'])


def original_parts(keys, tree, share_id, o) -> list:
    return [obj(keys, tree, share_id, 'o/%s/%d' % (o['k'], i)) for i in range(o['c'])]


def unlock(env, share_id, link, password=None) -> tuple[sc.ShareKeys, dict, dict]:
    tree = read_tree(env['site'] / 'shares')
    meta = json.loads(tree[f'{share_id}/meta.json'])
    content = sc.unwrap(meta, share_id, sc.unb64u(link.split('#k=')[1]), password)
    keys = sc.ShareKeys(content)
    index = json.loads(keys.decrypt('index', tree[f'{share_id}/index.bin']))
    return keys, index, tree


def test_share_is_encrypted_end_to_end(env, capsys):
    (env['library'] / 'clients' / 'smith' / 'gallery.yaml').write_text('title: Smith Wedding\ndescription: June 2026\n')
    (env['config'] / 'site.yaml').write_text('title: Jermanoid\nbase_url: https://photos.example.com\n')
    share_id, link = create(env, capsys)
    assert link.startswith(f'https://photos.example.com/shares/{share_id}/#k=')
    assert main(['build', '--workers', '1']) == 0
    keys, index, tree = unlock(env, share_id, link)
    mine = {k: v for k, v in tree.items() if k.startswith(share_id)}
    assert set(k.split('/')[1] for k in mine) == {'index.html', 'meta.json', 'index.bin', 'o'}

    # Nothing readable leaks: names, titles, EXIF, file names, original bytes, JPEG data.
    original = (env['library'] / 'clients' / 'smith' / 'p1.jpg').read_bytes()
    blob = b'\n'.join(tree.values())
    for secret in (b'Smith', b'smith', b'Wedding', b'June 2026', b'p1.jpg', b'Hasselblad', b'X2D',
                   original[1000:1032], original[-64:]):
        assert secret not in blob, secret
    for key, data in mine.items():
        if '/o/' in key:
            assert not data.startswith(b'\xff\xd8'), key  # not a JPEG
            assert re.fullmatch(rf'{share_id}/o/[0-9a-f]{{32}}\.bin', key)
    page = tree[f'{share_id}/index.html'].decode()
    assert 'noindex' in page and 'no-referrer' in page and 'Shared photos' in page

    # ...but everything decrypts: title, HDR renditions and tiles, and the original byte for byte.
    assert index['title'] == 'Smith Wedding' and index['description'] == 'June 2026' and index['downloads'] is True
    (photo,) = index['photos']
    assert photo['hdr'] and ('Camera', 'Hasselblad X2D II 100C') in [tuple(x) for x in photo['x']]
    for w in photo['ws']:
        logical = f'w/{photo["ck"]}/{w}'
        jpeg = obj(keys, tree, share_id, logical)
        assert gmod.parse(jpeg).is_hdr
    top = photo['tl']['lv'][-1]
    tiles = [k for k in mine if '/o/' in k]
    assert len(tiles) == len(photo['ws']) + sum(lv[3] * lv[4] for lv in photo['tl']['lv']) + photo['o']['c']
    logical = f't/{photo["ck"]}/{top[0]}/0_0'
    assert gmod.parse(obj(keys, tree, share_id, logical)).is_hdr
    o = photo['o']
    assert (o['n'], o['s']) == ('p1.jpg', len(original))
    parts = original_parts(keys, tree, share_id, o)
    assert b''.join(parts) == original

    # The private gallery is still not on the public site.
    assert not any(k.startswith('clients') for k in read_tree(env['site']))


def test_original_chunks(env, capsys, monkeypatch):
    import i_mage.shares as shares_mod
    monkeypatch.setattr(shares_mod, 'CHUNK', 4000)
    share_id, link = create(env, capsys)
    assert main(['build', '--workers', '1']) == 0
    keys, index, tree = unlock(env, share_id, link)
    o = index['photos'][0]['o']
    original = (env['library'] / 'clients' / 'smith' / 'p1.jpg').read_bytes()
    assert o['c'] == -(-len(original) // 4000) > 1
    parts = original_parts(keys, tree, share_id, o)
    assert b''.join(parts) == original
    with pytest.raises(sc.ShareCryptoError):  # chunks can't be reordered
        keys.decrypt('o/%s/0' % o['k'], tree[share_id + '/o/' + keys.name('o/%s/1' % o['k']) + '.bin'])


@pytest.mark.parametrize('share_flag, gallery_yaml, site_yaml, allowed', [
    ('default', '', '', True),
    ('no', '', '', False),
    ('default', 'downloads: no\n', '', False),
    ('yes', 'downloads: no\n', '', True),
    ('default', '', 'shares:\n  downloads: false\n', False),
    ('default', 'downloads: yes\n', 'shares:\n  downloads: false\n', True),
])
def test_download_settings(env, capsys, share_flag, gallery_yaml, site_yaml, allowed):
    (env['library'] / 'clients' / 'smith' / 'gallery.yaml').write_text(gallery_yaml)
    (env['config'] / 'site.yaml').write_text(site_yaml)
    share_id, link = create(env, capsys, '--downloads', share_flag)
    assert main(['build', '--workers', '1']) == 0
    keys, index, tree = unlock(env, share_id, link)
    assert index['downloads'] is allowed
    assert ('o' in index['photos'][0]) is allowed
    n_objects = len([k for k in tree if k.startswith(f'{share_id}/o/')])
    p = index['photos'][0]
    renditions = len(p['ws']) + sum(lv[3] * lv[4] for lv in p['tl']['lv'])
    assert n_objects == renditions + (p['o']['c'] if allowed else 0)  # originals are not uploaded at all


def test_revoke_and_expiry_remove_files(env, capsys):
    keep_id, keep_link = create(env, capsys)
    gone_id, _ = create(env, capsys, '--expires', '7d')
    old_id, _ = create(env, capsys)
    assert main(['build', '--workers', '1']) == 0
    tree = read_tree(env['site'] / 'shares')
    assert all(any(k.startswith(i + '/') for k in tree) for i in (keep_id, gone_id, old_id))
    assert main(['share', 'revoke', gone_id[:6]]) == 0
    store = ShareStore(str(env['data']))
    old = store.get(old_id)
    old.set_expiry((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat())
    store.save(old)
    capsys.readouterr()
    assert main(['share', 'list']) == 0
    out = capsys.readouterr().out
    assert keep_id in out and gone_id not in out and '2 expired or revoked' in out
    assert main(['share', 'list', '--all']) == 0
    out = capsys.readouterr().out
    assert re.search(rf'{gone_id}\s+revoked', out) and re.search(rf'{old_id}\s+expired', out)
    assert main(['build', '--workers', '1']) == 0
    tree = read_tree(env['site'] / 'shares')
    assert any(k.startswith(keep_id + '/') for k in tree)
    for ended in (gone_id, old_id):  # only the generic page is left
        assert [k for k in tree if k.startswith(ended + '/')] == [f'{ended}/index.html']
        assert tree[f'{ended}/index.html'] == tree[f'{keep_id}/index.html']
    unlock(env, keep_id, keep_link)  # the other share is untouched


def test_password_share(env, capsys, monkeypatch):
    monkeypatch.setenv('SHARE_PASSWORD', 'correct horse')
    share_id, link = create(env, capsys, '--password')
    assert main(['build', '--workers', '1']) == 0
    meta = json.loads((env['site'] / 'shares' / share_id / 'meta.json').read_text())
    assert meta['kdf'] == 'pbkdf2' and meta['iter'] == sc.PBKDF2_ITERATIONS
    with pytest.raises(sc.ShareCryptoError):
        unlock(env, share_id, link)
    with pytest.raises(sc.ShareCryptoError):
        unlock(env, share_id, link, 'wrong password')
    keys, _index, tree = unlock(env, share_id, link, 'correct horse')
    objects_before = {k for k in tree if k.startswith(f'{share_id}/o/')}
    # Removing the password only rewraps the key: the photos don't change (nothing to re-upload).
    assert main(['share', 'update', share_id, '--no-password']) == 0
    assert main(['build', '--workers', '1']) == 0
    _k, _i, tree = unlock(env, share_id, link)
    assert {k for k in tree if k.startswith(f'{share_id}/o/')} == objects_before
    monkeypatch.setenv('SHARE_PASSWORD', 'short')
    assert main(['share', 'update', share_id, '--password']) == 2
    assert 'at least 8' in capsys.readouterr().err


def test_share_state_is_private(env, capsys):
    share_id, _ = create(env, capsys)
    path = env['data'] / 'shares' / f'{share_id}.json'
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE((env['data'] / 'shares').stat().st_mode) == 0o700


def test_missing_gallery_stops_the_build(env, capsys):
    share_id, _ = create(env, capsys)
    (env['library'] / 'clients' / 'smith' / 'p1.jpg').rename(env['library'] / 'p1.jpg')
    for f in (env['library'] / 'clients' / 'smith').iterdir():
        f.unlink()
    (env['library'] / 'clients' / 'smith').rmdir()
    assert main(['build', '--workers', '1']) == 2
    assert f'share update {share_id} --gallery' in capsys.readouterr().err


def test_share_ids_never_look_like_options(monkeypatch):
    from i_mage import shares
    seq = iter(['-startsWithDash1', '_underscoreFirst', 'Abc123-_xyzQWER'])
    monkeypatch.setattr(shares.secrets, 'token_urlsafe', lambda n: next(seq))
    assert shares.new_share_id() == 'Abc123-_xyzQWER'


def test_parse_expiry():
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    assert parse_expiry('30d', 7, now) == '2026-12-31T12:00:00+00:00'
    assert parse_expiry('2w', 7, now) == '2026-12-15T12:00:00+00:00'
    assert parse_expiry('2027-01-31', 7, now) == '2027-01-31T23:59:59+00:00'
    assert parse_expiry('never', 7, now) is None
    assert parse_expiry(None, 7, now) == '2026-12-08T12:00:00+00:00'
    assert parse_expiry(None, 0, now) is None
    for bad in ('soon', '2026-11-30', '0w5', '99999d'):
        with pytest.raises(ShareError):
            parse_expiry(bad, 7, now)


def test_publish_shares_to_s3(env, capsys, monkeypatch):
    fake = FakeS3()
    import i_mage.cli as cli
    from i_mage.publish import S3Target
    monkeypatch.setattr(cli, '_s3', lambda cfg: S3Target('', '', 'photos', '', '', prefix='site', client=fake))
    for k, v in {'S3_ENDPOINT': 'http://rustfs:9000', 'S3_BUCKET': 'photos', 'S3_KEY': 'k', 'S3_SECRET': 's'}.items():
        monkeypatch.setenv(k, v)
    share_id, link = create(env, capsys)  # publishes the shares straight away
    uploaded = {k: v['Body'] for k, v in fake.objects.items() if k.startswith(f'site/shares/{share_id}/o/')}
    assert uploaded and not any(b.startswith(b'\xff\xd8') or b'Hasselblad' in b for b in uploaded.values())
    meta = json.loads(fake.objects[f'site/shares/{share_id}/meta.json']['Body'])
    keys = sc.ShareKeys(sc.unwrap(meta, share_id, sc.unb64u(link.split('#k=')[1])))
    index = json.loads(keys.decrypt('index', fake.objects[f'site/shares/{share_id}/index.bin']['Body']))
    p = index['photos'][0]
    logical = 'w/%s/%d' % (p['ck'], p['ws'][0])
    assert gmod.parse(keys.decrypt(logical, uploaded[f'site/shares/{share_id}/o/' + keys.name(logical) + '.bin'])).is_hdr
    assert not any(k.startswith('site/portfolio') for k in fake.objects)  # share commands don't touch the site
    assert main(['publish', '--workers', '1']) == 0
    assert 'site/portfolio/index.html' in fake.objects and f'site/shares/{share_id}/meta.json' in fake.objects
    assert fake.objects[f'site/shares/{share_id}/meta.json']['CacheControl'] == 'no-store'
    assert main(['share', 'revoke', share_id]) == 0
    assert [k for k in fake.objects if k.startswith(f'site/shares/{share_id}/')] == [f'site/shares/{share_id}/index.html']
    assert 'site/portfolio/index.html' in fake.objects and 'site/shares/.i-mage-shares' in fake.objects


def test_every_published_file_has_an_extension(env, capsys):
    """The proxy redirects extension-less paths to folders (/gallery -> /gallery/), so a published file
    without an extension can never be fetched."""
    create(env, capsys)
    assert main(['build', '--workers', '1']) == 0
    keys = list(read_tree(env['site']))
    assert len(keys) > 50
    bad = [k for k in keys if '.' not in k.rsplit('/', 1)[-1]]
    assert bad == []


def test_republishing_an_unchanged_share_uploads_nothing(env, capsys, monkeypatch):
    """Encryption is deterministic per object (synthetic IV): the same content gives the same bytes, so a
    publish with nothing new re-sends nothing (it used to re-send every share's index each time)."""
    fake = FakeS3()
    import i_mage.cli as cli
    from i_mage.publish import S3Target
    monkeypatch.setattr(cli, '_s3', lambda cfg: S3Target('', '', 'photos', '', '', prefix='site', client=fake))
    for k, v in {'S3_ENDPOINT': 'http://rustfs:9000', 'S3_BUCKET': 'photos', 'S3_KEY': 'k', 'S3_SECRET': 's'}.items():
        monkeypatch.setenv(k, v)
    share_id, link = create(env, capsys)
    assert main(['publish', '--workers', '1']) == 0
    capsys.readouterr()
    assert main(['publish', '--workers', '1']) == 0
    out = capsys.readouterr().out
    assert 'Published in' in out and ': 0 uploaded, 0 deleted' in out
    meta = json.loads(fake.objects[f'site/shares/{share_id}/meta.json']['Body'])
    keys = sc.ShareKeys(sc.unwrap(meta, share_id, sc.unb64u(link.split('#k=')[1])))
    assert json.loads(keys.decrypt('index', fake.objects[f'site/shares/{share_id}/index.bin']['Body']))['photos']


def test_deterministic_encryption_never_reuses_a_nonce():
    keys = sc.ShareKeys(b'k' * 32)
    a = keys.encrypt('index', b'same')
    assert keys.encrypt('index', b'same') == a  # same name, same content: same bytes
    assert keys.encrypt('index', b'other')[:12] != a[:12]  # new content: new IV
    assert keys.encrypt('w/x/1', b'same')[:12] != a[:12]  # same content elsewhere: new IV
    assert keys.decrypt('index', a) == b'same'
