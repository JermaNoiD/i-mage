"""Gallery lifecycle: expiry rules, archive/restore round trips, zip downloads, and the admin's Outbox."""
import io
import os
import zipfile
from datetime import date, datetime, timedelta, timezone

import pytest

from i_mage.cli import main
from i_mage.config import Config
from i_mage.admin.app import Services, create_app
from i_mage.library import Library
from i_mage.lifecycle import (LifecycleError, archive_gallery, list_archives, restore_archive, status,
                              zip_stream)
from i_mage.shares import ShareStore
from test_admin import Api, csrf, setup_account

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def ago(**kw) -> str:
    return (NOW - timedelta(**kw)).isoformat()


def gal(library, rel='clients/smith', yaml=None):
    if yaml is not None:
        (library / rel / 'gallery.yaml').write_text(yaml)
    return Library(str(library)).gallery(rel)


@pytest.fixture
def store(tmp_path):
    return ShareStore(str(tmp_path / 'data'))


def st(library, store, yaml=None, action='outbox', grace=7, rel='clients/smith'):
    return status(gal(library, rel, yaml), store.all(), action, grace, NOW)


# ----- when does a gallery expire? -------------------------------------------------------------------

def test_private_gallery_without_shares_never_expires(library, store):
    assert st(library, store).state == 'ok'


def test_active_share_keeps_it(library, store):
    store.create('clients/smith', (NOW + timedelta(days=3)).isoformat())
    store.create('clients/smith', ago(days=30))
    assert st(library, store).state == 'ok'


def test_last_share_ending_starts_the_grace_period(library, store):
    store.create('clients/smith', ago(days=40))
    store.create('clients/smith', ago(days=2))  # the later one counts
    s = st(library, store)
    assert s.state == 'waiting' and s.reason == 'All 2 of its shares ended'
    assert s.due_at == NOW - timedelta(days=2) + timedelta(days=7)
    assert st(library, store, grace=1).state == 'due'


def test_revoked_share_ends_at_its_revocation(library, store):
    sh = store.create('clients/smith', None)  # never expires...
    sh.revoked = ago(days=10)  # ...but was revoked
    store.save(sh)
    s = st(library, store)
    assert s.state == 'due' and s.reason == 'Its share ended' and s.expired_at == NOW - timedelta(days=10)


def test_public_galleries_only_expire_by_date(library, store):
    store.create('portfolio', ago(days=30))
    assert st(library, store, rel='portfolio').state == 'ok'
    s = st(library, store, 'title: Portfolio\nvisibility: public\narchive_on: 2026-12-01\n', rel='portfolio')
    assert s.state == 'due' and s.reason == 'Archive date 2026-12-01'
    s = st(library, store, 'visibility: public\narchive_on: 2027-01-01\n', rel='portfolio')
    assert s.state == 'scheduled' and s.due_at == datetime(2027, 1, 8, tzinfo=timezone.utc)


def test_gallery_overrides_and_keep(library, store):
    store.create('clients/smith', ago(days=3))
    assert st(library, store, 'lifecycle: off\n').state == 'ok'
    assert st(library, store, 'grace_days: 0\n').state == 'due'
    s = st(library, store, 'grace_days: 0\nlifecycle: archive\n', action='off')
    assert (s.state, s.action) == ('due', 'archive')
    s = st(library, store, 'grace_days: 0\nhold_until: 2026-12-20\n')  # "Keep" in the Outbox: through Dec 20
    assert s.state == 'waiting' and s.due_at == datetime(2026, 12, 21, tzinfo=timezone.utc)


def test_restore_restarts_the_clock(library, store):
    store.create('clients/smith', ago(days=30))
    assert st(library, store, 'restored: 2026-12-01\n').state == 'ok'  # its old share ended before the restore
    store.create('clients/smith', ago(days=1))  # a new share since then, now ended
    assert st(library, store, 'restored: 2026-12-01\n').state == 'waiting'


def test_share_ending_on_the_restore_day_does_not_count(library, store):
    store.create('clients/smith', ago(hours=3))  # ended this morning, before today's restore
    assert st(library, store, 'restored: 2026-12-08\n').state == 'ok'


def test_bad_dates_are_refused(library):
    from i_mage.library import LibraryError
    with pytest.raises(LibraryError, match='archive_on must be a date'):
        gal(library, yaml='archive_on: next week\n')
    with pytest.raises(LibraryError, match='grace_days'):
        gal(library, yaml='grace_days: -1\n')


# ----- archive and restore ---------------------------------------------------------------------------

