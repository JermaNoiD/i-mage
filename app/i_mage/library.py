"""The library: plain folders on disk. Every folder holding delivered photos (or a gallery.yaml) is a gallery.

  /library/
    portfolio/
      gallery.yaml        title, visibility, sort, cover, downloads … (all optional)
      Scotland_0213.jpg
    clients/smith-wedding/
      gallery.yaml
      …

The folders are the source of truth: everything published is generated from them and can be rebuilt.
Galleries are PRIVATE unless gallery.yaml says `visibility: public` (or `unlisted`: published at its own address
but not listed on the home page), so a new folder never goes public by
accident.
"""
from __future__ import annotations

import datetime
import os
import re
import unicodedata
from dataclasses import dataclass, field

import yaml

from .formats import PHOTO_EXTENSIONS  # noqa: E402  (JPEG first; see formats.py)
GALLERY_FILE = 'gallery.yaml'

# ----- clutter: what NASes, file browsers and OSes leave in folders ----------------------------------
# One rule instead of a list of brand names: a FOLDER whose name starts with one of these is never a
# gallery or a photo folder (Synology @eaDir / #recycle / #snapshot, QNAP .@__thumb, Windows $RECYCLE.BIN,
# ~ temp folders, .git, macOS .Trashes …). A FILE is clutter if it is hidden (macOS ._x.jpg AppleDouble
# copies, .DS_Store) or a known thumbnail/settings file. Photos may start with @ # $ ~ ("#1.jpg").
# Settings -> Inbox and ingest -> "Also skip" adds names or patterns (SKIP_NAMES for command-line jobs).
CLUTTER_DIR_PREFIXES = ('.', '@', '#', '$', '~')
CLUTTER_FILES = {'thumbs.db', 'ehthumbs.db', 'desktop.ini', 'icon\r'}
_extra_skips: tuple = ()


def set_skip_patterns(text: str) -> None:
    """Extra names to skip: comma- or line-separated, shell patterns allowed (Previews, *.tmp)."""
    global _extra_skips
    _extra_skips = tuple(p.strip().lower() for p in re.split(r'[,\n]', text or '') if p.strip())


def _extra(name: str) -> bool:
    if not _extra_skips:
        return False
    import fnmatch
    low = name.lower()
    return any(fnmatch.fnmatchcase(low, p) for p in _extra_skips)


def is_clutter_dir(name: str) -> bool:
    return name.startswith(CLUTTER_DIR_PREFIXES) or _extra(name)


def is_clutter_file(name: str) -> bool:
    return name.startswith('.') or name.lower() in CLUTTER_FILES or _extra(name)


def is_disposable(name: str, is_dir: bool) -> bool:
    """Built-in clutter only (never the user's own skip patterns): safe to delete with an emptied folder."""
    return name.startswith(CLUTTER_DIR_PREFIXES) if is_dir else (name.startswith('.') or name.lower() in CLUTTER_FILES)


set_skip_patterns(os.getenv('SKIP_NAMES', ''))


class LibraryError(ValueError):
    pass


def slugify(text: str) -> str:
    text = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode()
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-') or 'gallery'


VISIBILITIES = ('public', 'unlisted', 'private')


