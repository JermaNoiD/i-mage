"""Quick share: Inbox photos -> a new private gallery + a share link, in one step."""
import os

from conftest import make_sdr_jpeg
from test_admin import Api, api, app, cfg, csrf, services, setup_account  # noqa: F401


def _inbox(api):
    return [{'area': p['area'], 'rel': p['rel']} for b in api.get('/api/inbox')['batches'] for p in b['photos']]


def _upload(api, n=3):
    batch = api.post('/api/inbox/batches', {})['batch']
    for i in range(n):
        api.upload(f'q{i}.jpg', make_sdr_jpeg(300 + i, 200), batch)
    return _inbox(api)


def test_quick_share_makes_a_private_gallery_and_a_share(api, cfg, services):
    photos = _upload(api)
    r = api.post('/api/quickshare', {'photos': photos[:2], 'gallery_title': 'Smith Family', 'expires': '14d',
                                     'title': 'For the Smiths', 'downloads': 'yes'})
    assert r['gallery'] == 'shared/smith-family' and len(r['moved']['moved']) == 2
    g = api.get('/api/gallery?rel=shared/smith-family')
    assert g['title'] == 'Smith Family' and g['settings']['visibility'] == 'private' and len(g['photos']) == 2
    sh = r['share']
    assert sh['gallery'] == 'shared/smith-family' and sh['title'] == 'For the Smiths' and sh['downloads'] == 'yes'
    assert sh['status'] == 'active' and sh['expires']
    assert len(_inbox(api)) == 1  # the third photo stayed in the Inbox
    # the same name again gets its own folder
    r = api.post('/api/quickshare', {'photos': _inbox(api), 'gallery_title': 'Smith Family'})
    assert r['gallery'] == 'shared/smith-family-2'


def test_quick_share_checks_everything_before_moving(api, cfg):
    photos = _upload(api, 1)
    h = {'X-CSRF-Token': csrf(api.c)}
    for bad, msg in (({'gallery_title': ''}, 'name'), ({'gallery_title': 'X', 'password': 'short'}, '8 characters'),
                     ({'gallery_title': 'X', 'expires': 'someday'}, ''), ({'gallery_title': 'X', 'downloads': 'maybe'}, 'downloads')):
        r = api.c.post('/api/quickshare', json=dict(bad, photos=photos), headers=h)
        assert r.status_code == 400 and msg in r.get_json()['error'], (bad, r.get_json())
    assert _inbox(api) == photos and not os.path.exists(os.path.join(cfg.library_dir, 'shared'))


def test_quick_share_only_takes_inbox_photos(api, cfg):
    h = {'X-CSRF-Token': csrf(api.c)}
    r = api.c.post('/api/quickshare', json={'photos': [{'area': 'library', 'rel': 'portfolio/a_sdr.jpg'}],
                                            'gallery_title': 'X'}, headers=h)
    assert r.status_code == 400 and 'Inbox' in r.get_json()['error']
    assert os.path.exists(os.path.join(cfg.library_dir, 'portfolio', 'a_sdr.jpg'))


def test_quick_share_custom_folder(api, cfg):
    photos = _upload(api, 1)
    r = api.post('/api/quickshare', {'photos': photos, 'gallery_title': 'Proofs', 'rel': 'clients/jones/proofs'})
    assert r['gallery'] == 'clients/jones/proofs'
    assert os.path.exists(os.path.join(cfg.library_dir, 'clients', 'jones', 'proofs', 'q0.jpg'))


def test_published_gallery_photos_have_direct_links(api, cfg):
    with open(os.path.join(cfg.config_dir, 'site.yaml'), 'w') as f:
        f.write('base_url: https://photos.example.com\n')
    g = api.get('/api/gallery?rel=portfolio')  # public
    assert sorted(p['link'] for p in g['photos']) == ['https://photos.example.com/portfolio/#a-sdr',
                                                       'https://photos.example.com/portfolio/#b-hdr']
    assert all('link' not in p for p in api.get('/api/gallery?rel=clients/smith')['photos'])  # private: none
