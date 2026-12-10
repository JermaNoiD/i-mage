"""The public site: static HTML + content-addressed renditions, generated from the PUBLIC galleries only.

Object layout (relative to the site root, the same on disk and in the bucket):

  index.html                      home: one card per public gallery
  <gallery-slug>/index.html       a gallery (grid + viewer); nested slugs nest folders
  assets/site-<hash>.css          theme + fonts + custom CSS, one file
  assets/<name>-<hash>.js
  assets/u/<hash>-<file>          logo / font files from <config>/assets
  r/<photo key>-<pipeline>/…      renditions and zoom tiles (never change once written)
  .i-mage-site                    marker: this prefix is managed by I-Mage (pruning refuses without it)

Every link is relative, so the site works at a domain root, under a path prefix, or from a folder.
Output is deterministic: the same library and settings produce identical bytes (no timestamps), so a
publish only uploads what changed.
"""
from __future__ import annotations

import hashlib
import html
import json
import mimetypes
import os
import re
from dataclasses import dataclass, field

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import __version__
from .formats import read_xmp
from .library import Gallery, Library, Photo, slugify
from .renditions import RenditionStore
from .site_config import SiteConfig

HERE = os.path.join(os.path.dirname(__file__), 'site')
MARKER = '.i-mage-site'
IMMUTABLE = 'public, max-age=31536000, immutable'
REVALIDATE = 'public, max-age=0, must-revalidate'
PROTECTED_PREFIXES = ('shares/',)  # owned by encrypted shares (step 3), never pruned by the site


@dataclass
class Obj:
    """One file of the site: from a path on disk or from bytes."""
    key: str
    ctype: str
    cache: str
    path: str | None = None
    data: bytes | None = None
    _size: int | None = None
    _md5: str | None = None
    unit: tuple | None = field(default=None, repr=False, compare=False)  # (id, group, label): publish's change map

    @property
    def immutable(self) -> bool:
        return self.cache == IMMUTABLE

    @property
    def size(self) -> int:
        if self._size is None:
            self._size = len(self.data) if self.data is not None else os.path.getsize(self.path or '')
        return self._size

    @property
    def md5(self) -> str:
        if self._md5 is None:
            h = hashlib.md5()
            if self.data is not None:
                h.update(self.data)
            else:
                with open(self.path or '', 'rb') as f:
                    for chunk in iter(lambda: f.read(1 << 20), b''):
                        h.update(chunk)
            self._md5 = h.hexdigest()
        return self._md5

    def read(self) -> bytes:
        if self.data is not None:
            return self.data
        with open(self.path or '', 'rb') as f:
            return f.read()

    @property
    def publishable_path(self) -> str | None:
        """A file whose bytes ARE this object (safe to link/stream as is), else None: use read().
        Subclasses that transform their source (encryption) must return None."""
        return self.path if self.data is None else None


def _asset_label(key: str) -> str:
    """'assets/site-3cb4c2446e.css' -> 'Styles'; fonts and logos keep their own names."""
    base = key.rsplit('/', 1)[-1]
    if base.endswith('.css'):
        return 'Styles'
    if base.endswith('.js'):
        return f"{base.rsplit('-', 1)[0].replace('-', ' ').capitalize()} script"
    return base.split('-', 1)[-1] if '/u/' in key else base


def _ctype(name: str) -> str:
    ext = name.rsplit('.', 1)[-1].lower()
    return {'html': 'text/html; charset=utf-8', 'css': 'text/css; charset=utf-8', 'js': 'text/javascript; charset=utf-8',
            'json': 'application/json', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'svg': 'image/svg+xml',
            'woff2': 'font/woff2', 'woff': 'font/woff', 'ttf': 'font/ttf', 'otf': 'font/otf', 'png': 'image/png',
            'webp': 'image/webp', 'gif': 'image/gif', 'avif': 'image/avif'}.get(ext) \
        or mimetypes.guess_type(name)[0] or 'application/octet-stream'


def _short_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:10]


def photo_text(path: str) -> tuple[str, str]:
    """Title and caption written by Lightroom/Phocus/Capture One into the photo's XMP (dc:title, dc:description)."""
    xmp = read_xmp(path)
    if not xmp:
        return '', ''

    def alt(tag):
        m = re.search(rf'<dc:{tag}>\s*<rdf:Alt>\s*<rdf:li[^>]*>(.*?)</rdf:li>', xmp, re.S)
        return html.unescape(m.group(1)).strip() if m else ''
    return alt('title'), alt('description')


