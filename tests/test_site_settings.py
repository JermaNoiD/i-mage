"""Editing site.yaml from the admin: validation, hand-edit safety, assets, custom CSS, preview."""
import io
import os
import time

import pytest
import yaml

from conftest import make_sdr_jpeg
from i_mage.site_config import SiteConfig
from i_mage.site_settings import SiteSettings
from test_admin import Api, api, app, cfg, csrf, services, setup_account  # noqa: F401

SVG = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>'
WOFF2 = b'wOF2' + b'\0' * 60
PNG = b'\x89PNG\r\n\x1a\n' + b'\0' * 60


def put_asset(api, name, data, kind, status=200):
    r = api.c.put('/api/site/assets', query_string={'name': name, 'kind': kind}, data=data,
                  headers={'X-CSRF-Token': csrf(api.c)}, content_type='application/octet-stream')
    assert r.status_code == status, r.data
    return r.get_json()


def test_site_state_defaults(api, cfg):
    r = api.get('/api/site')
    assert r['values']['title'] == 'Photos' and r['values']['theme'] == 'dark' and r['values']['loading.hold'] == 1.2
    assert r['themes'] == ['dark', 'light'] and r['writable'] and r['version'] == 'none' and r['error'] == ''
    assert [s['id'] for s in r['schema']] == ['site-general', 'site-look', 'site-loading', 'site-shares', 'site-watermark']
    assert not os.path.exists(os.path.join(cfg.config_dir, 'site.yaml'))


def test_save_writes_valid_site_yaml(api, cfg):
    v = api.get('/api/site')['version']
    r = api.send('PATCH', '/api/site', {'version': v, 'values': {
        'title': 'Jermanoid Photography', 'base_url': 'https://photos.example.com/', 'loading.text': 'JERMANOID',
        'loading.background': '#101010', 'loading.hold': 2, 'shares.expires_days': 14, 'show_exif': False}})
    assert r['values']['title'] == 'Jermanoid Photography' and r['values']['base_url'] == 'https://photos.example.com'
    path = os.path.join(cfg.config_dir, 'site.yaml')
    text = open(path).read()
    assert text.startswith('# Site settings')
    raw = yaml.safe_load(text)
    assert raw['loading'] == {'text': 'JERMANOID', 'background': '#101010', 'hold': 2}
    assert raw['shares'] == {'expires_days': 14} and raw['show_exif'] is False
    site = SiteConfig.load(cfg.config_dir)  # what a build reads
    assert site.loading.hold == 2 and site.shares.expires_days == 14
    assert api.get('/api/status')['state']['unpublished']
    # a second save keeps a backup of the first
    api.send('PATCH', '/api/site', {'version': r['version'], 'values': {'footer': '© 2026'}})
    assert 'footer' not in yaml.safe_load(open(path + '.bak').read())


@pytest.mark.parametrize('values, message', [
    ({'loading.background': 'red;}body{display:none'}, 'loading.background must be a CSS colour'),
    ({'base_url': 'javascript:alert(1)'}, 'base_url must look like'),
    ({'theme': 'nope'}, "theme 'nope' is not built in"),
    ({'loading.font': 'x;}</style><script>'}, 'loading.font must be a font name'),
    ({'loading.logo': 'missing.svg'}, 'does not exist'),
    ({'loading.logo': '../../etc/passwd'}, 'must be a path inside assets'),
    ({'loading.hold': 99}, 'between 0 and 10'),
    ({'shares.expires_days': -1}, 'between 0 and 3650'),
    ({'nope': 1}, 'unknown site setting'),
])
def test_bad_values_are_refused_and_nothing_is_written(api, cfg, values, message):
    r = api.send('PATCH', '/api/site', {'values': values}, status=400)
    assert message in r['error'], r['error']
    assert not [n for n in os.listdir(cfg.config_dir) if 'site.yaml' in n]  # no file, no leftover draft


def test_hand_edits_are_never_overwritten(api, cfg):
    path = os.path.join(cfg.config_dir, 'site.yaml')
    open(path, 'w').write('title: By hand\n')
    v = api.get('/api/site')['version']
    time.sleep(0.01)
    open(path, 'w').write('title: By hand again\ntheme: light\n')
    r = api.send('PATCH', '/api/site', {'version': v, 'values': {'footer': 'x'}}, status=400)
    assert 'changed since this page loaded' in r['error']
    assert open(path).read() == 'title: By hand again\ntheme: light\n'
    r = api.send('PATCH', '/api/site', {'version': api.get('/api/site')['version'], 'values': {'footer': 'x'}})
    assert r['values']['theme'] == 'light' and r['values']['title'] == 'By hand again'  # unrelated keys kept


