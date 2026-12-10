"""Encrypted client shares.

A share is a link to one gallery: https://photos.example.com/shares/<id>/#k=<link secret>
Its state (keys included) lives in <DATA_DIR>/shares/<id>.json, mode 600. The bucket only ever holds:

  shares/.i-mage-shares         marker (this prefix is managed by I-Mage)
  shares/_app/…                 the share viewer's code + theme (no secrets, nothing share-specific)
  shares/<id>/index.html        the same generic page for every share: no title, no names
  shares/<id>/meta.json         how to unlock: KDF, salt, wrapped key, expiry (see sharecrypto.py)
  shares/<id>/index.bin         encrypted: title, photo list, captions, EXIF, original file names
  shares/<id>/o/<hmac>.bin      encrypted renditions, zoom tiles and (if allowed) original chunks

Expired and revoked shares are deleted from the bucket by the next publish, except their generic
index.html, which then tells the client the gallery has ended. Anyone who already
downloaded photos keeps them, as with any delivery.
"""
from __future__ import annotations

import json
import os
import re
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

from . import sharecrypto as sc
from .formats import mime_of
from .library import Library, LibraryError
from .site_builder import _asset_label, IMMUTABLE, Obj, SiteBuilder

SHARES_PREFIX = 'shares/'
SHARES_MARKER = '.i-mage-shares'
NO_STORE = 'no-store'
CHUNK = 8 * 1024 * 1024  # originals are encrypted in 8 MiB pieces


class ShareError(LibraryError):
    pass


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def parse_expiry(text: str | None, default_days: int, now: datetime | None = None) -> str | None:
    """'30d', '6w', '2027-01-31' (end of that day, UTC), 'never'. None -> the default (0 days = never)."""
    now = now or now_utc()
    if text is None:
        return None if default_days == 0 else (now + timedelta(days=default_days)).isoformat()
    text = text.strip().lower()
    if text in ('never', 'none', '0', '0d'):
        return None
    m = re.fullmatch(r'(\d+)\s*([dw])', text)
    if m:
        days = int(m.group(1)) * (7 if m.group(2) == 'w' else 1)
        if not 1 <= days <= 3650:
            raise ShareError('expiry must be between 1 day and 10 years')
        return (now + timedelta(days=days)).isoformat()
    try:
        day = datetime.strptime(text, '%Y-%m-%d').replace(tzinfo=timezone.utc)
    except ValueError as e:
        raise ShareError(f'expiry must look like 30d, 6w, 2027-01-31 or never; got {text!r}') from e
    end = day + timedelta(days=1) - timedelta(seconds=1)
    if end <= now:
        raise ShareError(f'{text} is already in the past')
    return end.isoformat()


@dataclass
class Share:
    id: str
    gallery: str  # library-relative path
    created: str
    link: str  # base64url link secret (goes in the URL fragment)
    content: str  # base64url content key
    meta: dict  # public unlock data (meta.json)
    expires: str | None = None
    downloads: str = 'default'  # default | yes | no
    title: str = ''  # overrides the gallery title
    password: bool = False
    revoked: str | None = None
    note: str = ''  # admin-only label, never published
    preview: bool = False  # link previews show the title and the cover (unencrypted); off = a branded card only

    def expired(self, now: datetime | None = None) -> bool:
        return bool(self.expires) and datetime.fromisoformat(self.expires) <= (now or now_utc())

    def active(self, now: datetime | None = None) -> bool:
        return not self.revoked and not self.expired(now)

    def status(self, now: datetime | None = None) -> str:
        return 'revoked' if self.revoked else 'expired' if self.expired(now) else 'active'

    def path(self) -> str:
        return f'{SHARES_PREFIX}{self.id}/'

    def url(self, base_url: str = '') -> str:
        return f'{base_url.rstrip("/")}/{self.path()}#k={self.link}'

    def set_secret(self, password: str | None) -> None:
        """(Re)wrap the content key for the link alone, or link + password. Content stays as is."""
        self.meta = sc.make_meta(self.id, sc.unb64u(self.link), sc.unb64u(self.content), password=password,
                                 expires=self.expires)
        self.password = bool(password)

    def set_expiry(self, expires: str | None) -> None:
        self.expires = expires
        self.meta = dict(self.meta, exp=expires)


def new_share_id() -> str:
    """16 URL-safe characters that never start with - or _ (a leading dash reads as an option on the command
    line: `share revoke -x…` failed)."""
    while True:
        sid = secrets.token_urlsafe(12)
        if sid[0].isalnum():
            return sid