@pytest.mark.parametrize('fmt', ['folder', 'zip', 'tar'])
def test_archive_and_restore_round_trip(library, store, tmp_path, fmt):
    arch = tmp_path / 'archive'
    folder = library / 'clients' / 'smith'
    (folder / 'gallery.yaml').write_text('title: Smith Wedding\narchive_on: 2026-12-01\n')
    original = (folder / 'p1.jpg').read_bytes()
    sh = store.create('clients/smith', (NOW + timedelta(days=5)).isoformat())
    out = archive_gallery(str(library), str(arch), 'clients/smith', fmt, store, NOW, progress=lambda m: None)
    assert not folder.exists() and (library / 'portfolio').exists()  # the gallery left the library
    assert not (library / 'clients').exists()  # and its now-empty parent folder too
    assert store.get(sh.id).revoked  # its share ended
    expected = arch / '2026' / ('clients/smith' + ('' if fmt == 'folder' else '.' + fmt))
    assert out['path'] == str(expected) and expected.exists()
    [m] = list_archives(str(arch))
    assert (m['rel'], m['title'], m['photos'], m['format']) == ('clients/smith', 'Smith Wedding', 1, fmt)
    assert m['id'] == os.path.join('2026', 'clients', 'smith' + ('' if fmt == 'folder' else '.' + fmt))
    r = restore_archive(str(library), str(arch), m['id'], date(2026, 12, 9), progress=lambda m: None)
    assert r['rel'] == 'clients/smith' and (folder / 'p1.jpg').read_bytes() == original
    g = Library(str(library)).gallery('clients/smith')
    assert g.settings.title == 'Smith Wedding' and g.settings.restored == '2026-12-09' and not g.settings.archive_on
    assert list_archives(str(arch)) == [] and not (arch / '2026').exists()


def test_restore_never_overwrites(library, store, tmp_path):
    arch = tmp_path / 'archive'
    archive_gallery(str(library), str(arch), 'clients/smith', 'zip', store, NOW, progress=lambda m: None)
    (library / 'clients' / 'smith').mkdir(parents=True)  # a new gallery took the name meanwhile
    [m] = list_archives(str(arch))
    r = restore_archive(str(library), str(arch), m['id'], date(2026, 12, 9), progress=lambda m: None)
    assert r['rel'] == 'clients/smith (restored)'


def test_archive_ids_cannot_escape(library, tmp_path):
    (tmp_path / 'archive').mkdir()
    with pytest.raises(LifecycleError, match='no archive'):
        restore_archive(str(library), str(tmp_path / 'archive'), '../library/portfolio', date.today())


def test_archive_refuses_nested_galleries_and_needs_a_folder(library, store, tmp_path):
    (library / 'clients' / 'group.jpg').write_bytes((library / 'portfolio' / 'a_sdr.jpg').read_bytes())
    with pytest.raises(LifecycleError, match='folders inside'):
        archive_gallery(str(library), str(tmp_path / 'a'), 'clients', 'zip', store, NOW)
    with pytest.raises(LifecycleError, match='ARCHIVE_DIR'):
        archive_gallery(str(library), '', 'portfolio', 'zip', store, NOW)


def test_zip_stream_is_a_valid_zip(library):
    files = [(n, str(library / 'portfolio' / n)) for n in ('a_sdr.jpg', 'b_hdr.jpg')]
    data = b''.join(zip_stream(files, chunk=4096))
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.testzip() is None
        for name, path in files:
            assert zf.read(name) == open(path, 'rb').read()


