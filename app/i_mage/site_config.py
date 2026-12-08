"""Site settings: <CONFIG_DIR>/site.yaml (all optional) plus the files it points at.

  title: Jermanoid Photography
  description: Landscapes and travel
  base_url: https://photos.example.com      # for share previews (og:image); optional
  theme: dark                                # built in: dark | light; or a folder in <config>/themes/
  custom_css: custom.css                     # extra CSS file in <config>, loaded after the theme
  footer: © 2026 Jermanoid
  show_exif: true                            # camera / lens / exposure in the photo viewer
  fonts:                                     # @font-face for files in <config>/assets
    - {family: Cormorant, file: fonts/Cormorant.woff2, weight: 400, style: normal}
  loading:                                   # the fade-in screen before the gallery
    enabled: true
    text: JERMANOID
    subtext: photography
    logo: logo.svg                           # file in <config>/assets
    font: Cormorant                          # a family from fonts:, or any CSS font list
    background: '#000'
    color: '#fff'
    hold: 1.2                                # seconds the screen stays before fading out
    once: session                            # session (once per visit) | always
  shares:                                    # encrypted client shares
    downloads: true                          # default for "may clients download originals?"
    expires_days: 30                         # default share lifetime; 0 = never expires
  watermark:                                 # look of the watermark; each gallery turns it on (gallery.yaml)
    image: logo.png                          # PNG/WebP in assets (default: the loading-screen logo)
    color: auto                              # auto (black or white, whichever stands out) | white | black
    opacity: 15                              # percent
    size: 20                                 # logo width, percent of the photo's shorter side
    spacing: 1                               # gap between logos, in logo widths
    angle: -30
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

import yaml

from .library import LibraryError
from .watermark import COLORS as WM_COLORS, RASTER_EXTS, Watermark, WatermarkError, check_logo

BUILTIN_THEMES = ('dark', 'light')
_COLOR = re.compile(r'^(#[0-9a-fA-F]{3,8}|[a-zA-Z]+|(rgb|rgba|hsl|hsla|oklch|color)\([^;{}<>]*\))$')
_FONT = re.compile(r'^[\w\s,\'"-]+$')
_GENERIC_FONTS = {'serif', 'sans-serif', 'monospace', 'cursive', 'fantasy', 'system-ui', 'ui-serif', 'ui-sans-serif',
                  'ui-monospace', 'ui-rounded', 'math', 'emoji', 'fangsong', 'inherit', 'initial', 'unset', 'default'}
_WEIGHT = re.compile(r'^(\d{3}( \d{3})?|normal|bold)$')


class SiteConfigError(LibraryError):
    pass


@dataclass(frozen=True)
class Font:
    family: str
    file: str
    weight: str = '400'
    style: str = 'normal'


@dataclass(frozen=True)
class Loading:
    enabled: bool = True
    text: str = ''
    subtext: str = ''
    logo: str = ''
    font: str = ''
    background: str = '#000'
    color: str = '#fff'
    hold: float = 1.2
    once: str = 'session'


@dataclass(frozen=True)
class ShareDefaults:
    downloads: bool = True
    expires_days: int = 30


@dataclass(frozen=True)
class WatermarkSettings:
    """How the watermark looks (each gallery turns it on in its own settings)."""
    image: str = ''  # file in assets/ (PNG/WebP); empty = the loading-screen logo
    color: str = 'auto'  # auto | white | black
    opacity: int = 15  # percent
    size: int = 20  # stamp width, percent of the photo's shorter side
    spacing: float = 1.0  # gap between stamps, in stamp widths
    angle: int = -30


@dataclass(frozen=True)
class SiteConfig:
    title: str = 'Photos'
    description: str = ''
    base_url: str = ''
    theme: str = 'dark'
    custom_css: str = ''
    footer: str = ''
    show_exif: bool = True
    fonts: tuple[Font, ...] = ()
    loading: Loading = field(default_factory=Loading)
    shares: ShareDefaults = field(default_factory=ShareDefaults)
    watermark: WatermarkSettings = field(default_factory=lambda: WatermarkSettings())
    config_dir: str = ''

    FIELDS = ('title', 'description', 'base_url', 'theme', 'custom_css', 'footer', 'show_exif', 'fonts', 'loading',
              'shares', 'watermark')

    def watermark_spec(self) -> Watermark:
        """The watermark for galleries that turn it on: its own image, else the loading-screen logo."""
        rel = self.watermark.image or self.loading.logo
        if not rel:
            raise SiteConfigError('a gallery has the watermark on, but there is no logo: upload a PNG or WebP under '
                                  'Site → Images and pick it as the watermark image')
        path = self.asset(rel)
        try:
            check_logo(path)
        except WatermarkError as e:
            raise SiteConfigError(f'watermark image {rel}: {e}') from e
        w = self.watermark
        return Watermark(path, w.color, w.opacity, w.size, w.spacing, w.angle)

    def asset(self, rel: str) -> str:
        return os.path.join(self.config_dir, 'assets', rel)

    def theme_file(self) -> str:
        if self.theme in BUILTIN_THEMES:
            return os.path.join(os.path.dirname(__file__), 'site', 'themes', f'{self.theme}.css')
        return os.path.join(self.config_dir, 'themes', self.theme, 'theme.css')

    @classmethod
    def load(cls, config_dir: str, path: str | None = None, default_base_url: str = '') -> 'SiteConfig':
        """Read <config_dir>/site.yaml (or `path`: the admin validates a draft before replacing the file).
        default_base_url (S3_PUBLIC_URL) is the site address when site.yaml doesn't set base_url."""
        cfg = cls._load(config_dir, path)
        if not cfg.base_url and default_base_url:
            from dataclasses import replace
            cfg = replace(cfg, base_url=default_base_url.rstrip('/'))
        return cfg

    @classmethod
    def _load(cls, config_dir: str, path: str | None) -> 'SiteConfig':
        path = path or os.path.join(config_dir, 'site.yaml')
        if not os.path.exists(path):
            return cls(config_dir=config_dir)
        try:
            with open(path, encoding='utf-8') as f:
                raw = yaml.safe_load(f) or {}
        except yaml.YAMLError as e:
            raise SiteConfigError(f'{path}: not valid YAML ({e})') from e
        if not isinstance(raw, dict):
            raise SiteConfigError(f'{path}: expected key: value pairs')
        _known(path, raw, cls.FIELDS)

        def text(key, default=''):
            value = raw.get(key, default)
            if value is None:
                return ''
            if isinstance(value, (dict, list)):
                raise SiteConfigError(f'{path}: {key} must be text')
            return str(value).strip()

        def rel_file(where, value, base):
            if not value:
                return ''
            norm = os.path.normpath(value)
            if os.path.isabs(value) or norm.startswith('..'):
                raise SiteConfigError(f'{path}: {where} must be a path inside {base}, got {value!r}')
            full = os.path.join(config_dir, base, norm) if base else os.path.join(config_dir, norm)
            if not os.path.isfile(full):
                raise SiteConfigError(f'{path}: {where} file {full} does not exist')
            return norm.replace(os.sep, '/')

        theme = text('theme', 'dark') or 'dark'
        if theme not in BUILTIN_THEMES:
            if not re.fullmatch(r'[\w-]+', theme) or not os.path.isfile(os.path.join(config_dir, 'themes', theme, 'theme.css')):
                raise SiteConfigError(f'{path}: theme {theme!r} is not built in ({", ".join(BUILTIN_THEMES)}) '
                                      f'and {os.path.join(config_dir, "themes", theme, "theme.css")} does not exist')
        base_url = text('base_url').rstrip('/')
        if base_url and not re.fullmatch(r'https?://[^\s/?#]+(/[^\s?#]*)?', base_url):
            raise SiteConfigError(f'{path}: base_url must look like https://photos.example.com, got {base_url!r}')

        fonts = []
        for i, item in enumerate(raw.get('fonts') or []):
            if not isinstance(item, dict):
                raise SiteConfigError(f'{path}: fonts[{i}] must be {{family, file, weight, style}}')
            _known(f'{path} fonts[{i}]', item, ('family', 'file', 'weight', 'style'))
            family = str(item.get('family') or '').strip()
            if not family or not re.fullmatch(r'[\w -]+', family):
                raise SiteConfigError(f'{path}: fonts[{i}].family must be a plain name')
            if family.lower() in _GENERIC_FONTS:
                raise SiteConfigError(f'{path}: fonts[{i}].family {family!r} is a built-in CSS font keyword; '
                                      f'use the font\'s real name (e.g. "Cormorant")')
            weight = str(item.get('weight', '400')).strip()
            style = str(item.get('style', 'normal')).strip()
            if not _WEIGHT.match(weight) or style not in ('normal', 'italic'):
                raise SiteConfigError(f'{path}: fonts[{i}] weight must be like 400 (or "100 900"), style normal|italic')
            file = rel_file(f'fonts[{i}].file', str(item.get('file') or ''), 'assets')
            if not file or not file.lower().endswith(('.woff2', '.woff', '.ttf', '.otf')):
                raise SiteConfigError(f'{path}: fonts[{i}].file must be a .woff2/.woff/.ttf/.otf in assets/')
            fonts.append(Font(family, file, weight, style))

        lraw = raw.get('loading')
        if lraw is None:
            lraw = {}
        if lraw is False:
            lraw = {'enabled': False}
        if not isinstance(lraw, dict):
            raise SiteConfigError(f'{path}: loading must be a set of key: value pairs (or false)')
        _known(f'{path} loading', lraw, ('enabled', 'text', 'subtext', 'logo', 'font', 'background', 'color', 'hold', 'once'))
        colors = {}
        for key, default in (('background', '#000'), ('color', '#fff')):
            value = str(lraw.get(key, default)).strip()
            if not _COLOR.match(value):
                raise SiteConfigError(f'{path}: loading.{key} must be a CSS colour, got {value!r}')
            colors[key] = value
        font = str(lraw.get('font') or '').strip()
        if font and not _FONT.match(font):
            raise SiteConfigError(f'{path}: loading.font must be a font name or list')
        try:
            hold = float(lraw.get('hold', 1.2))
        except (TypeError, ValueError) as e:
            raise SiteConfigError(f'{path}: loading.hold must be a number of seconds') from e
        if not 0 <= hold <= 10:
            raise SiteConfigError(f'{path}: loading.hold must be between 0 and 10 seconds')
        once = str(lraw.get('once', 'session')).strip().lower()
        if once not in ('session', 'always'):
            raise SiteConfigError(f'{path}: loading.once must be session or always')
        enabled = lraw.get('enabled', True)
        if not isinstance(enabled, bool):
            raise SiteConfigError(f'{path}: loading.enabled must be true or false')
        logo = rel_file('loading.logo', str(lraw.get('logo') or '').strip(), 'assets')
        if logo and not logo.lower().endswith(('.svg', '.png', '.webp', '.jpg', '.jpeg', '.gif', '.avif')):
            raise SiteConfigError(f'{path}: loading.logo must be an image (svg, png, webp, jpg, gif, avif)')
        loading = Loading(enabled=enabled, text=str(lraw.get('text') or '').strip(),
                          subtext=str(lraw.get('subtext') or '').strip(), logo=logo, font=font,
                          background=colors['background'], color=colors['color'], hold=hold, once=once)
        sraw = raw.get('shares') or {}
        if not isinstance(sraw, dict):
            raise SiteConfigError(f'{path}: shares must be a set of key: value pairs')
        _known(f'{path} shares', sraw, ('downloads', 'expires_days'))
        share_downloads = sraw.get('downloads', True)
        if not isinstance(share_downloads, bool):
            raise SiteConfigError(f'{path}: shares.downloads must be true or false')
        expires_days = sraw.get('expires_days', 30)
        if isinstance(expires_days, bool) or not isinstance(expires_days, int) or not 0 <= expires_days <= 3650:
            raise SiteConfigError(f'{path}: shares.expires_days must be a whole number of days (0 = never)')
        wraw = raw.get('watermark') or {}
        if not isinstance(wraw, dict):
            raise SiteConfigError(f'{path}: watermark must be a set of key: value pairs')
        _known(f'{path} watermark', wraw, ('image', 'color', 'opacity', 'size', 'spacing', 'angle'))
        wm_image = rel_file('watermark.image', str(wraw.get('image') or '').strip(), 'assets')
        if wm_image and not wm_image.lower().endswith(RASTER_EXTS):
            raise SiteConfigError(f'{path}: watermark.image must be a PNG, WebP, JPEG, GIF or AVIF (not SVG)')
        wm_color = str(wraw.get('color', 'auto')).strip().lower()
        if wm_color not in WM_COLORS:
            raise SiteConfigError(f'{path}: watermark.color must be auto, white or black')

        def wm_num(key, default, lo, hi, kind=int):
            value = wraw.get(key, default)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or (kind is int and value != int(value)):
                raise SiteConfigError(f'{path}: watermark.{key} must be a {"whole " if kind is int else ""}number')
            if not lo <= value <= hi:
                raise SiteConfigError(f'{path}: watermark.{key} must be between {lo} and {hi}')
            return kind(value)
        watermark = WatermarkSettings(image=wm_image, color=wm_color, opacity=wm_num('opacity', 15, 2, 60),
                                      size=wm_num('size', 20, 5, 80), spacing=wm_num('spacing', 1.0, 0, 5, float),
                                      angle=wm_num('angle', -30, -90, 90))
        show_exif = raw.get('show_exif', True)
        if not isinstance(show_exif, bool):
            raise SiteConfigError(f'{path}: show_exif must be true or false')
        return cls(title=text('title', 'Photos') or 'Photos', description=text('description'), base_url=base_url,
                   theme=theme, custom_css=rel_file('custom_css', text('custom_css'), ''), footer=text('footer'),
                   show_exif=show_exif, fonts=tuple(fonts), loading=loading,
                   shares=ShareDefaults(share_downloads, expires_days), watermark=watermark, config_dir=config_dir)


def _known(where: str, raw: dict, allowed) -> None:
    unknown = sorted(set(map(str, raw)) - set(allowed))
    if unknown:
        raise SiteConfigError(f'{where}: unknown setting(s) {", ".join(unknown)}; allowed: {", ".join(allowed)}')