class ShareStore:
    def __init__(self, data_dir: str):
        self.dir = os.path.join(data_dir, 'shares')

    def _path(self, share_id: str) -> str:
        return os.path.join(self.dir, f'{share_id}.json')

    def save(self, share: Share) -> None:
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        tmp = self._path(share.id) + '.tmp'
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # holds keys: owner-only
        with os.fdopen(fd, 'w') as f:
            json.dump(asdict(share), f, indent=1)
        os.replace(tmp, self._path(share.id))

    def all(self) -> list[Share]:
        if not os.path.isdir(self.dir):
            return []
        out = []
        for name in sorted(os.listdir(self.dir)):
            if name.endswith('.json'):
                with open(os.path.join(self.dir, name)) as f:
                    out.append(Share(**json.load(f)))
        return sorted(out, key=lambda s: s.created)

    def get(self, ref: str) -> Share:
        """By id or a unique id prefix of at least 4 characters."""
        matches = [s for s in self.all() if s.id == ref or (len(ref) >= 4 and s.id.startswith(ref))]
        if len(matches) != 1:
            raise ShareError(f'no share {ref!r}' if not matches else f'{ref!r} matches several shares; use more of the id')
        return matches[0]

    def create(self, gallery: str, expires: str | None, downloads: str = 'default', password: str | None = None,
               title: str = '', note: str = '', preview: bool = False) -> Share:
        if downloads not in ('default', 'yes', 'no'):
            raise ShareError('downloads must be default, yes or no')
        share = Share(id=new_share_id(), gallery=gallery, created=now_utc().isoformat(),
                      link=sc.b64u(secrets.token_bytes(32)), content=sc.b64u(secrets.token_bytes(32)), meta={},
                      expires=expires, downloads=downloads, title=title.strip(), note=note.strip(),
                      preview=bool(preview))
        share.set_secret(password)
        self.save(share)
        return share


@dataclass
class EncObj(Obj):
    """An object encrypted on the way out (lazily: the plan only needs its size)."""
    keys: sc.ShareKeys | None = None
    logical: str = ''
    offset: int = 0
    length: int | None = None
    plain: bytes | None = field(default=None, repr=False)

    @property
    def size(self) -> int:
        if self.plain is not None:
            n = len(self.plain)
        elif self.length is not None:
            n = self.length
        else:
            n = os.path.getsize(self.path or '')
        return n + sc.OVERHEAD

    @property
    def md5(self) -> str:
        # Encryption is deterministic (synthetic IV), so unchanged content gives the same bytes and is
        # skipped. Only asked for mutable objects whose size already matches (small: indexes, manifests).
        import hashlib
        return hashlib.md5(self.read()).hexdigest()

    @property
    def publishable_path(self) -> str | None:
        return None  # the file on disk is the PLAINTEXT: never publish it

    def read(self) -> bytes:
        if self.plain is not None:
            data = self.plain
        else:
            with open(self.path or '', 'rb') as f:
                f.seek(self.offset)
                data = f.read() if self.length is None else f.read(self.length)
        assert self.keys is not None
        return self.keys.encrypt(self.logical, data)