def test_broken_site_yaml_is_shown_not_fatal(api, cfg):
    open(os.path.join(cfg.config_dir, 'site.yaml'), 'w').write('theme: [oops\n')
    r = api.get('/api/site')
    assert 'not valid YAML' in r['error'] and r['themes'] == ['dark', 'light']


def test_assets_fonts_and_logo(api, cfg):
    assert put_asset(api, 'logo.svg', SVG, 'image')['name'] == 'logo.svg'
    assert put_asset(api, 'logo.svg', SVG, 'image')['name'] == 'logo-2.svg'  # never overwrites
    assert put_asset(api, '../../x.png', PNG, 'image')['name'] == 'x.png'
    assert 'not a valid SVG' in put_asset(api, 'evil.svg', b'<html><script>alert(1)</script>', 'image', 400)['error']
    assert 'expected' in put_asset(api, 'x.exe', b'MZ', 'image', 400)['error']
    assert 'not a valid WOFF2' in put_asset(api, 'f.woff2', PNG, 'font', 400)['error']
    font = put_asset(api, 'Cormorant-Regular.woff2', WOFF2, 'font')
    assert font['name'] == 'fonts/Cormorant-Regular.woff2'
    assert [a['name'] for a in font['assets']['fonts']] == ['fonts/Cormorant-Regular.woff2']
    v = api.get('/api/site')['version']
    r = api.send('PATCH', '/api/site', {'version': v, 'values': {'loading.logo': 'logo.svg', 'loading.font': 'Cormorant'},
                                        'fonts': [{'family': 'Cormorant', 'file': 'fonts/Cormorant-Regular.woff2',
                                                   'weight': '400', 'style': 'normal'}]})
    assert r['fonts'] == [{'family': 'Cormorant', 'file': 'fonts/Cormorant-Regular.woff2', 'weight': '400', 'style': 'normal'}]
    assert yaml.safe_load(open(os.path.join(cfg.config_dir, 'site.yaml')))['fonts'] == [
        {'family': 'Cormorant', 'file': 'fonts/Cormorant-Regular.woff2'}]
    assert 'in use' in api.send('DELETE', '/api/site/assets?name=logo.svg', status=400)['error']
    assert 'in use' in api.send('DELETE', '/api/site/assets?name=fonts/Cormorant-Regular.woff2', status=400)['error']
    api.send('DELETE', '/api/site/assets?name=logo-2.svg')
    assert api.send('DELETE', '/api/site/assets?name=../site.yaml', status=400)['error']
    generic = api.send('PATCH', '/api/site', {'version': r['version'], 'fonts': [{'family': 'Serif', 'file': 'fonts/Cormorant-Regular.woff2'}]}, status=400)
    assert 'built-in CSS font keyword' in generic['error']
    bad_font = api.send('PATCH', '/api/site', {'version': r['version'], 'fonts': [{'family': 'X', 'file': 'logo.svg'}]}, status=400)
    assert '.woff2' in bad_font['error']
    # the admin can show uploaded assets; SVGs get a sandbox so they can't run script
    resp = api.c.get('/site-assets/logo.svg')
    assert resp.status_code == 200 and 'sandbox' in resp.headers['Content-Security-Policy']
    assert api.c.get('/site-assets/../site.yaml').status_code == 404
    assert app_client_signed_out(api).get('/site-assets/logo.svg').status_code in (302, 401)


def app_client_signed_out(api):
    return api.c.application.test_client()


def test_custom_css(api, cfg):
    v = api.get('/api/site')['version']
    r = api.send('PATCH', '/api/site', {'version': v, 'css': ':root { --accent: #c9a96e; }\n'})
    assert r['css'] == ':root { --accent: #c9a96e; }\n' and r['css_file'] == 'custom.css'
    assert open(os.path.join(cfg.config_dir, 'custom.css')).read() == ':root { --accent: #c9a96e; }\n'
    assert SiteConfig.load(cfg.config_dir).custom_css == 'custom.css'
    big = api.send('PATCH', '/api/site', {'version': r['version'], 'css': 'a{}' * 100000}, status=400)
    assert '200 KB' in big['error']


