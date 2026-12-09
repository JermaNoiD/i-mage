"""The web admin: setup and sign-in, CSRF, Inbox (upload + ingest), galleries, shares, jobs, settings."""
import io
import json
import os
import re
import sys
import time

import pytest

from conftest import make_hdr_jpeg, make_sdr_jpeg
from i_mage import gainmap as gmod
from i_mage.admin.app import Services, create_app
from i_mage.auth import Throttle, UserStore
from i_mage.cli import main
from i_mage.config import Config
from i_mage.library import Library
from i_mage.services import Job, Jobs

PASSWORD = 'correct horse battery'


@pytest.fixture
def cfg(tmp_path, library):
    (tmp_path / 'data').mkdir()
    (tmp_path / 'config').mkdir()
    (tmp_path / 'ingest').mkdir()
    return Config(library_dir=str(library), data_dir=str(tmp_path / 'data'), config_dir=str(tmp_path / 'config'),
                  ingest_dir=str(tmp_path / 'ingest'), max_upload_mb=5)


@pytest.fixture
def services(cfg):
    return Services(cfg, start=False)


@pytest.fixture
def app(cfg, services):
    app = create_app(cfg, services=services)
    app.config['TESTING'] = True
    return app


def setup_account(client, data_dir):
    code = open(os.path.join(data_dir, 'admin', 'setup-code')).read()
    r = client.post('/setup', data={'code': code, 'name': 'Jerm', 'password': PASSWORD, 'confirm': PASSWORD})
    assert r.status_code == 302, r.data
    return client


def csrf(client) -> str:
    with client.session_transaction() as s:
        return s['csrf']


class Api:
    def __init__(self, client):
        self.c = client

    def _h(self):
        return {'X-CSRF-Token': csrf(self.c)}

    def get(self, url, status=200):
        r = self.c.get(url)
        assert r.status_code == status, (url, r.status_code, r.data[:300])
        return r.get_json()

    def send(self, method, url, data=None, status=200):
        r = self.c.open(url, method=method, json=data if data is not None else {}, headers=self._h())
        assert r.status_code == status, (method, url, r.status_code, r.data[:300])
        return r.get_json()

    def post(self, url, data=None, status=200):
        return self.send('POST', url, data, status)

    def upload(self, name, data, batch=None, status=200):
        q = {'name': name}
        if batch:
            q['batch'] = batch
        r = self.c.put('/api/upload', query_string=q, data=data, headers=self._h(),
                       content_type='application/octet-stream')
        assert r.status_code == status, (r.status_code, r.data[:300])
        return r.get_json()


@pytest.fixture
def api(app, cfg):
    client = app.test_client()
    setup_account(client, cfg.data_dir)
    return Api(client)


# ----- setup and sign-in ----------------------------------------------------------------------------

def test_first_run_needs_the_setup_code(app, cfg):
    c = app.test_client()
    assert c.get('/inbox').headers['Location'].endswith('/setup')
    assert c.get('/api/inbox').status_code == 401
    assert c.get('/login').headers['Location'].endswith('/setup')
    r = c.post('/setup', data={'code': 'AAAA-BBBB-CCCC', 'name': 'jerm', 'password': PASSWORD, 'confirm': PASSWORD})
    assert r.status_code == 200 and b'setup code' in r.data
    assert not UserStore(cfg.data_dir).has_users()
    code_file = os.path.join(cfg.data_dir, 'admin', 'setup-code')
    assert oct(os.stat(code_file).st_mode & 0o777) == '0o600'
    code = open(code_file).read()
    r = c.post('/setup', data={'code': code.lower().replace('-', ' '), 'name': 'jerm', 'password': 'short', 'confirm': 'short'})
    assert b'at least 10' in r.data
    r = c.post('/setup', data={'code': code, 'name': 'Jerm', 'password': PASSWORD, 'confirm': PASSWORD})
    assert r.status_code == 302 and r.headers['Location'].endswith('/inbox')
    assert c.get('/inbox').status_code == 200
    assert not os.path.exists(code_file)
    users = os.path.join(cfg.data_dir, 'admin', 'users.json')
    assert oct(os.stat(users).st_mode & 0o777) == '0o600'
    assert PASSWORD not in open(users).read()
    # setup can't be replayed to make a second admin
    other = app.test_client()
    assert other.get('/setup').headers['Location'].endswith('/login')
    other.post('/setup', data={'code': code, 'name': 'evil', 'password': PASSWORD, 'confirm': PASSWORD})
    assert [u.name for u in UserStore(cfg.data_dir).all()] == ['jerm']


def test_setup_code_guessing_is_throttled(app, cfg):
    c = app.test_client()
    for _ in range(5):
        c.post('/setup', data={'code': 'nope', 'name': 'jerm', 'password': PASSWORD, 'confirm': PASSWORD})
    code = open(os.path.join(cfg.data_dir, 'admin', 'setup-code')).read()
    r = c.post('/setup', data={'code': code, 'name': 'jerm', 'password': PASSWORD, 'confirm': PASSWORD})
    assert b'Too many tries' in r.data and not UserStore(cfg.data_dir).has_users()