def test_cli_archive_restore(library, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('LIBRARY_DIR', str(library))
    monkeypatch.setenv('DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.setenv('CONFIG_DIR', str(tmp_path / 'config'))
    monkeypatch.setenv('ARCHIVE_DIR', str(tmp_path / 'archive'))
    for var in ('S3_ENDPOINT', 'S3_BUCKET', 'S3_KEY', 'S3_SECRET'):
        monkeypatch.delenv(var, raising=False)
    assert main(['archive', 'portfolio', '--format', 'tar']) == 0
    assert main(['archives']) == 0
    out = capsys.readouterr().out
    assert '1 archived gallery' in out
    archive_id = [line.split()[-1] for line in out.splitlines() if line.endswith('.tar')][0]
    assert main(['restore', archive_id]) == 0
    assert (library / 'portfolio' / 'b_hdr.jpg').exists()


# ----- the admin --------------------------------------------------------------------------------------

@pytest.fixture
def outbox_api(tmp_path, library):
    for d in ('data', 'config'):
        (tmp_path / d).mkdir()
    cfg = Config(library_dir=str(library), data_dir=str(tmp_path / 'data'), config_dir=str(tmp_path / 'config'),
                 archive_dir=str(tmp_path / 'archive'))
    services = Services(cfg, start=False)
    app = create_app(cfg, services=services)
    app.config['TESTING'] = True
    client = app.test_client()
    setup_account(client, cfg.data_dir)
    services.shares.create('clients/smith', (datetime.now(timezone.utc) - timedelta(days=1)).isoformat())
    return Api(client), services, cfg


def test_outbox_lists_and_keeps(outbox_api):
    api, services, _ = outbox_api
    assert api.get('/api/outbox')['upcoming'][0]['rel'] == 'clients/smith'  # in its 7-day grace period
    api.send('PATCH', '/api/settings', {'values': {'lifecycle.grace_days': 0}})
    r = api.get('/api/outbox')
    assert [g['rel'] for g in r['due']] == ['clients/smith'] and r['due'][0]['photos'] == 1
    services._outbox_cache = None
    assert api.get('/api/status')['outbox'] == 1
    api.send('PATCH', '/api/gallery?rel=clients/smith', {'settings': {'grace_days': 3}})
    assert api.get('/api/outbox')['due'] == []  # the gallery's own grace period wins
    api.send('PATCH', '/api/gallery?rel=clients/smith', {'settings': {'grace_days': ''}})
    kept = api.send('POST', '/api/outbox/keep', {'rel': 'clients/smith'})
    assert kept['hold_until'] == (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()
    assert api.get('/api/outbox')['due'] == []
    g = api.get('/api/gallery?rel=clients/smith')
    assert g['lifecycle']['state'] == 'waiting' and g['archive_dir'] is True


def test_outbox_archive_job_and_restore(outbox_api):
    api, services, cfg = outbox_api
    job = api.send('POST', '/api/outbox/archive', {'rel': 'clients/smith', 'format': 'zip'})['job']
    assert job['kind'] == 'archive' and services.jobs.get(job['id']).args == [
        'archive', 'clients/smith', '--format', 'zip', '--no-publish']
    bad = api.c.post('/api/outbox/archive', json={'rel': 'clients/smith'}, headers={'X-CSRF-Token': csrf(api.c)})
    assert bad.status_code == 409  # already queued
    # run what the job would run, then restore through the API
    archive_gallery(cfg.library_dir, cfg.archive_dir, 'clients/smith', 'zip', services.shares,
                    datetime.now(timezone.utc), progress=lambda m: None)
    [m] = api.get('/api/outbox')['archives']
    job = api.send('POST', '/api/archive/restore', {'id': m['id']})['job']
    assert services.jobs.get(job['id']).args == ['restore', m['id']]


def test_outbox_delete_needs_the_name_and_inbox_returns_photos(outbox_api):
    api, services, cfg = outbox_api
    h = {'X-CSRF-Token': csrf(api.c)}
    assert api.c.post('/api/outbox/delete', json={'rel': 'clients/smith', 'confirm': 'yes'}, headers=h).status_code == 400
    r = api.send('POST', '/api/outbox/delete', {'rel': 'clients/smith', 'confirm': 'clients/smith'})
    assert r['photos'] == 1 and not os.path.exists(os.path.join(cfg.library_dir, 'clients', 'smith'))
    r = api.send('POST', '/api/outbox/inbox', {'rel': 'portfolio'})
    assert r['photos'] == 2 and not os.path.exists(os.path.join(cfg.library_dir, 'portfolio'))


def test_gallery_zip_download(outbox_api):
    api, _, cfg = outbox_api
    r = api.c.get('/api/gallery/zip?rel=portfolio')
    assert r.status_code == 200 and r.headers['Content-Disposition'] == 'attachment; filename="portfolio.zip"'
    with zipfile.ZipFile(io.BytesIO(r.data)) as zf:
        assert sorted(zf.namelist()) == ['a_sdr.jpg', 'b_hdr.jpg']


def test_auto_archive_sweep(outbox_api):
    api, services, _ = outbox_api
    assert services.lifecycle_sweep() == []  # default action is the Outbox
    api.send('PATCH', '/api/settings', {'values': {'lifecycle.grace_days': 0, 'lifecycle.action': 'archive',
                                                   'lifecycle.format': 'tar'}})
    [job] = services.lifecycle_sweep()
    assert job.args[:4] == ['archive', 'clients/smith', '--format', 'tar']
    assert services.lifecycle_sweep() == []  # not queued twice
    assert api.get('/api/outbox')['archiving'][0]['rel'] == 'clients/smith'