def test_read_only_config(api, cfg):
    os.chmod(cfg.config_dir, 0o555)
    try:
        r = api.get('/api/site')
        assert r['writable'] is False
        assert 'read-only' in api.send('PATCH', '/api/site', {'values': {'title': 'x'}}, status=400)['error']
        assert 'read-only' in put_asset(api, 'logo.svg', SVG, 'image', 400)['error']
    finally:
        os.chmod(cfg.config_dir, 0o755)


def test_site_page_and_preview_route(api, services, cfg):
    page = api.c.get('/site')
    assert page.status_code == 200 and b'data-site-form' in page.data
    assert api.c.get('/preview/').status_code == 302  # nothing built yet
    job = api.post('/api/site/preview')['job']
    assert job['kind'] == 'preview'
    d = services.preview_dir
    os.makedirs(os.path.join(d, 'portfolio'))
    open(os.path.join(d, 'index.html'), 'w').write('<h1>home</h1>')
    open(os.path.join(d, 'portfolio', 'index.html'), 'w').write('<h1>portfolio</h1>')
    open(os.path.join(d, '404.html'), 'w').write('<h1>missing</h1>')
    r = api.c.get('/preview/')
    assert r.status_code == 200 and b'home' in r.data and "'unsafe-inline'" in r.headers['Content-Security-Policy']
    assert api.c.get('/preview/portfolio').status_code == 302
    assert b'portfolio' in api.c.get('/preview/portfolio/').data
    r = api.c.get('/preview/nope.jpg')
    assert r.status_code == 404 and b'missing' in r.data
    assert api.c.get('/preview/../../data/admin/users.json').status_code == 404
    assert app_client_signed_out(api).get('/preview/').status_code in (302, 401)


def test_preview_goes_stale_when_settings_change(api, services):
    d = services.preview_dir
    os.makedirs(d, exist_ok=True)
    index = os.path.join(d, 'index.html')
    open(index, 'w').write('<h1>home</h1>')
    newest = max((os.path.getmtime(os.path.join(r, f)) for r, _, fs in os.walk(os.path.dirname(services.site.path))
                  for f in fs), default=0)
    os.utime(index, (newest + 10, newest + 10))
    p = api.get('/api/site')['preview']
    assert p['built'] and not p['stale']
    os.utime(index, (newest - 10, newest - 10))  # settings saved after the last preview build
    assert api.get('/api/site')['preview']['stale']


def test_admin_branding_name_and_logo(api, services):
    assert b'I-Mage' in api.c.get('/settings').data and b'brand-mark' in api.c.get('/settings').data
    assert api.c.get('/brand-logo').status_code == 404  # nothing chosen: the hat
    assert b'favicon.svg' in api.c.get('/settings').data  # ...as the favicon too
    api.c.patch('/api/settings', json={'values': {'branding.name': 'JermaNoiD Studio'}},
                headers={'X-CSRF-Token': csrf(api.c)})
    page = api.c.get('/inbox').data
    assert b'JermaNoiD Studio' in page and b'JermaNoiD Studio admin</title>' in page
    folder = os.path.join(os.path.dirname(services.site.path), 'assets')
    os.makedirs(folder, exist_ok=True)
    open(os.path.join(folder, 'mark.png'), 'wb').write(b'\x89PNG fake')
    assert 'mark.png' in api.get('/api/settings')['images']
    api.c.patch('/api/settings', json={'values': {'branding.logo': 'mark.png'}}, headers={'X-CSRF-Token': csrf(api.c)})
    page = api.c.get('/inbox').data
    assert b'class="brand-logo"' in page and b'brand-mark' not in page
    assert b'<link rel="icon" href="/brand-logo?v=' in page and b'favicon.svg' not in page
    signed_out = app_client_signed_out(api)
    assert signed_out.get('/brand-logo').data == b'\x89PNG fake'  # shown on the sign-in page
    assert signed_out.get('/site-assets/mark.png').status_code in (302, 401)  # other assets stay private
    os.remove(os.path.join(folder, 'mark.png'))
    assert b'brand-mark' in api.c.get('/inbox').data  # logo deleted: back to the hood