def _fmt_exif(x: dict) -> list[tuple[str, str]]:
    out = []
    make, model = str(x.get('make') or ''), str(x.get('model') or '')
    camera = model if model.lower().startswith(make.lower().split(' ')[0]) or not make else f'{make} {model}'
    if camera.strip():
        out.append(('Camera', camera.strip()))
    if x.get('lens'):
        out.append(('Lens', str(x['lens'])))
    exposure = []
    if x.get('focal_length'):
        exposure.append(f'{float(x["focal_length"]):g} mm')
    if x.get('aperture'):
        exposure.append(f'f/{float(x["aperture"]):g}')
    if x.get('shutter'):
        t = float(x['shutter'])
        exposure.append(f'1/{round(1 / t)} s' if 0 < t < 1 else f'{t:g} s')
    if x.get('iso'):
        try:
            exposure.append(f'ISO {int(float(x["iso"]))}')
        except (TypeError, ValueError):
            pass
    if exposure:
        out.append(('Exposure', ' · '.join(exposure)))
    taken = str(x.get('taken') or '')
    m = re.match(r'(\d{4}):(\d{2}):(\d{2})', taken)
    if m:
        months = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12:
            out.append(('Taken', f'{d} {months[mo - 1]} {y}'))
    return out


def photo_id(name: str, ids: set) -> str:
    """A photo's id in its gallery page's address (`/<gallery>/#<id>`), from its file name. `ids` holds the ids
    already used in the gallery (in gallery order); the admin uses this too, so its links match the site."""
    base = slugify(os.path.splitext(name)[0])
    pid, n = base, 2
    while pid in ids:
        pid, n = f'{base}-{n}', n + 1
    ids.add(pid)
    return pid