def test_login_logout_and_throttle(app, cfg, api):
    c = app.test_client()
    assert c.get('/galleries').headers['Location'].startswith('/login')
    r = c.post('/login', data={'name': 'jerm', 'password': 'wrong password'})
    assert b'Wrong user name or password' in r.data
    r = c.post('/login', data={'name': 'nobody', 'password': 'wrong password'})
    assert b'Wrong user name or password' in r.data  # same answer for unknown users
    r = c.post('/login?next=//evil.example/x', data={'name': 'JERM', 'password': PASSWORD})
    assert r.headers['Location'] == '/inbox'  # no open redirect
    assert c.get('/galleries').status_code == 200
    r = c.post('/logout', data={'csrf': csrf(c)})
    assert c.get('/galleries').status_code == 302
    for _ in range(5):
        c.post('/login', data={'name': 'jerm', 'password': 'wrong password'})
    r = c.post('/login', data={'name': 'jerm', 'password': PASSWORD})
    assert b'Too many failed sign-ins' in r.data


def test_throttle_backs_off_and_resets():
    now = [0.0]
    t = Throttle(clock=lambda: now[0])
    for _ in range(4):
        t.failed('ip:1')
    assert t.wait_seconds('ip:1') == 0
    t.failed('ip:1')
    assert 29 <= t.wait_seconds('ip:1') <= 31
    now[0] = 31
    assert t.wait_seconds('ip:1') == 0
    t.failed('ip:1')
    assert t.wait_seconds('ip:1') > 50  # doubled
    t.succeeded('ip:1')
    assert t.wait_seconds('ip:1') == 0


def test_changes_need_the_csrf_token(app, api):
    c = api.c
    assert c.post('/api/galleries', json={'rel': 'x', 'title': 'X'}).status_code == 403
    assert c.post('/api/galleries', json={'rel': 'x', 'title': 'X'}, headers={'X-CSRF-Token': 'forged'}).status_code == 403
    assert c.put('/api/upload?name=a.jpg', data=make_sdr_jpeg(100, 80)).status_code == 403
    assert c.post('/logout').status_code == 403
    assert api.post('/api/galleries', {'rel': 'x', 'title': 'X'})['rel'] == 'x'


def test_password_change_signs_out_other_sessions(app, cfg, api):
    other = app.test_client()
    other.post('/login', data={'name': 'jerm', 'password': PASSWORD})
    assert other.get('/inbox').status_code == 200
    r = api.c.post('/account/password', data={'csrf': csrf(api.c), 'current': PASSWORD, 'password': 'another long secret',
                                               'confirm': 'another long secret'})
    assert r.status_code == 302
    assert api.c.get('/inbox').status_code == 200  # this session continues
    assert other.get('/inbox').status_code == 302  # the other one is signed out
    r = api.c.post('/account/password', data={'csrf': csrf(api.c), 'current': 'wrong', 'password': 'x' * 12, 'confirm': 'x' * 12})
    api.c.get('/settings')
    assert UserStore(cfg.data_dir).verify('jerm', 'another long secret')


def test_security_headers(api):
    r = api.c.get('/inbox')
    csp = r.headers['Content-Security-Policy']
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp and 'unsafe-inline' not in csp
    assert r.headers['X-Frame-Options'] == 'DENY' and r.headers['Cache-Control'] == 'no-store'
    cookie = api.c.get_cookie('i_mage_admin')
    assert cookie is not None and cookie.http_only and cookie.same_site == 'Lax'


def test_templates_have_no_inline_script_or_style():
    folder = os.path.join(os.path.dirname(__file__), '..', 'app', 'i_mage', 'admin', 'templates')
    for name in [n for n in os.listdir(folder) if n.endswith('.html') and not n.startswith('.')]:
        text = open(os.path.join(folder, name), encoding='utf-8').read()
        assert not re.search(r'<script(?![^>]*\bsrc=)', text), name
        assert 'style=' not in text and '<style' not in text, name
        assert ' on' + 'click=' not in text, name
    js = open(os.path.join(folder, '..', 'static', 'admin.js')).read()
    assert '.innerHTML' not in js and 'insertAdjacentHTML' not in js
    assert not re.search(r"el\('\w+', \{[^}]*\bstyle:", js) and "setAttribute('style'" not in js  # CSP: no inline styles


# ----- inbox and upload -----------------------------------------------------------------------------