class ShareBuilder:
    """Objects for every active share, keyed relative to shares/ (same layout on disk and in the bucket)."""

    def __init__(self, site_builder: SiteBuilder, store: ShareStore, default_downloads: bool):
        self.sb = site_builder
        self.store = store
        self.default_downloads = default_downloads

    def galleries(self, shares: list[Share]) -> dict:
        lib: Library = self.sb.library
        out = {}
        for share in shares:
            try:
                out[share.id] = lib.gallery(share.gallery)
            except LibraryError as e:
                raise ShareError(f'share {share.id} points at gallery {share.gallery!r}, which no longer exists. '
                                 f'Move it with `share update {share.id} --gallery NEW` or revoke it.') from e
        return out

    def downloads_allowed(self, share: Share, gallery) -> bool:
        if share.downloads != 'default':
            return share.downloads == 'yes'
        if gallery.settings.downloads != 'default':
            return gallery.settings.downloads == 'yes'
        return self.default_downloads

    def build(self, now: datetime | None = None) -> dict[str, Obj]:
        everything = self.store.all()
        shares = [s for s in everything if s.active(now)]
        objects: dict[str, Obj] = {}
        assets = self.sb._assets(objects, prefix='_app/', extra_js=('share-crypto', 'share'))
        galleries = self.galleries(shares)
        for share in shares:
            self._share(share, galleries[share.id], assets, objects)
        for share in everything:
            if not share.active(now):  # only the generic page stays: it tells the client the gallery ended
                objects[f'{share.id}/index.html'] = self._page(share, assets, None)
        objects[SHARES_MARKER] = Obj(SHARES_MARKER, 'application/json', NO_STORE, data=b'{"app":"i-mage"}')
        titles = {sh.id: sh.title or (galleries[sh.id].title if sh.id in galleries else '') or sh.id[:8]
                  for sh in everything}
        for k, o in objects.items():
            if o.unit is not None:
                continue
            sid = k.split('/', 1)[0]
            if '/' in k and sid != '_app':  # an ended share's page, or a share's own page files
                ended = '' if sid in galleries else ' (ended)'
                o.unit = (f'{sid}/page', f'Share · {titles.get(sid, sid)}{ended}', 'Share page')
            else:
                o.unit = (k, 'Share viewer', 'Marker' if k == SHARES_MARKER else _asset_label(k))
        return objects

    def _share(self, share: Share, gallery, assets: dict, objects: dict) -> None:
        keys = sc.ShareKeys(sc.unb64u(share.content))
        base = f'{share.id}/'
        downloads = self.downloads_allowed(share, gallery)
        ids: set = set()
        photos = []

        group = f'Share · {share.title or gallery.title}'
        page = (f'{base}page', group, 'Share page')

        def add(logical: str, unit: tuple = page, **kw) -> None:
            name = keys.name(logical)
            key = f'{base}o/{name}.bin'  # an extension: the proxy treats extension-less paths as folders
            objects[key] = EncObj(key, 'application/octet-stream', IMMUTABLE, keys=keys, logical=logical, unit=unit, **kw)

        wm = self.sb.watermark_for(gallery)
        cover_entry = None
        for photo in gallery.photos:
            e = self.sb._photo_entry(photo, ids, wm)
            m = e['manifest']
            ck = self.sb.publish_folder(e['key'], m)[2:-1]  # r/<ck>/ -> <ck>
            folder = self.sb.store.folder(e['key'])
            unit = (f'{base}p/{ck}', group, photo.name)
            for w in m['widths']:
                add(f'w/{ck}/{w["width"]}', unit, path=os.path.join(folder, w['file']))
            tiles = m.get('tiles') or {}
            for lv in tiles.get('levels', []):
                for c in range(lv['cols']):
                    for r in range(lv['rows']):
                        add(f't/{ck}/{lv["level"]}/{c}_{r}', unit, path=os.path.join(folder, 'tiles', str(lv['level']), f'{c}_{r}.jpg'))
            entry = self.sb.photo_json(e)
            entry['ck'] = ck
            if cover_entry is None or (gallery.cover and photo.name == gallery.cover.name):
                cover_entry = (e, folder)
            if downloads:
                size = os.path.getsize(photo.path)
                chunks = max(1, -(-size // CHUNK))
                for i in range(chunks):
                    add(f'o/{e["content_key"]}/{i}', unit, path=photo.path, offset=i * CHUNK, length=min(CHUNK, size - i * CHUNK))
                entry['o'] = {'n': photo.name, 's': size, 'k': e['content_key'], 'c': chunks, 'm': mime_of(photo.name)}
            photos.append(entry)
        site = self.sb.site
        index = {
            'v': 1, 'title': share.title or gallery.title, 'description': gallery.settings.description,
            'site': site.title, 'downloads': downloads, 'expires': share.expires, 'photos': photos,
        }
        objects[f'{base}index.bin'] = EncObj(f'{base}index.bin', 'application/octet-stream', NO_STORE, keys=keys,
                                             logical='index', plain=json.dumps(index, separators=(',', ':')).encode())
        objects[f'{base}meta.json'] = Obj(f'{base}meta.json', 'application/json', NO_STORE,
                                          data=json.dumps(share.meta, sort_keys=True).encode())
        card = None
        if share.preview and cover_entry and site.base_url:
            # Opted in: the title and one cover image are published unencrypted for link-preview apps.
            e, folder = cover_entry
            m = e['manifest']
            w = max([x for x in m['widths'] if x['width'] <= 1200] or m['widths'][:1], key=lambda x: x['width'])
            objects[f'{base}preview.jpg'] = Obj(f'{base}preview.jpg', 'image/jpeg', NO_STORE,
                                                path=os.path.join(folder, w['file']))
            card = {'title': share.title or gallery.title,
                    'description': gallery.settings.description or f'Photos shared by {site.title}',
                    'image': f'{site.base_url}/{SHARES_PREFIX}{base}preview.jpg', 'image_w': w['width'],
                    'image_h': w['height'], 'image_type': 'image/jpeg', 'image_alt': share.title or gallery.title,
                    'large': True}
        objects[f'{base}index.html'] = self._page(share, assets, card)

    def _page(self, share: Share, assets: dict, card: dict | None) -> Obj:
        """The share's page. Its link preview is a branded card (site name + logo) unless the share opted in to
        showing its title and cover (`card`); an ended share never shows them."""
        site = self.sb.site
        branded = {'title': f'Private gallery · {site.title}',
                   'description': f'{site.title} shared a private photo gallery with you. Open the full link to see it.'}
        branded.update(self.sb.logo_card(assets, SHARES_PREFIX))
        page = self.sb._page('share.html', f'{SHARES_PREFIX}{share.id}/index.html', '../', assets,
                             card=card or branded, asset_prefix=SHARES_PREFIX)
        page.key, page.cache = f'{share.id}/index.html', NO_STORE
        return page