@dataclass(frozen=True)
class GallerySettings:
    title: str = ''
    description: str = ''
    visibility: str = 'private'  # public | unlisted (published, not on the home page) | private
    downloads: str = 'default'  # default | yes | no   (originals; public galleries never offer them)
    sort: str = 'name'  # name | taken | manual
    order: tuple[str, ...] = ()  # manual order (file names); unlisted photos follow by name
    cover: str = ''  # file name of the cover photo (default: first photo)
    theme: str = ''  # theme name (default: the site theme)
    watermark: bool = False  # burn the site's watermark into this gallery's photos (site and shares)
    # lifecycle (see lifecycle.py): what happens once the gallery has run its course
    lifecycle: str = 'default'  # default (Settings) | off | outbox | archive
    grace_days: int | None = None  # days between expiring and being due (None: Settings)
    archive_on: str = ''  # YYYY-MM-DD: expire on this day even if public or still shared
    hold_until: str = ''  # YYYY-MM-DD: "Keep" in the Outbox - not due before this day
    restored: str = ''  # YYYY-MM-DD: restored from the archive; shares that ended before don't count

    FIELDS = ('title', 'description', 'visibility', 'downloads', 'sort', 'order', 'cover', 'theme', 'watermark',
              'lifecycle', 'grace_days', 'archive_on', 'hold_until', 'restored')

    @classmethod
    def load(cls, path: str) -> 'GallerySettings':
        try:
            with open(path, encoding='utf-8') as f:
                raw = yaml.safe_load(f) or {}
        except yaml.YAMLError as e:
            raise LibraryError(f'{path}: not valid YAML ({e})') from e
        if not isinstance(raw, dict):
            raise LibraryError(f'{path}: expected key: value pairs')
        unknown = sorted(set(raw) - set(cls.FIELDS))
        if unknown:
            raise LibraryError(f'{path}: unknown setting(s) {", ".join(unknown)}; allowed: {", ".join(cls.FIELDS)}')
        def choice(key, allowed):
            value = str(raw.get(key, getattr(cls, key))).strip().lower()
            if value not in allowed:
                raise LibraryError(f'{path}: {key} must be one of {", ".join(allowed)}, got {value!r}')
            return value
        order = raw.get('order') or ()
        if isinstance(order, str) or not all(isinstance(x, str) for x in order):
            raise LibraryError(f'{path}: order must be a list of file names')
        downloads = raw.get('downloads', 'default')
        if isinstance(downloads, bool):  # YAML turns yes/no into booleans
            downloads = 'yes' if downloads else 'no'
        raw = dict(raw, downloads=downloads)
        if raw.get('lifecycle') is False:  # YAML reads a bare `off` as false
            raw['lifecycle'] = 'off'
        watermark = raw.get('watermark', False)
        if not isinstance(watermark, bool):
            raise LibraryError(f'{path}: watermark must be true or false')
        grace = raw.get('grace_days')
        if grace is not None and (isinstance(grace, bool) or not isinstance(grace, int) or not 0 <= grace <= 3650):
            raise LibraryError(f'{path}: grace_days must be a whole number of days (0-3650)')
        def day(key):
            value = raw.get(key)
            if value in (None, ''):
                return ''
            if isinstance(value, (datetime.date, datetime.datetime)):  # YAML reads a bare 2026-12-01 as a date
                return value.isoformat()[:10]
            try:
                return datetime.date.fromisoformat(str(value).strip()).isoformat()
            except ValueError as e:
                raise LibraryError(f'{path}: {key} must be a date like 2026-12-31, got {value!r}') from e
        return cls(
            title=str(raw.get('title') or '').strip(),
            description=str(raw.get('description') or '').strip(),
            visibility=choice('visibility', VISIBILITIES),
            downloads=choice('downloads', ('default', 'yes', 'no')),
            sort=choice('sort', ('name', 'taken', 'manual')),
            order=tuple(order),
            cover=str(raw.get('cover') or '').strip(),
            theme=str(raw.get('theme') or '').strip(),
            watermark=watermark,
            lifecycle=choice('lifecycle', ('default', 'off', 'outbox', 'archive')),
            grace_days=grace,
            archive_on=day('archive_on'),
            hold_until=day('hold_until'),
            restored=day('restored'),
        )


@dataclass
class Photo:
    path: str
    name: str
    size: int
    mtime: float


@dataclass
class Gallery:
    path: str
    rel: str  # path relative to the library ('' for the root itself)
    settings: GallerySettings
    photos: list[Photo] = field(default_factory=list)

    @property
    def slug(self) -> str:
        return '/'.join(slugify(p) for p in self.rel.split('/')) if self.rel else 'home'

    @property
    def title(self) -> str:
        return self.settings.title or (os.path.basename(self.rel) if self.rel else 'Home')

    @property
    def public(self) -> bool:
        return self.settings.visibility == 'public'

    @property
    def published(self) -> bool:
        """On the site: public (listed on the home page) or unlisted (only reachable by its address)."""
        return self.settings.visibility in ('public', 'unlisted')

    @property
    def cover(self) -> Photo | None:
        if self.settings.cover:
            for p in self.photos:
                if p.name == self.settings.cover:
                    return p
        return self.photos[0] if self.photos else None


def _sort(photos: list[Photo], s: GallerySettings) -> list[Photo]:
    by_name = sorted(photos, key=lambda p: p.name.lower())
    if s.sort == 'manual':
        rank = {name: i for i, name in enumerate(s.order)}
        return sorted(by_name, key=lambda p: (rank.get(p.name, len(rank)), p.name.lower()))
    if s.sort == 'taken':
        from .renditions import exif_summary_file
        def taken(p: Photo):
            return str(exif_summary_file(p.path).get('taken') or '9999'), p.name.lower()
        return sorted(by_name, key=taken)
    return by_name


class Library:
    def __init__(self, root: str):
        self.root = os.path.abspath(root)

    def galleries(self) -> list[Gallery]:
        if not os.path.isdir(self.root):
            raise LibraryError(f'Library folder {self.root} does not exist')
        out = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if not is_clutter_dir(d) and not d.startswith('_'))
            photos = [f for f in filenames if f.lower().endswith(PHOTO_EXTENSIONS) and not is_clutter_file(f)]
            if not photos and GALLERY_FILE not in filenames:
                continue
            settings_path = os.path.join(dirpath, GALLERY_FILE)
            settings = GallerySettings.load(settings_path) if os.path.exists(settings_path) else GallerySettings()
            items = []
            for name in photos:
                full = os.path.join(dirpath, name)
                st = os.stat(full)
                items.append(Photo(full, name, st.st_size, st.st_mtime))
            rel = os.path.relpath(dirpath, self.root)
            out.append(Gallery(dirpath, '' if rel == '.' else rel.replace(os.sep, '/'), settings, _sort(items, settings)))
        slugs: dict[str, str] = {}
        for g in out:
            if g.slug in slugs:
                raise LibraryError(f'Galleries "{slugs[g.slug]}" and "{g.rel}" both become /{g.slug}/; rename one')
            slugs[g.slug] = g.rel
        return out

    def gallery(self, ref: str) -> Gallery:
        ref = ref.strip('/')
        for g in self.galleries():
            if ref in (g.rel, g.slug):
                return g
        raise LibraryError(f'No gallery {ref!r} in {self.root}')