def test_upload_to_inbox_with_hdr_preview(api, services, cfg):
    batch = api.post('/api/inbox/batches', {'label': 'Upload'})['batch']
    data = make_hdr_jpeg(1600, 1000)
    r = api.upload('My Photo.JPG', data, batch)
    assert r == {'status': 'added', 'name': 'My Photo.jpg', 'batch': batch, 'existing': ''}
    path = os.path.join(cfg.inbox_dir, batch, 'My Photo.jpg')
    assert open(path, 'rb').read() == data
    assert not os.listdir(os.path.join(cfg.inbox_dir, '.incoming'))
    inbox = api.get('/api/inbox')
    [b] = inbox['batches']
    assert b['name'] == batch and b['photos'][0]['ready'] is False
    services.previews.drain()
    p = api.get('/api/inbox')['batches'][0]['photos'][0]
    assert p['ready'] and p['hdr'] and (p['w'], p['h']) == (1600, 1000) and p['area'] == 'inbox'
    r = api.c.get(f'/media/p/{p["key"]}/w400.jpg')
    assert r.status_code == 200 and r.headers['Content-Type'] == 'image/jpeg'
    assert 'private' in r.headers['Cache-Control']
    assert gmod.parse(r.data).is_hdr  # previews keep the gain map
    assert Library(cfg.library_dir).galleries()  # the inbox is not a gallery
    assert all('_inbox' not in g.rel for g in Library(cfg.library_dir).galleries())


def test_upload_rejects_bad_files_and_skips_duplicates(api, cfg, library):
    batch = api.post('/api/inbox/batches', {})['batch']
    assert 'not a JPEG' in api.upload('x.jpg', b'GIF89a' + b'\0' * 100, batch, status=400)['error']
    assert 'not a supported photo format' in api.upload('x.gif', make_sdr_jpeg(100, 80), batch, status=400)['error']
    assert 'is not a PNG file' in api.upload('x.png', make_sdr_jpeg(100, 80), batch, status=400)['error']
    assert 'larger than' in api.upload('big.jpg', b'\xff\xd8\xff' + os.urandom(6 * 1024 * 1024), batch, status=413)['error']
    r = api.upload('../../../etc/evil.jpg', make_sdr_jpeg(100, 80), batch)
    assert r['name'] == 'evil.jpg' and os.path.exists(os.path.join(cfg.inbox_dir, batch, 'evil.jpg'))
    assert api.upload('evil.jpg', make_sdr_jpeg(120, 80), batch)['name'] == 'evil-2.jpg'  # never overwrites


def test_duplicates_are_skipped_by_content(api, services, cfg, library):
    api.get('/api/galleries')  # lists covers -> queues the library for indexing
    api.get('/api/gallery?rel=portfolio')
    services.previews.drain()
    batch = api.post('/api/inbox/batches', {})['batch']
    existing = (library / 'portfolio' / 'b_hdr.jpg').read_bytes()
    r = api.upload('renamed.jpg', existing, batch)
    assert r['status'] == 'duplicate' and r['existing'] == 'portfolio/b_hdr.jpg'
    services.settings.update({'inbox.duplicates': 'keep'})
    assert api.upload('renamed.jpg', existing, batch)['status'] == 'added'


def test_date_grouping_files_uploads_by_capture_day(api, services, cfg):
    services.settings.update({'inbox.grouping': 'date'})
    assert api.post('/api/inbox/batches', {})['batch'] is None
    r = api.upload('a.jpg', make_sdr_jpeg(100, 80))
    assert r['batch'] == 'Undated'  # synthetic file has no DateTimeOriginal


def test_upload_needs_sign_in(app):
    c = app.test_client()
    assert c.put('/api/upload?name=a.jpg', data=make_sdr_jpeg(100, 80)).status_code == 401
    assert c.get('/media/p/' + 'a' * 24 + '/w400.jpg').status_code in (302, 401)


def test_media_route_refuses_odd_paths(api):
    for url in ('/media/p/../../admin/w400.jpg', '/media/p/' + 'g' * 24 + '/w400.jpg', '/media/p/' + 'a' * 24 + '/manifest.json',
                '/media/p/' + 'a' * 24 + '/w400.jpg'):
        assert api.c.get(url).status_code == 404, url


# ----- ingest folder --------------------------------------------------------------------------------

def _old(path, seconds=120):
    t = time.time() - seconds
    os.utime(path, (t, t))


