"""Everything the admin changes on disk: the Inbox, the ingest folder, galleries and their photos.

  <INBOX_DIR>/                 default <library>/_inbox (the library scan skips folders starting with _)
    2026-12-04 14.32 Upload/   one folder per import (or per capture day, see inbox.grouping)
    .incoming/                 files being received; moved into a batch once complete
    2026-12-04 14.32 Smith/    a folder dropped in the ingest folder: one batch, named after it, keeping its
      Ceremony/...             subfolders, with a .i-mage-folder marker (JSON: the folder's name). The Inbox
      .i-mage-folder           shows it as a folder, and makes galleries from it and its subfolders.
  <TRASH_DIR>/                 default <library>/_trash: deleted photos until the trash is emptied
    2026-12-04/<where it was>/<file>

Photos are only ever moved (rename on the same disk), never re-encoded or rewritten. Galleries keep being
plain folders with a gallery.yaml, so everything still works without the admin.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import shutil
import threading
import time
from dataclasses import dataclass
from datetime import datetime

import yaml

from .library import (GALLERY_FILE, GallerySettings, Library, LibraryError, is_clutter_dir, is_clutter_file,
                      is_disposable, slugify)
from .formats import LABELS, PHOTO_EXTENSIONS as _EXTS, check as check_format, is_photo_name
from .renditions import exif_summary_file

FOLDER_MARK = '.i-mage-folder'  # in a batch made from an ingest folder: that folder's name

log = logging.getLogger('i_mage.curate')

INCOMING = '.incoming'
_BAD_NAME = re.compile(r'[^\w.\- ()+,&@]')


class CurateError(LibraryError):
    pass


def safe_filename(name: str) -> str:
    """A plain file name from whatever the browser or a drop folder gave us (never a path)."""
    name = os.path.basename((name or '').replace('\\', '/')).strip()
    name = _BAD_NAME.sub('_', name).lstrip('._ ')
    stem, ext = os.path.splitext(name)
    if ext.lower() not in _EXTS:
        raise CurateError(f'{name or "file"}: not a supported photo format ({LABELS}; raw files are not supported)')
    stem = stem[:120] or 'photo'
    return stem + ext.lower()


def safe_segment(seg: str) -> str:
    seg = (seg or '').strip()
    if (not seg or seg in ('.', '..') or seg.startswith('_') or is_clutter_dir(seg) or len(seg) > 100
            or re.search(r'[/\\\x00-\x1f]', seg)):
        raise CurateError(f'{seg!r} is not a usable folder name (no slashes, and not starting with . or _)')
    return seg


def _unique(folder: str, name: str) -> str:
    stem, ext = os.path.splitext(name)
    candidate, n = name, 2
    while os.path.lexists(os.path.join(folder, candidate)):
        candidate, n = f'{stem}-{n}{ext}', n + 1
    return candidate


def _move(src: str, dest: str) -> None:
    try:
        os.rename(src, dest)
    except OSError:
        shutil.move(src, dest)  # another disk: copy (keeps mtime) then delete


def _is_photo(name: str) -> bool:
    return is_photo_name(name) and not is_clutter_file(name)


def _only_clutter(folder: str, keep: tuple = ()) -> bool:
    """True when `folder` holds nothing but built-in clutter (and `keep` names): it counts as empty."""
    for n in os.listdir(folder):
        if n in keep:
            continue
        if not is_disposable(n, os.path.isdir(os.path.join(folder, n))):
            return False
    return True


def _taken_day(path: str) -> str:
    """YYYY-MM-DD the photo was taken (by content, so a temp file without an extension works too)."""
    try:
        taken = str(exif_summary_file(path).get('taken') or '')
        return datetime.strptime(taken[:10], '%Y:%m:%d').strftime('%Y-%m-%d')
    except (OSError, ValueError):
        return 'Undated'


@dataclass
class Received:
    status: str  # added | duplicate
    name: str
    batch: str
    key: str
    existing: str = ''  # for duplicates: where the same photo already is


class Workspace:
    def __init__(self, cfg, settings, keys):
        """keys: callables shared with the preview store (content keys by path)."""
        self.cfg = cfg
        self.settings = settings
        self.keys = keys  # object with key_for(path), known_keys(), moved(old, new), forget(path), remember(path, key)
        self.library = Library(cfg.library_dir)
        self.lock = threading.RLock()
        self._ingest_seen: dict[str, tuple] = {}

    # ----- paths ------------------------------------------------------------------------------------

    @property
    def roots(self) -> dict:
        return {'library': os.path.abspath(self.cfg.library_dir), 'inbox': os.path.abspath(self.cfg.inbox_dir),
                'trash': os.path.abspath(self.cfg.trash_dir)}

    def resolve(self, area: str, rel: str, must_exist: bool = True, photo: bool = True) -> str:
        """An absolute path for (area, relative path), refusing anything that escapes the area."""
        root = self.roots.get(area)
        if root is None:
            raise CurateError(f'unknown area {area!r}')
        rel = (rel or '').replace('\\', '/').strip('/')
        parts = rel.split('/') if rel else []
        if any(p in ('', '.', '..') or p.startswith('.') for p in parts):
            raise CurateError(f'bad path {rel!r}')
        if area == 'library' and any(p.startswith('_') or is_clutter_dir(p) for p in parts):
            raise CurateError(f'bad path {rel!r}')  # the inbox/trash live under the library: reach them by area
        path = os.path.join(root, *parts)
        real = os.path.realpath(path)
        if real != os.path.realpath(root) and not real.startswith(os.path.realpath(root) + os.sep):
            raise CurateError(f'bad path {rel!r}')
        if must_exist and not os.path.exists(path):
            raise CurateError(f'{rel or area} no longer exists (moved or deleted?)')
        if photo and must_exist and not (os.path.isfile(path) and _is_photo(os.path.basename(path))):
            raise CurateError(f'{rel} is not a photo')
        return path

    def rel(self, area: str, path: str) -> str:
        return os.path.relpath(path, self.roots[area]).replace(os.sep, '/')

    def _gallery_dir(self, rel: str) -> str:
        rel = rel.strip('/')
        if not rel:
            raise CurateError('choose a gallery')
        path = self.resolve('library', rel, photo=False)
        if not os.path.isdir(path):
            raise CurateError(f'{rel} is not a folder')
        for area in ('inbox', 'trash'):
            other = os.path.realpath(self.roots[area])
            if os.path.realpath(path) == other or os.path.realpath(path).startswith(other + os.sep):
                raise CurateError(f'{rel} is not a gallery')
        if any(seg.startswith('_') or is_clutter_dir(seg) for seg in rel.split('/')):
            raise CurateError(f'{rel} is not a gallery')
        return path

    # ----- inbox ------------------------------------------------------------------------------------

    def _photos_in(self, folder: str) -> list[dict]:
        out = []
        for name in sorted(os.listdir(folder), key=str.lower):
            full = os.path.join(folder, name)
            if _is_photo(name) and os.path.isfile(full):
                st = os.stat(full)
                out.append({'name': name, 'path': full, 'size': st.st_size, 'mtime': st.st_mtime})
        return out

    def _photos_under(self, folder: str) -> list[dict]:
        """Photos in `folder` and its subfolders, each with 'sub' = its subfolder path ('' at the top)."""
        out = []
        for dirpath, dirnames, _files in os.walk(folder):
            dirnames[:] = sorted((d for d in dirnames if not is_clutter_dir(d)), key=str.lower)
            sub = os.path.relpath(dirpath, folder).replace(os.sep, '/')
            for p in self._photos_in(dirpath):
                p['sub'] = '' if sub == '.' else sub
                out.append(p)
        return out

    def batches(self) -> list[dict]:
        root = self.roots['inbox']
        if not os.path.isdir(root):
            return []
        out = []
        for name in os.listdir(root):
            full = os.path.join(root, name)
            if is_clutter_dir(name) or not os.path.isdir(full):
                continue
            meta = self.batch_meta(name)
            photos = self._photos_under(full) if meta['folder'] else self._photos_in(full)
            if photos:
                out.append({'name': name, 'photos': photos, 'mtime': os.path.getmtime(full),
                            'folder': meta['folder']})
            elif time.time() - os.path.getmtime(full) > 3600:
                self._prune_batch(full)  # an upload that never sent anything
        loose = self._photos_in(root)  # files someone put straight into the inbox folder
        if loose:
            out.append({'name': '', 'photos': loose, 'mtime': max(p['mtime'] for p in loose), 'folder': ''})
        return sorted(out, key=lambda b: (b['name'] if self.settings.get('inbox.grouping') == 'date' else b['mtime']),
                      reverse=True)

    def new_batch(self, label: str = 'Upload') -> str:
        label = re.sub(r'[^\w \-]', '', label).strip()[:40] or 'Upload'
        name = f'{datetime.now().strftime("%Y-%m-%d %H.%M")} {label}'
        with self.lock:
            name = _unique(self.roots['inbox'], name)
            os.makedirs(os.path.join(self.roots['inbox'], name))
        return name

    def batch_meta(self, batch: str) -> dict:
        """{'folder': the ingest folder a batch came from ('' for uploads and loose files)}."""
        meta = {'folder': ''}
        if not batch:
            return meta
        try:
            with open(os.path.join(self._batch_dir(batch), FOLDER_MARK), encoding='utf-8') as f:
                raw = f.read().strip()
        except OSError:
            return meta
        try:
            import json
            data = json.loads(raw)
            if isinstance(data, dict):
                meta['folder'] = str(data.get('folder') or '')[:200]
                return meta
        except ValueError:
            pass
        meta['folder'] = raw[:200]  # 0.6.3 wrote the bare name
        return meta

    def batch_folder(self, batch: str) -> str:
        return self.batch_meta(batch)['folder']

    def _write_mark(self, batch: str, folder: str) -> None:
        import json
        with open(os.path.join(self._batch_dir(batch), FOLDER_MARK), 'w', encoding='utf-8') as f:
            json.dump({'folder': folder}, f)

    def _folder_batch(self, folder: str) -> str:
        """The batch for an ingest folder: the one it is already arriving in, else a new one."""
        root = self.roots['inbox']
        if os.path.isdir(root):
            for name in sorted(os.listdir(root), reverse=True):
                if not is_clutter_dir(name) and os.path.isdir(os.path.join(root, name)) and self.batch_folder(name) == folder:
                    return name
        batch = self.new_batch(folder)
        self._write_mark(batch, folder)
        return batch

    def _batch_dir(self, batch: str) -> str:
        if batch == '':
            return self.roots['inbox']
        return os.path.join(self.roots['inbox'], safe_segment(batch))

    def receive(self, stream, filename: str, batch: str | None = None, limit: int | None = None,
                label: str = 'Upload', keep_batch: bool = False, subdir: str = '') -> Received:
        """Store one incoming photo (from a stream) in the Inbox. Hashes while writing, checks the format,
        skips it if the same photo is already in the library or Inbox (when inbox.duplicates = skip)."""
        name = safe_filename(filename)
        limit = limit or self.cfg.max_upload_mb * 1024 * 1024
        incoming = os.path.join(self.roots['inbox'], INCOMING)
        os.makedirs(incoming, exist_ok=True)
        tmp = os.path.join(incoming, secrets.token_hex(8) + '.part')
        h = hashlib.sha256()
        size = 0
        try:
            with open(tmp, 'wb') as f:
                while True:
                    chunk = stream.read(1 << 20)
                    if not chunk:
                        break
                    if size == 0:
                        try:
                            check_format(name, chunk[:4096])
                        except ValueError as e:
                            raise CurateError(str(e)) from e
                    size += len(chunk)
                    if size > limit:
                        raise CurateError(f'{name} is larger than the {limit // (1024 * 1024)} MB limit')
                    h.update(chunk)
                    f.write(chunk)
            if size == 0:
                raise CurateError(f'{name} is empty')
            key = h.hexdigest()[:24]  # same as renditions.content_key
            if self.settings.get('inbox.duplicates') == 'skip':
                existing = self.keys.known_keys().get(key)
                if existing:
                    os.remove(tmp)
                    where = self._describe(existing)
                    return Received('duplicate', name, batch or '', key, where)
            with self.lock:
                if self.settings.get('inbox.grouping') == 'date' and not keep_batch:
                    batch = _taken_day(tmp)
                elif batch is None:
                    batch = self.new_batch(label)
                folder = self._batch_dir(batch)
                if subdir and batch:  # a subfolder of an ingested folder keeps its place
                    folder = os.path.join(folder, *[safe_segment(p) for p in subdir.split('/') if p])
                os.makedirs(folder, exist_ok=True)
                final = _unique(folder, name)
                dest = os.path.join(folder, final)
                os.replace(tmp, dest)
            self.keys.remember(dest, key)
            log.info('Inbox: %s/%s (%d MB)', batch, final, size // 1_000_000)
            return Received('added', final, batch, key)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def _describe(self, path: str) -> str:
        for area, label in (('inbox', 'Inbox'), ('trash', 'Trash'), ('library', '')):
            root = self.roots[area]
            if path.startswith(root + os.sep):
                rel = self.rel(area, path)
                return f'{label}: {rel}' if label else rel
        return os.path.basename(path)

    # ----- ingest folder ----------------------------------------------------------------------------

    def ingest_once(self, now: float | None = None) -> dict:
        """One pass over INGEST_DIR: bring in every photo that has stopped changing. Returns counts."""
        root = self.cfg.ingest_dir
        result = {'added': 0, 'duplicates': 0, 'failed': 0, 'waiting': 0, 'skipped': 0, 'batch': ''}
        if not root or not os.path.isdir(root):
            return result
        now = now if now is not None else time.time()
        settle = self.settings.get('ingest.settle')
        mode = self.settings.get('ingest.mode')
        done = self._ingested() if mode == 'copy' else {}
        batch = None
        folders: dict = {}  # top-level folder in INGEST_DIR -> its batch
        for dirpath, dirnames, filenames in os.walk(root):
            top = os.path.relpath(dirpath, root).replace(os.sep, '/').split('/')[0]
            top = '' if top == '.' else top
            dirnames[:] = sorted(d for d in dirnames if not is_clutter_dir(d))
            for fname in sorted(filenames):
                if is_clutter_file(fname):
                    continue
                full = os.path.join(dirpath, fname)
                if not _is_photo(fname):
                    result['skipped'] += 1
                    continue
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                sig = (st.st_size, st.st_mtime_ns)
                if mode == 'copy' and done.get(full) == list(sig):
                    continue
                # Ready when it hasn't changed for `settle` seconds, and looked the same on the last pass too.
                seen = self._ingest_seen.get(full)
                self._ingest_seen[full] = sig
                if now - st.st_mtime < settle or seen != sig:
                    result['waiting'] += 1
                    continue
                try:
                    if top:  # a folder of photos: its own batch, whatever the grouping, subfolders kept
                        if top not in folders:
                            folders[top] = self._folder_batch(top)
                        sub = '/'.join(os.path.relpath(dirpath, root).replace(os.sep, '/').split('/')[1:])
                        with open(full, 'rb') as f:
                            r = self.receive(f, fname, folders[top], label=top, keep_batch=True, subdir=sub)
                    else:
                        if batch is None and self.settings.get('inbox.grouping') != 'date':
                            batch = self.new_batch('Ingest')
                        with open(full, 'rb') as f:
                            r = self.receive(f, fname, batch, label='Ingest')
                except (OSError, CurateError) as e:
                    result['failed'] += 1
                    log.warning('Ingest: %s: %s', full, e)
                    continue
                result['added' if r.status == 'added' else 'duplicates'] += 1
                self._ingest_seen.pop(full, None)
                if mode == 'move':
                    os.remove(full)
                else:
                    done[full] = list(sig)
        if mode == 'copy' and (result['added'] or result['duplicates']):
            self._save_ingested(done)
        if mode == 'move':
            self._prune_empty(root, keep_root=True)
        if batch and not os.listdir(self._batch_dir(batch)):
            os.rmdir(self._batch_dir(batch))  # everything was a duplicate
            batch = None
        for b in folders.values():
            self._prune_batch(self._batch_dir(b))  # only duplicates came from that folder
        result['batch'] = batch or ''
        result['folders'] = sorted(b for b in set(folders.values()) if os.path.isdir(self._batch_dir(b)))
        return result

    def _ingested_path(self) -> str:
        return os.path.join(self.cfg.data_dir, 'admin', 'ingested.json')

    def _ingested(self) -> dict:
        try:
            import json
            with open(self._ingested_path()) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save_ingested(self, done: dict) -> None:
        import json
        path = self._ingested_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        live = {p: s for p, s in done.items() if os.path.exists(p)}
        with open(path + '.tmp', 'w') as f:
            json.dump(live, f)
        os.replace(path + '.tmp', path)

    @staticmethod
    def _prune_empty(root: str, keep_root: bool = True) -> None:
        for dirpath, _dirs, _files in sorted(os.walk(root), key=lambda t: -len(t[0])):
            if keep_root and os.path.abspath(dirpath) == os.path.abspath(root):
                continue
            if is_clutter_dir(os.path.basename(dirpath)) and dirpath != root:
                continue
            try:
                if _only_clutter(dirpath):  # emptied (Synology @eaDir, Thumbs.db, .DS_Store … don't count)
                    shutil.rmtree(dirpath)
            except OSError:
                pass

    # ----- galleries --------------------------------------------------------------------------------

    def create_gallery(self, rel: str, title: str = '', visibility: str = 'private') -> str:
        parts = [safe_segment(p) for p in rel.replace('\\', '/').strip('/').split('/')]
        if len(parts) > 5:
            raise CurateError('galleries can be nested at most 5 folders deep')
        rel = '/'.join(parts)
        path = os.path.join(self.roots['library'], *parts)
        slug = '/'.join(slugify(p) for p in parts)
        with self.lock:
            if os.path.exists(os.path.join(path, GALLERY_FILE)):
                raise CurateError(f'there is already a gallery at {rel}')
            for g in self.library.galleries():
                if g.slug == slug:
                    raise CurateError(f'"{g.rel}" already has the web address /{slug}/; pick another name')
            os.makedirs(path, exist_ok=True)
            self._write_settings(path, {'title': title.strip(), 'visibility': visibility})
        return rel

    def gallery_settings(self, rel: str) -> GallerySettings:
        path = os.path.join(self._gallery_dir(rel), GALLERY_FILE)
        return GallerySettings.load(path) if os.path.exists(path) else GallerySettings()

    def update_gallery(self, rel: str, changes: dict) -> GallerySettings:
        allowed = set(GallerySettings.FIELDS)
        unknown = sorted(set(changes) - allowed)
        if unknown:
            raise CurateError(f'unknown gallery setting(s): {", ".join(unknown)}')
        folder = self._gallery_dir(rel)
        with self.lock:
            current = self.gallery_settings(rel)
            data = {k: getattr(current, k) for k in GallerySettings.FIELDS}
            data.update(changes)
            return self._write_settings(folder, data)

    def _write_settings(self, folder: str, data: dict) -> GallerySettings:
        """Validate with the library's own loader, then replace gallery.yaml atomically."""
        defaults = GallerySettings()
        out = {}
        for k in GallerySettings.FIELDS:
            v = data.get(k, getattr(defaults, k))
            if isinstance(v, tuple):
                v = list(v)
            if k == 'visibility' or v != (list(getattr(defaults, k)) if isinstance(getattr(defaults, k), tuple)
                                          else getattr(defaults, k)):
                out[k] = v
        text = ('# Gallery settings (edited by the I-Mage admin; hand edits are fine too).\n'
                + yaml.safe_dump(out, sort_keys=False, allow_unicode=True, default_flow_style=False))
        dest = os.path.join(folder, GALLERY_FILE)
        tmp = os.path.join(folder, '.gallery.yaml.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(text)
        try:
            settings = GallerySettings.load(tmp)
        except LibraryError as e:
            os.remove(tmp)
            raise CurateError(str(e).replace(tmp, GALLERY_FILE)) from e
        os.replace(tmp, dest)
        return settings

    def rename_gallery(self, rel: str, new_rel: str, shares=None) -> str:
        """Move a gallery folder (and any galleries inside it). Shares that point at it follow."""
        old = self._gallery_dir(rel)
        parts = [safe_segment(p) for p in new_rel.replace('\\', '/').strip('/').split('/')]
        new_rel = '/'.join(parts)
        new = os.path.join(self.roots['library'], *parts)
        if new_rel == rel.strip('/'):
            return new_rel
        if os.path.exists(new) and not (os.path.realpath(new) == os.path.realpath(old)):
            raise CurateError(f'{new_rel} already exists')
        if (new_rel + '/').startswith(rel.strip('/') + '/'):
            raise CurateError("a gallery can't be moved inside itself")
        new_slug = '/'.join(slugify(p) for p in parts)
        with self.lock:
            for g in self.library.galleries():
                if g.slug == new_slug and not (g.rel == rel or g.rel.startswith(rel.rstrip('/') + '/')):
                    raise CurateError(f'"{g.rel}" already has the web address /{new_slug}/; pick another name')
            moved = []
            for dirpath, _d, files in os.walk(old):
                moved += [os.path.join(dirpath, f) for f in files if _is_photo(f)]
            os.makedirs(os.path.dirname(new), exist_ok=True)
            _move(old, new)
            for p in moved:
                self.keys.moved(p, new + p[len(old):])
            self._prune_empty_parents(os.path.dirname(old))
            if shares is not None:
                old_rel = rel.strip('/')
                for s in shares.all():
                    if s.gallery == old_rel or s.gallery.startswith(old_rel + '/'):
                        s.gallery = new_rel + s.gallery[len(old_rel):]
                        shares.save(s)
        return new_rel

    def delete_gallery(self, rel: str, shares=None) -> dict:
        """Remove a gallery: its photos go back to the Inbox (nothing is deleted), then the folder goes."""
        folder = self._gallery_dir(rel)
        rel = rel.strip('/')
        if shares is not None:
            using = [s.id for s in shares.all() if s.active() and (s.gallery == rel or s.gallery.startswith(rel + '/'))]
            if using:
                raise CurateError(f'{len(using)} active share(s) show this gallery; revoke them first')
        with self.lock:
            subs = [d for d in os.listdir(folder) if os.path.isdir(os.path.join(folder, d))
                    and not d.startswith('_') and not is_clutter_dir(d)]
            if any(self._has_photos(os.path.join(folder, d)) for d in subs):
                raise CurateError('this gallery has galleries inside it; move or delete those first')
            photos = [p['path'] for p in self._photos_in(folder)]
            batch = ''
            if photos:
                title = self.gallery_settings(rel).title or os.path.basename(rel)
                batch = self.new_batch(f'From {title}')
                self.move_to_inbox_paths(photos, batch)
            gy = os.path.join(folder, GALLERY_FILE)
            if os.path.exists(gy):
                os.remove(gy)
            left = not _only_clutter(folder)
            if not left:
                shutil.rmtree(folder)
                self._prune_empty_parents(os.path.dirname(folder))
            return {'photos': len(photos), 'batch': batch, 'folder_kept': bool(left)}

    def _has_photos(self, folder: str) -> bool:
        for _dirpath, _dirs, files in os.walk(folder):
            if any(_is_photo(f) for f in files):
                return True
        return False

    def _prune_empty_parents(self, folder: str) -> None:
        root = os.path.realpath(self.roots['library'])
        folder = os.path.realpath(folder)
        while folder.startswith(root + os.sep):
            try:
                if os.listdir(folder):
                    return
                os.rmdir(folder)
            except OSError:
                return
            folder = os.path.dirname(folder)

    # ----- photos -----------------------------------------------------------------------------------

    def move_to_gallery(self, refs: list[tuple[str, str]], gallery: str) -> dict:
        dest_dir = self._gallery_dir(gallery)
        moved, dupes = [], []
        with self.lock:
            for area, rel in refs:
                src = self.resolve(area, rel)
                if os.path.dirname(src) == dest_dir:
                    continue
                key = self.keys.key_for(src)
                name = os.path.basename(src)
                existing = os.path.join(dest_dir, name)
                if os.path.exists(existing) and self.keys.key_for(existing) == key:
                    self._to_trash(src, area)  # the very same photo is already there
                    dupes.append(name)
                    continue
                final = _unique(dest_dir, name)
                _move(src, os.path.join(dest_dir, final))
                self.keys.moved(src, os.path.join(dest_dir, final))
                moved.append(final)
                if area == 'inbox':
                    self._prune_batch(os.path.dirname(src))
        return {'moved': moved, 'duplicates': dupes}

    def move_to_inbox(self, refs: list[tuple[str, str]], batch: str | None = None, label: str = 'Returned') -> dict:
        with self.lock:
            paths = [self.resolve(area, rel) for area, rel in refs]
            batch = batch if batch is not None else self.new_batch(label)
            return {'moved': self.move_to_inbox_paths(paths, batch), 'batch': batch}

    def move_to_inbox_paths(self, paths: list[str], batch: str) -> list[str]:
        folder = self._batch_dir(batch)
        os.makedirs(folder, exist_ok=True)
        out = []
        for src in paths:
            final = _unique(folder, os.path.basename(src))
            _move(src, os.path.join(folder, final))
            self.keys.moved(src, os.path.join(folder, final))
            out.append(final)
            self._prune_batch(os.path.dirname(src))
        return out

    def _prune_batch(self, folder: str) -> None:
        """Remove `folder` (a batch or a subfolder in one) and the folders above it, up to and including its
        batch, while they hold nothing but clutter (.DS_Store, Synology @eaDir …) and the folder marker."""
        inbox = os.path.realpath(self.roots['inbox'])
        folder = os.path.realpath(folder)
        while folder.startswith(inbox + os.sep):
            try:
                if not _only_clutter(folder, keep=(FOLDER_MARK,)):
                    return
                shutil.rmtree(folder)
            except OSError:
                return
            folder = os.path.dirname(folder)

    def trash(self, refs: list[tuple[str, str]]) -> int:
        with self.lock:
            paths = [(self.resolve(area, rel), area) for area, rel in refs]
            for src, area in paths:
                self._to_trash(src, area)
            return len(paths)

    def _to_trash(self, src: str, area: str) -> None:
        if area == 'trash':
            return
        rel_dir = os.path.dirname(self.rel(area, src))
        folder = os.path.join(self.roots['trash'], datetime.now().strftime('%Y-%m-%d'),
                              ('Inbox/' if area == 'inbox' else '') + rel_dir)
        os.makedirs(folder, exist_ok=True)
        final = _unique(folder, os.path.basename(src))
        _move(src, os.path.join(folder, final))
        self.keys.moved(src, os.path.join(folder, final))
        if area == 'inbox':
            self._prune_batch(os.path.dirname(src))

    def trash_summary(self) -> dict:
        root = self.roots['trash']
        n = size = 0
        for dirpath, _d, files in os.walk(root):
            for f in files:
                if _is_photo(f):
                    n += 1
                    size += os.path.getsize(os.path.join(dirpath, f))
        return {'photos': n, 'bytes': size}

    def restore_trash(self) -> dict:
        root = self.roots['trash']
        with self.lock:
            paths = [os.path.join(d, f) for d, _x, files in os.walk(root) for f in files if _is_photo(f)]
            if not paths:
                return {'moved': [], 'batch': ''}
            batch = self.new_batch('Restored')
            moved = self.move_to_inbox_paths(paths, batch)
            self._prune_empty(root)
            return {'moved': moved, 'batch': batch}

    def empty_trash(self) -> int:
        root = self.roots['trash']
        with self.lock:
            n = 0
            if not os.path.isdir(root):
                return 0
            for name in os.listdir(root):
                full = os.path.join(root, name)
                for dirpath, _d, files in os.walk(full):
                    for f in files:
                        if _is_photo(f):
                            n += 1
                            self.keys.forget(os.path.join(dirpath, f))
                shutil.rmtree(full) if os.path.isdir(full) else os.remove(full)
            return n

    def reorder(self, gallery: str, names: list[str]) -> GallerySettings:
        folder = self._gallery_dir(gallery)
        present = {p['name'] for p in self._photos_in(folder)}
        order = [n for n in dict.fromkeys(names) if n in present]
        return self.update_gallery(gallery, {'sort': 'manual', 'order': order})
