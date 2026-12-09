"""Unlisted galleries, the admin's upload-concurrency setting, and gallery sizes."""
import os

from i_mage.cli import main
from test_admin import Api, api, app, cfg, csrf, services, setup_account  # noqa: F401
from test_site import env, read_tree  # noqa: F401


def test_unlisted_gallery_is_published_but_not_listed(env):
    (env['library'] / 'portfolio' / 'gallery.yaml').write_text('title: Portfolio\nvisibility: unlisted\n')
    (env['config'] / 'site.yaml').write_text('base_url: https://photos.example.com\n')
    assert main(['build', '--workers', '1']) == 0
    tree = read_tree(env['site'])
    page = tree['portfolio/index.html'].decode()
    assert '<meta name="robots" content="noindex">' in page  # search engines skip it
    assert any(k.startswith('r/') for k in tree)  # its photos are published
    home = tree['index.html'].decode()
    assert 'portfolio/' not in home and 'Nothing here yet' in home
    assert 'og:image" content="https://photos.example.com/r/' not in home  # its cover isn't the home card


def test_public_gallery_pages_stay_indexable(env):
    assert main(['build', '--workers', '1']) == 0
    tree = read_tree(env['site'])
    assert 'noindex' not in tree['portfolio/index.html'].decode()
    assert 'portfolio/' in tree['index.html'].decode()


def test_switching_between_public_and_unlisted_uploads_nothing_new(env):
    assert main(['build', '--workers', '1']) == 0
    before = {k for k in read_tree(env['site']) if k.startswith('r/')}
    (env['library'] / 'portfolio' / 'gallery.yaml').write_text('title: Portfolio\nvisibility: unlisted\n')
    assert main(['build', '--workers', '1']) == 0
    assert {k for k in read_tree(env['site']) if k.startswith('r/')} == before  # same image files, only pages change


def test_admin_unlisted_and_sizes(api, cfg):
    lib = cfg.library_dir
    r = api.send('POST', '/api/galleries', {'title': 'Proofs', 'rel': 'proofs', 'visibility': 'unlisted'})
    assert r['rel'] == 'proofs'
    with open(os.path.join(lib, 'proofs', 'a.jpg'), 'wb') as f:
        f.write(open(os.path.join(lib, 'portfolio', 'b_hdr.jpg'), 'rb').read())
    g = api.get('/api/gallery?rel=proofs')
    assert g['settings']['visibility'] == 'unlisted' and g['public_url'] == ''  # no base_url in this setup
    assert g['bytes'] == os.path.getsize(os.path.join(lib, 'proofs', 'a.jpg'))
    listing = {x['rel']: x for x in api.get('/api/galleries')['galleries']}
    assert listing['proofs']['visibility'] == 'unlisted'
    assert listing['portfolio']['bytes'] == sum(os.path.getsize(os.path.join(lib, 'portfolio', n))
                                                for n in os.listdir(os.path.join(lib, 'portfolio')) if n.endswith('.jpg'))
    bad = api.c.post('/api/galleries', json={'title': 'X', 'visibility': 'hidden'}, headers={'X-CSRF-Token': csrf(api.c)})
    assert bad.status_code == 400


def test_upload_concurrency_setting_reaches_jobs(api, services, monkeypatch):
    r = api.get('/api/settings')
    assert 'publish' in [s['id'] for s in r['schema']]
    assert r['values']['publish.workers'] == services.cfg.publish_workers  # default: PUBLISH_WORKERS
    assert api.send('PATCH', '/api/settings', {'values': {'publish.workers': 48}})['values']['publish.workers'] == 48
    assert services.jobs.env_hook() == {'PUBLISH_WORKERS': '48', 'SKIP_NAMES': ''}
    bad = api.c.patch('/api/settings', json={'values': {'publish.workers': 500}}, headers={'X-CSRF-Token': csrf(api.c)})
    assert bad.status_code == 400