def test_ingest_moves_settled_jpegs_only(services, cfg):
    ws = services.ws
    ing = cfg.ingest_dir
    os.makedirs(os.path.join(ing, 'card', '@eaDir'))
    open(os.path.join(ing, 'card', 'a.jpg'), 'wb').write(make_hdr_jpeg(400, 300))
    open(os.path.join(ing, 'card', 'raw.3FR'), 'wb').write(b'II*\0raw')
    open(os.path.join(ing, 'card', '@eaDir', 'thumb.jpg'), 'wb').write(make_sdr_jpeg(10, 10))
    open(os.path.join(ing, 'fresh.jpg'), 'wb').write(make_sdr_jpeg(100, 80))  # still being copied in
    for p in ('card/a.jpg', 'card/raw.3FR'):
        _old(os.path.join(ing, p))
    first = ws.ingest_once()
    assert first['added'] == 0 and first['waiting'] == 2 and first['skipped'] == 1  # seen once: wait one more pass
    second = ws.ingest_once()
    assert second['added'] == 1 and second['waiting'] == 1 and second['batch'] == ''
    [batch] = second['folders']  # a folder of photos comes in as its own batch, named after it
    assert batch.endswith(' card') and ws.batch_folder(batch) == 'card'
    assert not os.path.exists(os.path.join(ing, 'card', 'a.jpg'))
    assert os.path.exists(os.path.join(ing, 'card', 'raw.3FR'))  # non-JPEGs stay put
    assert os.path.exists(os.path.join(ing, 'card', '@eaDir', 'thumb.jpg'))
    assert os.path.exists(os.path.join(cfg.inbox_dir, batch, 'a.jpg'))
    _old(os.path.join(ing, 'fresh.jpg'))
    ws.ingest_once()
    third = ws.ingest_once()
    assert third['added'] == 1 and third['batch'].endswith('Ingest')  # loose files: the usual Ingest batch


def _ingest_folder(services, cfg, folder, files):
    for rel, data in files.items():
        p = os.path.join(cfg.ingest_dir, folder, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, 'wb').write(data)
        _old(p)
    services.ws.ingest_once()
    return services.ws.ingest_once()


def _inbox_batch(api, batch):
    return [b for b in api.get('/api/inbox')['batches'] if b['name'] == batch][0]


def _make(api, galleries, visibility='private', status=200):
    r = api.c.post('/api/inbox/galleries', json={'visibility': visibility, 'galleries': galleries},
                   headers={'X-CSRF-Token': csrf(api.c)})
    assert r.status_code == status, r.get_json()
    return r.get_json()


def test_ingest_folder_is_one_batch_that_keeps_its_subfolders(api, services, cfg):
    services.settings.update({'inbox.grouping': 'date'})  # folders stay together even when grouping by day
    r = _ingest_folder(services, cfg, 'Smith Wedding', {'a.jpg': make_sdr_jpeg(120, 80), 'b.jpg': make_sdr_jpeg(90, 80),
                                                        'Ceremony/c.jpg': make_sdr_jpeg(80, 80),
                                                        'Reception/Dance/d.jpg': make_sdr_jpeg(70, 70)})
    assert r['added'] == 4 and len(r['folders']) == 1
    batch = r['folders'][0]
    r2 = _ingest_folder(services, cfg, 'Smith Wedding', {'Ceremony/e.jpg': make_sdr_jpeg(70, 80)})
    assert r2['folders'] == [batch]  # more photos arriving later join the same batch, in their subfolder
    b = _inbox_batch(api, batch)
    assert b['folder'] == 'Smith Wedding'
    assert sorted((p['sub'], p['name']) for p in b['photos']) == [
        ('', 'a.jpg'), ('', 'b.jpg'), ('Ceremony', 'c.jpg'), ('Ceremony', 'e.jpg'), ('Reception/Dance', 'd.jpg')]


def test_inbox_photos_become_galleries_per_folder_or_all_in_one(api, services, cfg):
    r = _ingest_folder(services, cfg, 'Import', {'Smith Wedding/a.jpg': make_sdr_jpeg(120, 80),
                                                 'Smith Wedding/Ceremony/c.jpg': make_sdr_jpeg(80, 80),
                                                 'Jones Family/j.jpg': make_sdr_jpeg(90, 70),
                                                 'Jones Family/k.jpg': make_sdr_jpeg(91, 70)})
    batch = r['folders'][0]
    rel = {p['name']: p['rel'] for p in _inbox_batch(api, batch)['photos']}
    # one gallery per folder, names as edited in the dialog; Jones Family left out
    res = _make(api, [{'title': 'Smith Wedding', 'photos': [rel['a.jpg']]},
                      {'title': 'Smith Ceremony', 'photos': [rel['c.jpg']]}], 'unlisted')
    assert [g['rel'] for g in res['galleries']] == ['smith-wedding', 'smith-ceremony']  # each its own top-level gallery
    g = api.get('/api/gallery?rel=smith-ceremony')
    assert g['title'] == 'Smith Ceremony' and g['settings']['visibility'] == 'unlisted' and [p['name'] for p in g['photos']] == ['c.jpg']
    assert sorted(p['name'] for p in _inbox_batch(api, batch)['photos']) == ['j.jpg', 'k.jpg']  # untouched
    assert not os.path.exists(os.path.join(cfg.inbox_dir, batch, 'Smith Wedding'))  # emptied subfolders pruned
    # each can be removed on its own (not nested)
    assert api.c.delete('/api/gallery?rel=smith-wedding', json={}, headers={'X-CSRF-Token': csrf(api.c)}).status_code == 200
    # all in one, under a name already taken -> -2
    res = _make(api, [{'title': 'Smith Ceremony', 'photos': [rel['j.jpg'], rel['k.jpg']]}])
    assert res['galleries'] == [{'rel': 'smith-ceremony-2', 'title': 'Smith Ceremony', 'photos': 2}]
    assert not os.path.exists(os.path.join(cfg.inbox_dir, batch))  # the batch (and its marker) is gone


