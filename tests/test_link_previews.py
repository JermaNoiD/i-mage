"""Link previews (Open Graph / Twitter cards): public pages, the logo fallback, and client shares."""
import html
import re

from PIL import Image

from i_mage.cli import main
from test_admin import Api, api, app, cfg, csrf, services, setup_account  # noqa: F401
from test_shares import create
from test_site import env, read_tree  # noqa: F401


def meta(page: str) -> dict:
    out = {}
    for m in re.finditer(r'<meta (?:property|name)="([^"]+)" content="([^"]*)">', page):
        out.setdefault(m.group(1), html.unescape(m.group(2)))
    return out


def links(page: str) -> dict:
    return {m.group(1): m.group(2) for m in re.finditer(r'<link rel="([^"]+)" href="([^"]+)">', page)}


def site_yaml(env, text):
    (env['config'] / 'site.yaml').write_text('base_url: https://photos.example.com\n' + text)


def png_logo(env, name='logo.png', size=(300, 120)):
    Image.new('RGBA', size, (200, 180, 120, 255)).save(env['config'] / 'assets' / name)


def test_gallery_page_has_a_full_large_card(env):
    png_logo(env)
    site_yaml(env, 'title: Jermanoid\nloading:\n  logo: logo.png\n')
    assert main(['build', '--workers', '1']) == 0
    tree = read_tree(env['site'])
    page = tree['portfolio/index.html'].decode()
    m = meta(page)
    assert m['og:title'] == m['twitter:title'] == 'Portfolio · Jermanoid'
    assert m['og:url'] == 'https://photos.example.com/portfolio/'
    assert m['twitter:card'] == 'summary_large_image'
    img = m['og:image']
    assert img.startswith('https://photos.example.com/r/') and img == m['twitter:image']
    w, h = int(m['og:image:width']), int(m['og:image:height'])
    rel = img[len('https://photos.example.com/'):]
    assert rel in tree and Image.open(__import__('io').BytesIO(tree[rel])).size == (w, h)  # dimensions are true
    assert m['og:image:type'] == 'image/jpeg' and m['og:image:alt']
    assert m['theme-color'] == '#d2b47c'  # the dark theme's accent
    icons = links(page)
    assert icons['icon'].startswith('../assets/u/') and icons['icon'].endswith('-logo.png')
    assert icons['apple-touch-icon'] == icons['icon']


def test_pages_without_a_cover_fall_back_to_the_logo(env):
    png_logo(env)
    site_yaml(env, 'title: Jermanoid\nloading:\n  logo: logo.png\n')
    (env['library'] / 'portfolio' / 'gallery.yaml').write_text('title: Portfolio\nvisibility: private\n')
    assert main(['build', '--workers', '1']) == 0
    tree = read_tree(env['site'])
    for key in ('index.html', '404.html'):
        m = meta(tree[key].decode())
        assert m['twitter:card'] == 'summary', key  # small card: a logo, not a photo
        assert re.fullmatch(r'https://photos\.example\.com/assets/u/[0-9a-f]+-logo\.png', m['og:image']), key
        assert (m['og:image:width'], m['og:image:height'], m['og:image:type']) == ('300', '120', 'image/png')
        assert m['og:image'][len('https://photos.example.com/'):] in tree


def test_svg_logo_is_an_icon_but_never_a_preview_image(env):
    (env['config'] / 'assets' / 'logo.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"/>')
    site_yaml(env, 'loading:\n  logo: logo.svg\n')
    (env['library'] / 'portfolio' / 'gallery.yaml').write_text('title: Portfolio\nvisibility: private\n')
    assert main(['build', '--workers', '1']) == 0
    page = read_tree(env['site'])['index.html'].decode()
    assert 'og:image' not in meta(page) and meta(page)['twitter:card'] == 'summary'
    assert links(page)['icon'].endswith('-logo.svg') and 'apple-touch-icon' not in links(page)


def test_custom_css_accent_wins_and_no_base_url_means_no_picture(env):
    (env['config'] / 'custom.css').write_text(':root { --accent: #3366ff; }\n')
    (env['config'] / 'site.yaml').write_text('custom_css: custom.css\n')  # no base_url
    assert main(['build', '--workers', '1']) == 0
    m = meta(read_tree(env['site'])['portfolio/index.html'].decode())
    assert m['theme-color'] == '#3366ff' and 'og:image' not in m and 'og:url' not in m


def test_share_shows_a_branded_card_by_default(env, capsys):
    png_logo(env)
    site_yaml(env, 'title: Jermanoid\nloading:\n  logo: logo.png\n')
    share_id, _ = create(env, capsys, '--title', 'Smith Wedding Secret')
    assert main(['build', '--workers', '1']) == 0
    tree = read_tree(env['site'] / 'shares')
    page = tree[f'{share_id}/index.html'].decode()
    m = meta(page)
    assert m['og:title'] == 'Private gallery · Jermanoid'
    assert 'shared a private photo gallery' in m['og:description']
    assert re.fullmatch(r'https://photos\.example\.com/shares/_app/u/[0-9a-f]+-logo\.png', m['og:image'])
    assert m['og:image'][len('https://photos.example.com/shares/'):] in tree
    assert 'Smith Wedding' not in page and 'smith' not in page.lower()  # nothing about the gallery leaks
    assert f'{share_id}/preview.jpg' not in tree


def test_share_preview_opt_in_publishes_title_and_cover_only_while_active(env, capsys):
    site_yaml(env, 'title: Jermanoid\n')
    share_id, _ = create(env, capsys, '--title', 'Smith Wedding', '--preview')
    assert main(['build', '--workers', '1']) == 0
    tree = read_tree(env['site'] / 'shares')
    m = meta(tree[f'{share_id}/index.html'].decode())
    assert m['og:title'] == 'Smith Wedding' and m['twitter:card'] == 'summary_large_image'
    assert m['og:image'] == f'https://photos.example.com/shares/{share_id}/preview.jpg'
    img = Image.open(__import__('io').BytesIO(tree[f'{share_id}/preview.jpg']))
    assert img.size == (int(m['og:image:width']), int(m['og:image:height'])) and img.size[0] <= 1200
    # turned off again: back to the branded card, and the picture is gone
    assert main(['share', 'update', share_id, '--no-preview', '--no-publish']) == 0
    assert main(['build', '--workers', '1']) == 0
    tree = read_tree(env['site'] / 'shares')
    assert f'{share_id}/preview.jpg' not in tree
    assert meta(tree[f'{share_id}/index.html'].decode())['og:title'] == 'Private gallery · Jermanoid'
    # an ended share never keeps it
    assert main(['share', 'update', share_id, '--preview', '--no-publish']) == 0
    assert main(['share', 'revoke', share_id, '--no-publish']) == 0
    assert main(['build', '--workers', '1']) == 0
    tree = read_tree(env['site'] / 'shares')
    assert f'{share_id}/preview.jpg' not in tree and 'Smith' not in tree[f'{share_id}/index.html'].decode()


def test_admin_share_preview_flag(api, cfg):
    import os
    os.makedirs(os.path.join(cfg.library_dir, 'clients', 'smith'), exist_ok=True)
    r = api.send('POST', '/api/shares', {'gallery': 'clients/smith', 'preview': True})
    sid = r['share']['id']
    assert r['share']['preview'] is True
    assert api.send('PATCH', f'/api/shares/{sid}', {'preview': False})['share']['preview'] is False
    bad = api.c.patch(f'/api/shares/{sid}', json={'preview': 'yes'}, headers={'X-CSRF-Token': csrf(api.c)})
    assert bad.status_code == 400
