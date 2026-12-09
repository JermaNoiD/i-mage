"""Settings edited in the admin, described by a registry so the Settings page renders and validates them
generically.

Each Section has a *source*:
  - 'admin'      values in <DATA_DIR>/admin/settings.json, edited on the Settings page
  - 'site.yaml'  shown read-only for now; making it editable means giving SiteConfig a writer and switching
                 the section's source, with no change to the page or the API.

Adding an option = adding a Field here and reading it with `settings.get(key)` where it applies.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field


class SettingsError(ValueError):
    pass


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str  # bool | choice | int | number | text | textarea | color | asset | font | theme
    default: object
    help: str = ''
    choices: tuple[tuple[str, str], ...] = ()  # (value, label)
    min: int = 0
    max: int = 0

    def clean(self, value):
        if self.kind == 'bool':
            if isinstance(value, bool):
                return value
            raise SettingsError(f'{self.label}: expected on or off')
        if self.kind == 'choice':
            if value in [c[0] for c in self.choices]:
                return value
            raise SettingsError(f'{self.label}: choose one of {", ".join(c[1] for c in self.choices)}')
        if self.kind == 'int':
            if isinstance(value, bool):
                raise SettingsError(f'{self.label}: expected a whole number')
            try:
                value = int(value)
            except (TypeError, ValueError) as e:
                raise SettingsError(f'{self.label}: expected a whole number') from e
            if not self.min <= value <= self.max:
                raise SettingsError(f'{self.label}: must be between {self.min} and {self.max}')
            return value
        if self.kind == 'number':
            if isinstance(value, bool):
                raise SettingsError(f'{self.label}: expected a number')
            try:
                value = float(value)
            except (TypeError, ValueError) as e:
                raise SettingsError(f'{self.label}: expected a number') from e
            if not self.min <= value <= self.max:
                raise SettingsError(f'{self.label}: must be between {self.min} and {self.max}')
            return value
        if self.kind in ('text', 'color', 'asset', 'font', 'theme', 'textarea'):
            value = str(value if value is not None else '').strip()
            if len(value) > (5000 if self.kind == 'textarea' else 500):
                raise SettingsError(f'{self.label}: too long')
            return value
        raise SettingsError(f'unknown field kind {self.kind}')

    def to_json(self) -> dict:
        return {'key': self.key, 'label': self.label, 'kind': self.kind, 'default': self.default, 'help': self.help,
                'choices': [list(c) for c in self.choices], 'min': self.min, 'max': self.max}


@dataclass(frozen=True)
class Section:
    id: str
    title: str
    source: str  # 'admin' | 'site.yaml'
    fields: tuple[Field, ...] = field(default_factory=tuple)
    help: str = ''


BRANDING = Section('branding', 'Branding', 'admin', (
    Field('branding.name', 'Name', 'text', '', 'Shown in the top bar, on the sign-in page and in browser tabs. '
          'Empty: I-Mage.'),
    Field('branding.logo', 'Logo', 'asset', '', 'One of the images uploaded under Settings → Site. Empty: the '
          'I-Mage hood.'),
), 'How the admin presents itself. The public site has its own title and logo (Site tab).')

INBOX = Section('inbox', 'Inbox and ingest', 'admin', (
    Field('ingest.enabled', 'Watch the ingest folder', 'bool', True,
          'New photos dropped into the ingest folder are brought into the Inbox. Needs INGEST_DIR to be set.'),
    Field('ingest.mode', 'When bringing files in', 'choice', 'move',
          'Move empties the ingest folder. Copy leaves the files where they are and remembers what it has '
          'already imported.',
          choices=(('move', 'Move them into the Inbox'), ('copy', 'Copy them, leave the originals'))),
    Field('ingest.interval', 'Check every (seconds)', 'int', 30, min=5, max=3600),
    Field('ingest.settle', 'Wait until a file is unchanged for (seconds)', 'int', 10,
          'So a file still being copied in is never picked up half-written.', min=2, max=600),
    Field('ingest.skip', 'Also skip', 'text', '',
          'Folders and files named like this are never photos or galleries, e.g. Previews, *.tmp (comma-separated). '
          'Hidden files and folders starting with . @ # $ or ~ (NAS thumbnail caches, recycle bins) are always skipped.'),
    Field('inbox.grouping', 'Group the Inbox', 'choice', 'import',
          choices=(('import', 'By import (each upload or ingest run)'), ('date', 'By the day the photo was taken'))),
    Field('inbox.duplicates', 'Photos already in the library', 'choice', 'skip',
          'Compared by content, not by name.',
          choices=(('skip', 'Skip them'), ('keep', 'Import them anyway'))),
))

# site.yaml, edited on the Site page. Keys are dotted paths into the YAML. SiteConfig.load() does the real
# validation (colours, fonts, files); clean() here only coerces types.
SITE_GENERAL = Section('site-general', 'General', 'site.yaml', (
    Field('title', 'Site title', 'text', 'Photos'),
    Field('description', 'Description', 'textarea', '', 'Shown on the home page and in link previews.'),
    Field('base_url', 'Address', 'text', '', 'Where visitors see the site, e.g. https://photos.example.com. It can '
          'differ from the S3 address the admin uploads to. Leave empty to use S3_PUBLIC_URL. Needed for full '
          'share links and link-preview images.'),
    Field('footer', 'Footer', 'text', '', 'e.g. © 2026 Jermanoid'),
    Field('show_exif', 'Show camera details in the viewer', 'bool', True),
))
SITE_LOOK = Section('site-look', 'Theme', 'site.yaml', (
    Field('theme', 'Theme', 'theme', 'dark', 'Built in: dark, light. Your own: a folder in config/themes/ with a theme.css.'),
))
SITE_LOADING = Section('site-loading', 'Loading screen', 'site.yaml', (
    Field('loading.enabled', 'Show a loading screen', 'bool', True,
          'It fades to the gallery. It only appears when it has a text, subtext or logo.'),
    Field('loading.text', 'Text', 'text', '', 'e.g. JERMANOID'),
    Field('loading.subtext', 'Subtext', 'text', '', 'e.g. photography'),
    Field('loading.logo', 'Logo', 'asset', '', 'An image you uploaded below (SVG, PNG, WebP, JPEG, GIF, AVIF).'),
    Field('loading.font', 'Font', 'font', '', 'One of your fonts, or any CSS font list.'),
    Field('loading.background', 'Background', 'color', '#000'),
    Field('loading.color', 'Text colour', 'color', '#fff'),
    Field('loading.hold', 'Seconds before it fades', 'number', 1.2, min=0, max=10),
    Field('loading.once', 'Show it', 'choice', 'session',
          choices=(('session', 'Once per visit'), ('always', 'On every page'))),
))
SITE_SHARES = Section('site-shares', 'Share defaults', 'site.yaml', (
    Field('shares.downloads', 'Clients may download originals', 'bool', True,
          'The default; each gallery and each share can override it.'),
    Field('shares.expires_days', 'Shares expire after (days)', 'int', 30, '0 = never.', min=0, max=3650),
))
SITE_WATERMARK = Section('site-watermark', 'Watermark', 'site.yaml', (
    Field('watermark.image', 'Watermark image', 'asset', '',
          'A PNG or WebP logo (transparent background is best). Default is the site logo. Turn the watermark '
          'on per gallery, in its settings.'),
    Field('watermark.color', 'Colour', 'choice', 'auto',
          choices=(('auto', 'Automatic (black or white, whichever stands out)'), ('white', 'White'), ('black', 'Black'))),
    Field('watermark.opacity', 'Strength (%)', 'int', 15, 'How visible the mark is. 10-20 is faint but readable.',
          min=2, max=60),
    Field('watermark.size', 'Size (%)', 'int', 20, "Logo width, as a percentage of the photo's shorter side.",
          min=5, max=80),
    Field('watermark.spacing', 'Spacing', 'number', 1.0, 'Gap between logos, in logo widths.', min=0, max=5),
    Field('watermark.angle', 'Angle (°)', 'int', -30, min=-90, max=90),
))
SITE_SECTIONS: tuple[Section, ...] = (SITE_GENERAL, SITE_LOOK, SITE_LOADING, SITE_SHARES, SITE_WATERMARK)
SITE_FIELDS: dict[str, Field] = {f.key: f for s in SITE_SECTIONS for f in s.fields}

PUBLISH = Section('publish', 'S3 publishing', 'admin', (
    Field('publish.workers', 'Parallel uploads', 'int', 16,
          'How many files Publish uploads at once. Big galleries are thousands of small files (mostly zoom '
          'tiles), so more at once is usually faster, up to what your S3 server keeps up with. The default '
          'comes from PUBLISH_WORKERS.', min=1, max=64),
))

LIFECYCLE = Section('lifecycle', 'Expired galleries', 'admin', (
    Field('lifecycle.action', 'When a gallery expires', 'choice', 'outbox',
          'A private gallery expires when its last share ends; any gallery can also be given an archive date. '
          'Each gallery can override this.',
          choices=(('outbox', 'Move it to the Outbox for me to decide'),
                   ('archive', 'Archive it automatically (needs ARCHIVE_DIR)'),
                   ('off', 'Do nothing'))),
    Field('lifecycle.grace_days', 'Grace period (days)', 'int', 7,
          'How long after expiring before it is moved or archived, so a share that ran out by accident can '
          'still be extended.', min=0, max=3650),
    Field('lifecycle.format', 'Archive as', 'choice', 'folder',
          'Folder: the photos as plain files. Zip or tar: one file per gallery (not compressed: photos '
          'don\'t shrink).', choices=(('folder', 'A folder'), ('zip', 'A .zip file'), ('tar', 'A .tar file'))),
))

EMAIL = Section('email', 'Email', 'admin', (
    Field('smtp.host', 'Mail server', 'text', '', 'e.g. 192.168.1.10 or smtp.example.com. Empty: email is off.'),
    Field('smtp.port', 'Port', 'int', 25, '25 for a local relay, 587 for STARTTLS, 465 for SSL.', min=1, max=65535),
    Field('smtp.security', 'Security', 'choice', 'none',
          choices=(('none', 'None (local relay)'), ('starttls', 'STARTTLS'), ('ssl', 'SSL/TLS'))),
    Field('smtp.username', 'User name', 'text', '',
          'Only if the server needs a login. The password comes from SMTP_PASSWORD in the admin\'s .env, so it is '
          'never stored here.'),
    Field('smtp.from', 'From', 'text', '', 'e.g. Jermanoid Photography <photos@example.com>'),
    Field('smtp.reply_to', 'Reply-To', 'text', '', 'Where client replies go (optional).'),
))

SECTIONS: tuple[Section, ...] = (BRANDING, INBOX, PUBLISH, LIFECYCLE, EMAIL)
FIELDS: dict[str, Field] = {f.key: f for s in SECTIONS for f in s.fields}


class AppSettings:
    def __init__(self, data_dir: str, defaults: dict | None = None):
        self.path = os.path.join(data_dir, 'admin', 'settings.json')
        self.defaults = dict(defaults or {})  # environment-driven defaults (e.g. PUBLISH_WORKERS)
        self._lock = threading.Lock()
        self._cache: dict | None = None
        self._mtime: float | None = None

    def _load(self) -> dict:
        try:
            mtime = os.path.getmtime(self.path)
        except FileNotFoundError:
            return {}
        if self._cache is None or mtime != self._mtime:
            try:
                with open(self.path) as f:
                    raw = json.load(f)
            except ValueError:
                raw = {}
            self._cache, self._mtime = raw if isinstance(raw, dict) else {}, mtime
        return self._cache

    def get(self, key: str):
        f = FIELDS[key]
        default = self.defaults.get(key, f.default)
        with self._lock:
            value = self._load().get(key, default)
        try:
            return f.clean(value)
        except SettingsError:
            return default  # a hand-edited bad value falls back rather than breaking the admin

    def values(self) -> dict:
        return {k: self.get(k) for k in FIELDS}

    def update(self, changes: dict) -> dict:
        unknown = sorted(set(changes) - set(FIELDS))
        if unknown:
            raise SettingsError(f'unknown setting(s): {", ".join(unknown)}')
        for key in changes:
            if [s for s in SECTIONS if FIELDS[key] in s.fields][0].source != 'admin':
                raise SettingsError(f'{key} is not editable here')
        cleaned = {k: FIELDS[k].clean(v) for k, v in changes.items()}
        with self._lock:
            data = dict(self._load())
            data.update(cleaned)
            os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
            tmp = self.path + '.tmp'
            with open(tmp, 'w') as f:
                json.dump(data, f, indent=1, sort_keys=True)
            os.replace(tmp, self.path)
            self._cache = None
        return self.values()

    @staticmethod
    def schema(sections=None) -> list[dict]:
        return [{'id': s.id, 'title': s.title, 'source': s.source, 'help': s.help,
                 'fields': [f.to_json() for f in s.fields]} for s in (sections or SECTIONS)]