def test_making_galleries_checks_everything_first(api, services, cfg):
    r = _ingest_folder(services, cfg, 'F', {'a.jpg': make_sdr_jpeg(120, 80), 'b.jpg': make_sdr_jpeg(121, 80)})
    batch = r['folders'][0]
    rel = {p['name']: p['rel'] for p in _inbox_batch(api, batch)['photos']}
    assert 'name' in _make(api, [{'title': '', 'photos': [rel['a.jpg']]}], status=400)['error']
    assert 'one gallery' in _make(api, [{'title': 'X', 'photos': [rel['a.jpg']]},
                                        {'title': 'Y', 'photos': [rel['a.jpg']]}], status=400)['error']
    _make(api, [{'title': 'Good', 'photos': [rel['b.jpg']]}, {'title': 'Gone', 'photos': ['nope/x.jpg']}], status=400)
    assert len(_inbox_batch(api, batch)['photos']) == 2  # nothing moved, and no gallery made
    assert not os.path.exists(os.path.join(cfg.library_dir, 'good'))
    assert _make(api, [{'title': 'X', 'photos': [rel['a.jpg']]}], visibility='everyone', status=400)


def test_nas_and_os_clutter_is_never_a_photo(api, services, cfg):
    """Synology @eaDir thumbnails (real JPEGs), macOS ._ copies, Windows Thumbs.db / $RECYCLE.BIN, QNAP .@__thumb:
    none of them show up as photos, and they don't keep an emptied group alive."""
    r = _ingest_folder(services, cfg, 'Shoot', {'a.jpg': make_sdr_jpeg(120, 80), 'Sub/b.jpg': make_sdr_jpeg(121, 80)})
    batch = r['folders'][0]
    bdir = os.path.join(cfg.inbox_dir, batch)
    junk = {'@eaDir/a.jpg/SYNOPHOTO_THUMB_XL.jpg': make_sdr_jpeg(30, 20), '._a.jpg': b'\0\5\x16\7',
            'Thumbs.db': b'x', 'Sub/@eaDir/b.jpg/SYNOPHOTO_THUMB_M.jpg': make_sdr_jpeg(31, 20),
            '$RECYCLE.BIN/old.jpg': make_sdr_jpeg(32, 20), 'Sub/.@__thumb/b.jpg': make_sdr_jpeg(33, 20), '#snapshot/x.jpg': make_sdr_jpeg(34, 20)}
    for rel, data in junk.items():
        p = os.path.join(bdir, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, 'wb').write(data)
    b = _inbox_batch(api, batch)
    assert sorted((p['sub'], p['name']) for p in b['photos']) == [('', 'a.jpg'), ('Sub', 'b.jpg')]
    _make(api, [{'title': 'Shoot', 'photos': [p['rel'] for p in b['photos']]}])
    assert not os.path.exists(bdir)  # only clutter left: the group is gone, not an empty shell
    assert batch not in [x['name'] for x in api.get('/api/inbox')['batches']]


def test_extra_skip_names_from_settings(api, services, cfg):
    h = {'X-CSRF-Token': csrf(api.c)}
    assert api.c.patch('/api/settings', json={'values': {'ingest.skip': 'Previews, *.tmp.jpg'}}, headers=h).status_code == 200
    try:
        r = _ingest_folder(services, cfg, 'Job', {'a.jpg': make_sdr_jpeg(120, 80), 'Previews/p.jpg': make_sdr_jpeg(60, 40),
                                                  'b.tmp.jpg': make_sdr_jpeg(61, 40)})
        assert r['added'] == 1
        assert os.path.exists(os.path.join(cfg.ingest_dir, 'Job', 'Previews', 'p.jpg'))  # left where it is
    finally:
        api.c.patch('/api/settings', json={'values': {'ingest.skip': ''}}, headers=h)


def test_folder_marker_from_063_still_reads(services, cfg):
    batch = services.ws.new_batch('old')
    open(os.path.join(cfg.inbox_dir, batch, '.i-mage-folder'), 'w').write('Old Folder')
    assert services.ws.batch_meta(batch) == {'folder': 'Old Folder'}


def test_ingest_copy_mode_leaves_files_and_imports_once(services, cfg):
    services.settings.update({'ingest.mode': 'copy'})
    ws = services.ws
    src = os.path.join(cfg.ingest_dir, 'b.jpg')
    open(src, 'wb').write(make_sdr_jpeg(100, 80))
    _old(src)
    ws.ingest_once()
    r = ws.ingest_once()
    assert r['added'] == 1 and os.path.exists(src)
    for _ in range(2):
        r = ws.ingest_once()
        assert r['added'] == 0 and r['duplicates'] == 0
    assert sum(len(b['photos']) for b in ws.batches()) == 1