class SiteBuilder:
    def __init__(self, site: SiteConfig, library: Library, store: RenditionStore):
        self.site = site
        self.library = library
        self.store = store
        self.env = Environment(loader=FileSystemLoader(os.path.join(HERE, 'templates')),
                               autoescape=select_autoescape(['html']), trim_blocks=True, lstrip_blocks=True,
                               keep_trailing_newline=True)

    def public_galleries(self) -> list[Gallery]:
        """Every gallery the site publishes: public (on the home page) and unlisted (only by its address)."""
        return [g for g in self.library.galleries() if g.published and g.photos]

    def public_photos(self) -> list[Photo]:
        return [p for g in self.public_galleries() for p in g.photos]

    def watermark_for(self, gallery: Gallery):
        """The site's watermark if this gallery turns it on, else None."""
        return self.site.watermark_spec() if gallery.settings.watermark else None

    def render_jobs(self, galleries: list[Gallery]) -> dict:
        """{photo path: watermark or None} for everything these galleries publish."""
        jobs: dict = {}
        for g in galleries:
            wm = self.watermark_for(g)
            for p in g.photos:
                jobs.setdefault(p.path, wm)
        return jobs

    # ----- assets -----------------------------------------------------------------------------------

    def _assets(self, objects: dict[str, Obj], prefix: str = 'assets/', extra_js: tuple = ()) -> dict:
        """Theme CSS, scripts and user files under prefix; returns their keys for the templates."""
        def add(key, data, ctype=None):
            objects[key] = Obj(key, ctype or _ctype(key), IMMUTABLE, data=data)
            return key

        urls = {}
        user = {}
        files = [f.file for f in self.site.fonts] + ([self.site.loading.logo] if self.site.loading.logo else [])
        for rel in files:
            data = open(self.site.asset(rel), 'rb').read()
            user[rel] = add(f'{prefix}u/{_short_hash(data)}-{os.path.basename(rel)}', data)
        css = [open(os.path.join(HERE, 'static', 'site.css'), encoding='utf-8').read(),
               open(self.site.theme_file(), encoding='utf-8').read()]
        for font in self.site.fonts:
            fmt = {'woff2': 'woff2', 'woff': 'woff', 'ttf': 'truetype', 'otf': 'opentype'}[font.file.rsplit('.', 1)[1].lower()]
            css.append(f'@font-face{{font-family:"{font.family}";src:url("u/{os.path.basename(user[font.file])}") '
                       f'format("{fmt}");font-weight:{font.weight};font-style:{font.style};font-display:swap}}')
        if self.site.custom_css:
            css.append(open(os.path.join(self.site.config_dir, self.site.custom_css), encoding='utf-8').read())
        css_bytes = '\n'.join(css).encode()
        urls['css'] = add(f'{prefix}site-{_short_hash(css_bytes)}.css', css_bytes)
        for name in ('intro', 'gallery') + tuple(extra_js):
            data = open(os.path.join(HERE, 'static', f'{name}.js'), 'rb').read()
            urls[name.replace('-', '_')] = add(f'{prefix}{name}-{_short_hash(data)}.js', data)
        urls['logo'] = user.get(self.site.loading.logo, '')
        return urls

    # ----- photos ----------------------------------------------------------------------------------

    @staticmethod
    def publish_folder(key: str, manifest: dict) -> str:
        """r/<content key>-<settings hash>/: changes whenever the renditions' bytes could change."""
        return f'r/{key}-{hashlib.sha256(manifest["pipeline"].encode()).hexdigest()[:8]}/'

    def _photo_objects(self, key: str, manifest: dict, objects: dict[str, Obj], label: tuple = ('', '')) -> str:
        """Add a photo's renditions + tiles; returns its folder in the site. `label`: (gallery, photo name)."""
        folder = self.publish_folder(key, manifest)
        src = self.store.folder(key)
        for dirpath, _dirs, files in os.walk(src):
            for name in files:
                if not name.endswith('.jpg'):
                    continue  # manifest.json stays private: it holds the source file name
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, src).replace(os.sep, '/')
                prev = objects.get(folder + rel)  # a photo in two galleries counts for the first
                objects[folder + rel] = Obj(folder + rel, 'image/jpeg', IMMUTABLE, path=full,
                                            unit=prev.unit if prev else (folder, *label))
        return folder

    def _photo_entry(self, photo: Photo, ids: set, watermark=None) -> dict:
        content = self.store.key_for(photo.path)
        key = self.store.variant(content, watermark)  # the rendition folder (watermarked variant or plain)
        m = self.store.manifest(key)
        if not m or not self.store.is_current(key):
            raise RuntimeError(f'{photo.path}: renditions missing or outdated (run render first)')
        pid = photo_id(photo.name, ids)
        title, caption = photo_text(photo.path)
        return {'key': key, 'content_key': content, 'manifest': m, 'id': pid, 'title': title, 'caption': caption,
                'name': photo.name}

    # ----- pages -----------------------------------------------------------------------------------

    def build(self) -> dict[str, Obj]:
        objects: dict[str, Obj] = {}
        assets = self._assets(objects)
        galleries = self.public_galleries()
        cards = []
        for g in galleries:
            ids: set = set()
            wm = self.watermark_for(g)
            entries = [self._photo_entry(p, ids, wm) for p in g.photos]
            photos = []
            for e in entries:
                entry = self.photo_json(e)
                entry['p'] = self._photo_objects(e['key'], e['manifest'], objects, (g.title, e['name']))
                photos.append(entry)
            cover = next((p for p, e in zip(photos, entries) if g.cover and e['name'] == g.cover.name), photos[0])
            cards.append({'gallery': g, 'photos': photos, 'cover': cover})
        for card in cards:
            g = card['gallery']
            depth = len(g.slug.split('/'))
            objects[f'{g.slug}/index.html'] = self._page('gallery.html', f'{g.slug}/index.html', '../' * depth, assets,
                                                         gallery=g, photos=card['photos'], cover=card['cover'],
                                                         data=self._data(card['photos']))
        listed = [c for c in cards if c['gallery'].public]  # unlisted galleries stay off the home page
        objects['index.html'] = self._page('home.html', 'index.html', '', assets, cards=listed,
                                           cover=listed[0]['cover'] if listed else None)
        # Served by the proxy for any missing path, at any depth, so its links are root-absolute.
        objects['404.html'] = self._page('404.html', '404.html', '/', assets)
        objects[MARKER] = Obj(MARKER, 'application/json', 'no-store',
                              data=json.dumps({'app': 'i-mage', 'version': __version__}).encode())
        for card in cards:
            g = card['gallery']
            objects[f'{g.slug}/index.html'].unit = (f'{g.slug}/index.html', g.title, 'Gallery page')
        labels = {'index.html': 'Home page', '404.html': 'Not-found page', MARKER: 'Site marker'}
        for k, o in objects.items():
            if o.unit is None:
                o.unit = (k, 'Site', labels.get(k) or _asset_label(k))
        return objects

    def photo_json(self, e: dict) -> dict:
        """What the viewer needs to know about a photo (shared by public pages and encrypted shares)."""
        m = e['manifest']
        tiles = m.get('tiles') or {}
        return {
            'id': e['id'], 'w': m['width'], 'h': m['height'], 'hdr': m['hdr'],
            'ws': [w['width'] for w in m['widths']],
            'tl': {'s': tiles['size'], 'lv': [[lv['level'], lv['width'], lv['height'], lv['cols'], lv['rows']]
                                              for lv in tiles['levels']]} if tiles else None,
            't': e['title'], 'c': e['caption'],
            'x': _fmt_exif(m.get('exif') or {}) if self.site.show_exif else [],
        }

    @staticmethod
    def _data(photos: list[dict]) -> str:
        text = json.dumps({'photos': photos}, separators=(',', ':'), ensure_ascii=False)
        return text.replace('<', '\\u003c')  # nothing can end or confuse the <script> block (</script>, <!--)

    def _page(self, template: str, key: str, root: str, assets: dict, card: dict | None = None,
              asset_prefix: str = '', **ctx) -> Obj:
        """Render a page. `key` is its path from the site root (for og:url); `asset_prefix` is where `assets`
        live relative to the site root ('shares/' for share pages). `card` overrides the link-preview card."""
        site = self.site
        page_url = f'{site.base_url}/{key[:-len("index.html")]}' if site.base_url else ''
        card = dict(self.card(ctx.get('cover'), assets, asset_prefix), **(card or {}))
        text = self.env.get_template(template).render(site=site, root=root, assets=assets, card=card,
                                                      page_url=page_url, srcset=_srcset, accent=self.accent(),
                                                      **ctx)
        return Obj(key, 'text/html; charset=utf-8', REVALIDATE, data=text.encode())

    # ----- link previews -----------------------------------------------------------------------------

    def card(self, cover: dict | None, assets: dict, asset_prefix: str = '') -> dict:
        """Link-preview picture: the cover photo (large card), else the loading-screen logo (small card).
        Previews need absolute URLs, so there is no picture without base_url."""
        site = self.site
        if not site.base_url:
            return {}
        if cover:
            width = max([w for w in cover['ws'] if w <= 1600] or cover['ws'][:1])
            return {'image': f'{site.base_url}/{cover["p"]}w{width}.jpg', 'image_w': width,
                    'image_h': max(1, round(width * cover['h'] / cover['w'])), 'image_type': 'image/jpeg',
                    'image_alt': cover.get('t') or cover.get('c') or site.title, 'large': True}
        return self.logo_card(assets, asset_prefix)

    def logo_card(self, assets: dict, asset_prefix: str = '') -> dict:
        logo = self.site.loading.logo
        if not (self.site.base_url and logo and assets.get('logo')) or logo.lower().endswith('.svg'):
            return {}  # link-preview apps don't show SVG
        info = _image_info(self.site.asset(logo))
        if not info:
            return {}
        w, h, mime = info
        return {'image': f'{self.site.base_url}/{asset_prefix}{assets["logo"]}', 'image_w': w, 'image_h': h,
                'image_type': mime, 'image_alt': self.site.title, 'large': False}

    def accent(self) -> str:
        """The theme's --accent (custom CSS wins), for theme-color: Discord colours its embed with it."""
        found = ''
        files = [self.site.theme_file()]
        if self.site.custom_css:
            files.append(os.path.join(self.site.config_dir, self.site.custom_css))
        for path in files:
            try:
                text = open(path, encoding='utf-8').read()
            except OSError:
                continue
            for m in re.finditer(r'--accent\s*:\s*(#[0-9a-fA-F]{3,8})\b', text):
                found = m.group(1)
        return found


def _image_info(path: str):
    """(width, height, mime) of an image file, or None."""
    from PIL import Image
    try:
        with Image.open(path) as im:
            return im.size[0], im.size[1], Image.MIME.get(im.format, 'image/png')
    except Exception:
        return None


def _srcset(photo: dict, root: str) -> str:
    return ', '.join(f'{root}{photo["p"]}w{w}.jpg {w}w' for w in photo['ws'])
