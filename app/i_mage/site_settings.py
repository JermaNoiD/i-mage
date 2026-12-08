"""Editing site.yaml (and the files it points at) from the admin.

  <CONFIG_DIR>/site.yaml        written atomically, after SiteConfig.load() accepted the draft;
  <CONFIG_DIR>/site.yaml.bak    the previous version, kept on every save
  <CONFIG_DIR>/assets/          uploaded logos and font files
  <CONFIG_DIR>/custom.css       the "Custom CSS" box (or whatever custom_css already names)

Hand edits keep working: the admin reads the file fresh every time. Comments in a hand-written site.yaml
are not kept when the admin saves it (the .bak keeps the old file).
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import threading

import yaml

from .app_settings import SITE_FIELDS, SettingsError
from .formats import sniff
from .site_config import BUILTIN_THEMES, SiteConfig, SiteConfigError

IMAGE_EXTS = ('.svg', '.png', '.webp', '.jpg', '.jpeg', '.gif', '.avif')
FONT_EXTS = ('.woff2', '.woff', '.ttf', '.otf')
MAX_ASSET = 20 * 1024 * 1024
MAX_CSS = 200 * 1024
HEADER = ('# Site settings. Edited by the I-Mage admin (Site page); hand edits are fine too.\n'
          '# The previous version is in site.yaml.bak.\n')


def _font_magic(head: bytes) -> bool:
    return head[:4] in (b'wOF2', b'wOFF', b'OTTO', b'\0\1\0\0', b'true')


def _svg(head: bytes) -> bool:
    text = head[:1024].lstrip(b'\xef\xbb\xbf \t\r\n').lower()
    return text.startswith((b'<?xml', b'<svg', b'<!--')) and b'<svg' in head[:4096].lower()


def _get(d: dict, dotted: str):
    for part in dotted.split('.'):
        if not isinstance(d, dict) or part not in d:
            return None
        d = d[part]
    return d


def _set(d: dict, dotted: str, value) -> None:
    parts = dotted.split('.')
    for part in parts[:-1]:
        current = d.get(part)
        if current is False:  # `loading: false` is shorthand for enabled: false
            d[part] = {'enabled': False}
        elif not isinstance(current, dict):
            d[part] = {}
        d = d[part]
    d[parts[-1]] = value


class SiteSettings:
    def __init__(self, config_dir: str):
        self.dir = config_dir
        self.path = os.path.join(config_dir, 'site.yaml')
        self._lock = threading.Lock()

    def version(self) -> str:
        """Changes whenever site.yaml changes on disk (the admin's own saves and hand edits alike)."""
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return 'none'
        return f'{st.st_mtime_ns}-{st.st_size}'

    @property
    def writable(self) -> bool:
        target = self.path if os.path.exists(self.path) else self.dir
        return os.path.isdir(self.dir) and os.access(self.dir, os.W_OK) and os.access(target, os.W_OK)

    def raw(self) -> dict:
        try:
            with open(self.path, encoding='utf-8') as f:
                data = yaml.safe_load(f) or {}
        except FileNotFoundError:
            return {}
        except yaml.YAMLError as e:
            raise SiteConfigError(f'site.yaml is not valid YAML ({e})') from e
        if not isinstance(data, dict):
            raise SiteConfigError('site.yaml: expected key: value pairs')
        if data.get('loading') is False:
            data['loading'] = {'enabled': False}
        return data

    # ----- reading --------------------------------------------------------------------------------

    def state(self) -> dict:
        cfg = SiteConfig.load(self.dir)
        values = {
            'title': cfg.title, 'description': cfg.description, 'base_url': cfg.base_url, 'footer': cfg.footer,
            'show_exif': cfg.show_exif, 'theme': cfg.theme,
            'loading.enabled': cfg.loading.enabled, 'loading.text': cfg.loading.text,
            'loading.subtext': cfg.loading.subtext, 'loading.logo': cfg.loading.logo, 'loading.font': cfg.loading.font,
            'loading.background': cfg.loading.background, 'loading.color': cfg.loading.color,
            'loading.hold': cfg.loading.hold, 'loading.once': cfg.loading.once,
            'shares.downloads': cfg.shares.downloads, 'shares.expires_days': cfg.shares.expires_days,
            'watermark.image': cfg.watermark.image, 'watermark.color': cfg.watermark.color,
            'watermark.opacity': cfg.watermark.opacity, 'watermark.size': cfg.watermark.size,
            'watermark.spacing': cfg.watermark.spacing, 'watermark.angle': cfg.watermark.angle,
        }
        return {
            'values': values,
            'fonts': [{'family': f.family, 'file': f.file, 'weight': f.weight, 'style': f.style} for f in cfg.fonts],
            'css': self._read_css(cfg.custom_css), 'css_file': cfg.custom_css or 'custom.css',
            'themes': self.themes(), 'assets': self.assets(), 'writable': self.writable, 'version': self.version(),
            'file': self.path,
        }

    def _read_css(self, rel: str) -> str:
        if not rel:
            return ''
        try:
            with open(os.path.join(self.dir, rel), encoding='utf-8') as f:
                return f.read()
        except OSError:
            return ''

    def themes(self) -> list[str]:
        out = list(BUILTIN_THEMES)
        folder = os.path.join(self.dir, 'themes')
        if os.path.isdir(folder):
            out += sorted(n for n in os.listdir(folder) if re.fullmatch(r'[\w-]+', n) and n not in BUILTIN_THEMES
                          and os.path.isfile(os.path.join(folder, n, 'theme.css')))
        return out

    def assets(self) -> dict:
        images, fonts = [], []
        root = os.path.join(self.dir, 'assets')
        for dirpath, dirnames, files in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith('.'))
            for name in sorted(files):
                if name.startswith('.'):
                    continue
                rel = os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, '/')
                size = os.path.getsize(os.path.join(dirpath, name))
                ext = os.path.splitext(name)[1].lower()
                if ext in IMAGE_EXTS:
                    images.append({'name': rel, 'size': size})
                elif ext in FONT_EXTS:
                    fonts.append({'name': rel, 'size': size})
        return {'images': images, 'fonts': fonts}

    # ----- writing --------------------------------------------------------------------------------

    def _need_writable(self) -> None:
        if not self.writable:
            raise SiteConfigError(f'{self.dir} is read-only for the admin. Mount it read-write to edit the site '
                                  f'here, or keep editing site.yaml by hand.')

    def update(self, values: dict | None = None, fonts: list | None = None, css: str | None = None,
               version: str | None = None) -> SiteConfig:
        """Apply changes, validate the result exactly as a build would, then replace site.yaml.
        `version` (from state()) refuses the save if the file changed since the page read it."""
        self._need_writable()
        values = values or {}
        unknown = sorted(set(values) - set(SITE_FIELDS))
        if unknown:
            raise SettingsError(f'unknown site setting(s): {", ".join(unknown)}')
        cleaned = {k: SITE_FIELDS[k].clean(v) for k, v in values.items()}
        with self._lock:
            if version is not None and version != self.version():
                raise SiteConfigError('site.yaml was changed since this page loaded (by hand or in another tab). '
                                      'Reload the page to see the current settings, then make your change again.')
            data = self.raw()
            for key, value in cleaned.items():
                if key == 'loading.hold' and float(value).is_integer():
                    value = int(value)
                _set(data, key, value)
            if fonts is not None:
                data['fonts'] = self._clean_fonts(fonts)
                if not data['fonts']:
                    del data['fonts']
            if css is not None:
                if len(css.encode()) > MAX_CSS:
                    raise SiteConfigError('Custom CSS is limited to 200 KB')
                rel = data.get('custom_css') or 'custom.css'
                if css.strip() or data.get('custom_css'):
                    self._write_css(str(rel), css)
                    data['custom_css'] = rel
            for key in ('description', 'base_url', 'footer'):
                if data.get(key) == '':
                    del data[key]
            draft = os.path.join(self.dir, f'.site.yaml.{secrets.token_hex(4)}.tmp')
            with open(draft, 'w', encoding='utf-8') as f:
                f.write(HEADER + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False))
            try:
                cfg = SiteConfig.load(self.dir, path=draft)
            except SiteConfigError as e:
                os.remove(draft)
                raise SiteConfigError(str(e).replace(draft, 'site.yaml')) from e
            if os.path.exists(self.path):
                shutil.copy2(self.path, self.path + '.bak')
            os.replace(draft, self.path)
            return cfg

    @staticmethod
    def _clean_fonts(fonts) -> list:
        if not isinstance(fonts, list) or len(fonts) > 30:
            raise SettingsError('fonts must be a list')
        out = []
        for f in fonts:
            if not isinstance(f, dict):
                raise SettingsError('each font needs a family and a file')
            item = {'family': str(f.get('family') or '').strip(), 'file': str(f.get('file') or '').strip()}
            weight = str(f.get('weight') or '400').strip()
            style = str(f.get('style') or 'normal').strip()
            if weight != '400':
                item['weight'] = weight
            if style != 'normal':
                item['style'] = style
            out.append(item)
        return out

    def _write_css(self, rel: str, text: str) -> None:
        norm = os.path.normpath(rel)
        if os.path.isabs(rel) or norm.startswith('..') or not norm.endswith('.css'):
            raise SiteConfigError(f'custom_css must be a .css file inside the config folder, got {rel!r}')
        path = os.path.join(self.dir, norm)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(tmp, path)

    def save_asset(self, name: str, stream, kind: str) -> str:
        """Store an uploaded logo/image (kind='image') or font (kind='font') in assets/. Returns its name."""
        self._need_writable()
        name = os.path.basename((name or '').replace('\\', '/')).strip()
        name = re.sub(r'[^\w.\-]', '_', name).lstrip('._')
        ext = os.path.splitext(name)[1].lower()
        allowed = IMAGE_EXTS if kind == 'image' else FONT_EXTS
        if not name or ext not in allowed:
            raise SiteConfigError(f'{name or "file"}: expected {", ".join(allowed)}')
        data = stream.read(MAX_ASSET + 1)
        if len(data) > MAX_ASSET:
            raise SiteConfigError(f'{name} is larger than 20 MB')
        ok = (_font_magic(data) if kind == 'font' else
              _svg(data) if ext == '.svg' else
              data[:6] in (b'GIF87a', b'GIF89a') if ext == '.gif' else
              sniff(data[:64]) in ('png', 'webp', 'jpeg', 'avif'))
        if not ok:
            raise SiteConfigError(f'{name} is not a valid {ext[1:].upper()} file')
        folder = os.path.join(self.dir, 'assets', 'fonts' if kind == 'font' else '')
        os.makedirs(folder, exist_ok=True)
        stem, ext = os.path.splitext(name)
        final, n = name, 2
        while os.path.exists(os.path.join(folder, final)):
            final, n = f'{stem}-{n}{ext}', n + 1
        with open(os.path.join(folder, final), 'wb') as f:
            f.write(data)
        return ('fonts/' if kind == 'font' else '') + final

    def delete_asset(self, rel: str) -> None:
        self._need_writable()
        path = self.asset_path(rel)
        cfg = SiteConfig.load(self.dir)
        used = [f.family for f in cfg.fonts if f.file == rel] + (['the loading-screen logo'] if cfg.loading.logo == rel else [])
        if used:
            raise SiteConfigError(f'{rel} is in use ({", ".join(used)}); change that first')
        os.remove(path)

    def asset_path(self, rel: str) -> str:
        root = os.path.realpath(os.path.join(self.dir, 'assets'))
        path = os.path.realpath(os.path.join(root, rel))
        if not path.startswith(root + os.sep) or not os.path.isfile(path):
            raise SiteConfigError(f'no asset {rel!r}')
        return path