# ----- galleries ------------------------------------------------------------------------------------

def _inbox_photos(api):
    return [{'area': p['area'], 'rel': p['rel']} for b in api.get('/api/inbox')['batches'] for p in b['photos']]


def test_gallery_lifecycle(api, services, cfg, library):
    batch = api.post('/api/inbox/batches', {})['batch']
    for i in range(3):
        api.upload(f'p{i}.jpg', make_sdr_jpeg(300 + i, 200), batch)
    assert api.post('/api/galleries', {'rel': 'clients/Smith Wedding', 'title': 'Smith Wedding'})['rel'] == 'clients/Smith Wedding'
    assert 'already' in api.post('/api/galleries', {'rel': 'clients/smith-wedding', 'title': 'x'}, status=400)['error']
    assert 'usable folder' in api.post('/api/galleries', {'rel': '../outside', 'title': 'x'}, status=400)['error']
    assert 'usable folder' in api.post('/api/galleries', {'rel': '_inbox', 'title': 'x'}, status=400)['error']
    photos = _inbox_photos(api)
    r = api.post('/api/photos/move', {'photos': photos, 'to': {'gallery': 'clients/Smith Wedding'}})
    assert sorted(r['moved']) == ['p0.jpg', 'p1.jpg', 'p2.jpg']
    assert api.get('/api/inbox')['batches'] == []
    assert not os.path.exists(os.path.join(cfg.inbox_dir, batch))  # empty batch folders go
    gal = Library(cfg.library_dir).gallery('clients/smith-wedding')
    assert gal.title == 'Smith Wedding' and not gal.public and [p.name for p in gal.photos] == ['p0.jpg', 'p1.jpg', 'p2.jpg']

    rel = 'clients/Smith Wedding'
    api.send('PATCH', '/api/gallery?rel=' + rel, {'settings': {'visibility': 'public', 'description': 'June'}})
    assert 'visibility must be one of' in api.send('PATCH', '/api/gallery?rel=' + rel, {'settings': {'visibility': 'everyone'}}, status=400)['error']
    assert 'unknown gallery setting' in api.send('PATCH', '/api/gallery?rel=' + rel, {'settings': {'evil': 1}}, status=400)['error']
    api.post('/api/gallery/order?rel=' + rel, {'names': ['p2.jpg', 'p0.jpg', 'ghost.jpg']})
    api.send('PATCH', '/api/gallery?rel=' + rel, {'settings': {'cover': 'p1.jpg'}})
    gal = Library(cfg.library_dir).gallery(rel)
    assert gal.public and gal.settings.description == 'June' and gal.settings.sort == 'manual'
    assert [p.name for p in gal.photos] == ['p2.jpg', 'p0.jpg', 'p1.jpg'] and gal.cover.name == 'p1.jpg'
    text = open(os.path.join(gal.path, 'gallery.yaml')).read()
    assert text.startswith('# Gallery settings') and 'ghost' not in text

    g = api.get('/api/gallery?rel=' + rel)
    assert g['cover'] == 'p1.jpg' and [p['name'] for p in g['photos']] == ['p2.jpg', 'p0.jpg', 'p1.jpg']
    one = [{'area': 'library', 'rel': rel + '/p0.jpg'}]
    r = api.post('/api/photos/move', {'photos': one, 'to': {'inbox': True}})
    assert r['moved'] == ['p0.jpg'] and r['batch'].endswith('Returned')
    api.post('/api/photos/trash', {'photos': [{'area': 'library', 'rel': rel + '/p2.jpg'}]})
    assert api.get('/api/inbox')['trash']['photos'] == 1
    r = api.post('/api/trash/restore')
    assert r['moved'] == ['p2.jpg']
    trashed = _inbox_photos(api)
    api.post('/api/photos/trash', {'photos': trashed})
    assert api.post('/api/trash/empty')['deleted'] == 2
    assert api.get('/api/inbox')['trash']['photos'] == 0 and api.get('/api/inbox')['batches'] == []
    assert api.get('/api/status')['state']['unpublished']


def test_moves_refuse_paths_outside_their_area(api, cfg):
    for ref in ({'area': 'inbox', 'rel': '../portfolio/b_hdr.jpg'}, {'area': 'library', 'rel': '_inbox/x.jpg'},
                {'area': 'library', 'rel': 'portfolio/gallery.yaml'}, {'area': 'library', 'rel': '/etc/passwd'},
                {'area': 'elsewhere', 'rel': 'x.jpg'}):
        r = api.post('/api/photos/move', {'photos': [ref], 'to': {'gallery': 'portfolio'}}, status=400)
        assert r['error']
    assert api.post('/api/photos/move', {'photos': [{'area': 'library', 'rel': 'portfolio/a_sdr.jpg'}],
                                         'to': {'gallery': '../..'}}, status=400)['error']
    assert os.path.exists(os.path.join(cfg.library_dir, 'portfolio', 'a_sdr.jpg'))


def test_moving_a_photo_onto_its_twin_trashes_the_copy(api, library, cfg):
    data = (library / 'portfolio' / 'b_hdr.jpg').read_bytes()
    api.post('/api/inbox/batches', {})
    services_settings = api.c.application.extensions['i_mage'].settings
    services_settings.update({'inbox.duplicates': 'keep'})
    api.upload('b_hdr.jpg', data)
    r = api.post('/api/photos/move', {'photos': _inbox_photos(api), 'to': {'gallery': 'portfolio'}})
    assert r == {'moved': [], 'duplicates': ['b_hdr.jpg']}
    assert sorted(os.listdir(library / 'portfolio')) == ['a_sdr.jpg', 'b_hdr.jpg', 'gallery.yaml']


def test_rename_gallery_moves_shares_and_delete_returns_photos(api, services, cfg):
    created = api.post('/api/shares', {'gallery': 'clients/smith'})['share']
    assert created['url'].startswith('/shares/') and '#k=' in created['url']
    assert 'revoke them first' in api.send('DELETE', '/api/gallery?rel=clients/smith', status=400)['error']
    r = api.post('/api/gallery/rename?rel=clients/smith', {'to': 'clients/Smith Family'})
    assert r['rel'] == 'clients/Smith Family'
    assert services.shares.get(created['id']).gallery == 'clients/Smith Family'
    assert not os.path.exists(os.path.join(cfg.library_dir, 'clients', 'smith'))
    assert "inside itself" in api.post('/api/gallery/rename?rel=clients', {'to': 'clients/sub'}, status=400)['error']
    api.post(f'/api/shares/{created["id"]}/revoke')
    r = api.send('DELETE', '/api/gallery?rel=clients/Smith Family')
    assert r['photos'] == 1 and r['batch'].startswith(time.strftime('%Y-'))
    assert not os.path.exists(os.path.join(cfg.library_dir, 'clients'))  # empty parents go too
    assert [p['name'] for b in api.get('/api/inbox')['batches'] for p in b['photos']] == ['p1.jpg']


def test_galleries_list(api, services):
    gals = api.get('/api/galleries')['galleries']
    by = {g['rel']: g for g in gals}
    assert by['portfolio']['visibility'] == 'public' and by['portfolio']['photos'] == 2
    assert by['clients/smith']['visibility'] == 'private'
    assert by['portfolio']['cover']['ready'] is False
    services.previews.drain()
    assert api.get('/api/galleries')['galleries'][0]['cover']['ready']


# ----- shares ---------------------------------------------------------------------------------------

def test_shares_api(api, services, cfg):
    open(os.path.join(cfg.config_dir, 'site.yaml'), 'w').write('base_url: https://photos.example.com\n')
    assert 'at least 8' in api.post('/api/shares', {'gallery': 'clients/smith', 'password': 'short'}, status=400)['error']
    r = api.post('/api/shares', {'gallery': 'clients/smith', 'password': 'a long secret', 'expires': '14d',
                                 'downloads': 'no', 'title': 'For the Smiths', 'note': 'deposit paid'})
    sh = r['share']
    assert r['job'] is None  # S3 isn't configured in tests: saved, not uploaded
    assert sh['url'].startswith('https://photos.example.com/shares/') and sh['password'] and sh['downloads'] == 'no'
    assert sh['status'] == 'active' and sh['title'] == 'For the Smiths'
    stored = services.shares.get(sh['id'])
    assert stored.password and 'a long secret' not in json.dumps(stored.meta)
    r = api.send('PATCH', f'/api/shares/{sh["id"]}', {'remove_password': True, 'expires': 'never', 'downloads': 'yes'})
    assert not r['share']['password'] and r['share']['expires'] is None
    assert 'expiry must look like' in api.send('PATCH', f'/api/shares/{sh["id"]}', {'expires': 'tomorrow'}, status=400)['error']
    api.post(f'/api/shares/{sh["id"]}/revoke')
    listed = api.get('/api/shares')
    assert listed['shares'][0]['status'] == 'revoked' and listed['s3'] is False
    assert 'revoked' in api.send('PATCH', f'/api/shares/{sh["id"]}', {'title': 'x'}, status=400)['error']
    assert 'No gallery' in api.post('/api/shares', {'gallery': 'nope'}, status=400)['error']
    g = api.get('/api/gallery?rel=clients/smith')
    assert [s['id'] for s in g['shares']] == [sh['id']]


# ----- jobs, publish, settings, users ---------------------------------------------------------------

def test_jobs_run_the_cli_and_keep_output(cfg, library):
    env = dict(os.environ, LIBRARY_DIR=cfg.library_dir, DATA_DIR=cfg.data_dir, CONFIG_DIR=cfg.config_dir)
    jobs = Jobs(cfg.data_dir, env=env)
    finished = []
    jobs.on_finish = finished.append
    job = jobs.submit('scan', 'Scan', ['scan'])
    assert jobs.submit('scan', 'Scan', ['scan']).id == job.id or job.state != 'queued'
    for _ in range(200):
        if job.state not in ('queued', 'running'):
            break
        time.sleep(0.05)
    assert job.state == 'done', (job.state, list(job.lines))
    assert any('portfolio' in ln for ln in job.lines)
    assert finished and finished[0] is job
    history = json.load(open(os.path.join(cfg.data_dir, 'admin', 'jobs.json')))
    assert {h['id']: h['state'] for h in history}[job.id] == 'done'
    bad = jobs.submit('scan', 'Bad', ['inspect', '/nonexistent.jpg'])
    for _ in range(200):
        if bad.state not in ('queued', 'running'):
            break
        time.sleep(0.05)
    assert bad.state == 'failed' and bad.returncode == 1


def test_job_progress_parsing():
    j = Job('x', 'publish', 'P', [])
    j.feed('Rendering 12 photo(s) with 2 worker(s)')
    assert (j.phase, j.done, j.total) == ('Rendering', 0, 12)
    j.feed('[3/12] portfolio/a.jpg -> abc (rendered in 1.0s)')
    assert (j.done, j.total) == (3, 12)
    j.feed('s3://photos/: 40 to upload, 900 unchanged, 2 to delete')
    assert (j.phase, j.done, j.total) == ('Uploading', 0, 40)
    j.feed('  uploaded 40/40')
    assert j.done == 40
    j.feed('Published in 3.1s: 40 uploaded, 2 deleted')
    assert j.summary.startswith('Published in')


def test_publish_without_s3_explains(api):
    r = api.post('/api/publish', {}, status=409)
    assert 'S3_ENDPOINT' in r['error']
    assert api.get('/api/jobs')['missing'] == ['S3_ENDPOINT', 'S3_BUCKET', 'S3_KEY', 'S3_SECRET']


def test_settings_api(api, services, cfg):
    r = api.get('/api/settings')
    assert r['values']['ingest.mode'] == 'move' and r['schema'][0]['source'] == 'admin'
    assert r['site']['title'] == 'Photos' and r['paths']['inbox'] == cfg.inbox_dir
    r = api.send('PATCH', '/api/settings', {'values': {'ingest.mode': 'copy', 'ingest.interval': 60}})
    assert r['values']['ingest.mode'] == 'copy' and services.settings.get('ingest.interval') == 60
    assert 'choose one of' in api.send('PATCH', '/api/settings', {'values': {'ingest.mode': 'teleport'}}, status=400)['error']
    assert 'between' in api.send('PATCH', '/api/settings', {'values': {'ingest.interval': 1}}, status=400)['error']
    assert 'unknown' in api.send('PATCH', '/api/settings', {'values': {'site.title': 'x'}}, status=400)['error']
    open(os.path.join(cfg.config_dir, 'site.yaml'), 'w').write('theme: nope\n')
    assert 'theme' in api.get('/api/settings')['site_error']


def test_users_api(api, app):
    assert api.post('/api/users', {'name': 'Wife', 'password': 'her own long password'})['name'] == 'wife'
    assert 'already' in api.post('/api/users', {'name': 'wife', 'password': 'her own long password'}, status=400)['error']
    assert 'at least 10' in api.post('/api/users', {'name': 'x', 'password': 'short'}, status=400)['error']
    assert 'User names' in api.post('/api/users', {'name': '../x', 'password': 'long enough pw'}, status=400)['error']
    assert "own account" in api.send('DELETE', '/api/users/jerm', status=400)['error']
    c = app.test_client()
    c.post('/login', data={'name': 'wife', 'password': 'her own long password'})
    assert c.get('/inbox').status_code == 200
    api.send('DELETE', '/api/users/wife')
    assert c.get('/inbox').status_code == 302  # removed accounts are signed out at once
    assert [u['name'] for u in api.get('/api/users')['users']] == ['jerm']


def test_cli_user_commands(cfg, monkeypatch, capsys):
    monkeypatch.setenv('DATA_DIR', cfg.data_dir)
    monkeypatch.setenv('ADMIN_PASSWORD', 'first long password')
    assert main(['user', 'add', 'Jerm']) == 0
    monkeypatch.setenv('ADMIN_PASSWORD', 'second long password')
    assert main(['user', 'reset-password', 'jerm']) == 0
    store = UserStore(cfg.data_dir)
    assert store.verify('jerm', 'second long password') and store.get('jerm').epoch == 1
    assert main(['user', 'remove', 'jerm']) == 2  # the last account stays
    assert "last account" in capsys.readouterr().err


def test_settings_page_renders_for_signed_in_user(api):
    for page in ('/inbox', '/galleries', '/gallery?rel=portfolio', '/shares', '/publish', '/settings'):
        r = api.c.get(page)
        assert r.status_code == 200 and b'admin.js' in r.data and b'name="csrf"' in r.data, page
