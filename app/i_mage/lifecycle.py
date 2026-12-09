"""Gallery lifecycle: when a gallery has run its course, park it in the Outbox or archive it.

A gallery EXPIRES when
  - its archive date (gallery.yaml `archive_on`) has come, or
  - it is private, has had shares, and the last of them has ended (expired or revoked) - after the
    gallery was last restored from the archive.
Public and unlisted galleries only expire by date.

After the grace period (Settings, or the gallery's `grace_days`) the gallery is DUE. What then happens is the
gallery's `lifecycle` (or the global default): `off` nothing, `outbox` wait in the admin's Outbox for a decision,
`archive` archived automatically (needs ARCHIVE_DIR; without it the gallery waits in the Outbox instead).
"Keep" in the Outbox sets `hold_until`, which pushes the due date out by one grace period.

ARCHIVING moves a gallery's files out of the library into ARCHIVE_DIR/<year archived>/<gallery path> - as a
folder, a .zip or a .tar - with an archive.json describing it, ends its shares, and the next publish removes
it from the bucket. RESTORE puts it back (under a new name if the old one is taken) and restarts its clock.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import tarfile
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from .library import GALLERY_FILE, Gallery, Library, LibraryError, is_clutter_dir, is_clutter_file, is_disposable

ACTIONS = ('off', 'outbox', 'archive')
FORMATS = ('folder', 'zip', 'tar')
MANIFEST = 'archive.json'


class LifecycleError(LibraryError):
    pass


def parse_day(value) -> date | None:
    """gallery.yaml dates: 'YYYY-MM-DD' (or a YAML date). '' / None = not set."""
    if value in (None, ''):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError as e:
        raise LibraryError(f'{value!r} is not a date (use YYYY-MM-DD)') from e


def _start_of(day: date) -> datetime:
    return datetime.combine(day, time(0), tzinfo=timezone.utc)


def _parse_ts(text: str | None) -> datetime | None:
    if not text:
        return None
    t = datetime.fromisoformat(text)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


@dataclass
class Status:
    rel: str
    title: str
    action: str  # effective: off | outbox | archive
    state: str  # ok (not expired) | scheduled (archive date ahead) | waiting (in grace) | due
    reason: str = ''
    expired_at: datetime | None = None
    due_at: datetime | None = None

    def to_json(self) -> dict:
        return {'rel': self.rel, 'title': self.title, 'action': self.action, 'state': self.state,
                'reason': self.reason, 'expired_at': self.expired_at.isoformat() if self.expired_at else None,
                'due_at': self.due_at.isoformat() if self.due_at else None}


def status(gal: Gallery, shares: list, default_action: str, default_grace: int, now: datetime) -> Status:
    st = gal.settings
    action = st.lifecycle if st.lifecycle != 'default' else default_action
    grace = timedelta(days=st.grace_days if st.grace_days is not None else default_grace)
    out = Status(gal.rel, gal.title, action, 'ok')
    if action == 'off':
        return out
    candidates = []  # (expired_at, reason)
    archive_on = parse_day(st.archive_on)
    if archive_on:
        candidates.append((_start_of(archive_on), f'Archive date {archive_on.isoformat()}'))
    if st.visibility == 'private':
        mine = [s for s in shares if s.gallery == gal.rel]
        # whole days: a share that ended any time on the restore day ended before the restore
        restored = _start_of(parse_day(st.restored)) + timedelta(days=1) if st.restored else None
        if mine and not any(s.active(now) for s in mine):
            ended = max(_parse_ts(s.revoked) or _parse_ts(s.expires) for s in mine)
            if restored is None or ended > restored:
                n = len(mine)
                candidates.append((ended, 'Its share ended' if n == 1 else f'All {n} of its shares ended'))
    if not candidates:
        return out
    expired_at, reason = min(candidates, key=lambda c: c[0])
    due = expired_at + grace
    hold = parse_day(st.hold_until)
    if hold:  # "kept until Dec 20" = through the end of that day
        due = max(due, _start_of(hold) + timedelta(days=1))
    out.expired_at, out.due_at, out.reason = expired_at, due, reason
    out.state = 'due' if now >= due else 'scheduled' if now < expired_at else 'waiting'
    return out


def statuses(library_dir: str, shares: list, default_action: str, default_grace: int, now: datetime) -> list[Status]:
    out = []
    for gal in Library(library_dir).galleries():
        if gal.rel:
            out.append(status(gal, shares, default_action, default_grace, now))
    return out


# ----- archive files ---------------------------------------------------------------------------------------

def _files(folder: str) -> list[str]:
    """The gallery's own files (photos, gallery.yaml, anything else at its top level); not sub-folders."""
    return sorted(n for n in os.listdir(folder)
                  if os.path.isfile(os.path.join(folder, n)) and not is_clutter_file(n))


def _unique(path: str) -> str:
    base, ext = path, ''
    for e in ('.zip', '.tar'):
        if path.endswith(e):
            base, ext = path[:-len(e)], e
    n, out = 2, path
    while os.path.exists(out):
        out = f'{base} ({n}){ext}'
        n += 1
    return out


def archive_gallery(library_dir: str, archive_dir: str, rel: str, fmt: str, share_store, now: datetime,
                    progress=print) -> dict:
    if fmt not in FORMATS:
        raise LifecycleError(f'format must be one of {", ".join(FORMATS)}')
    if not archive_dir:
        raise LifecycleError('archiving needs ARCHIVE_DIR (a folder mounted into the container)')
    gal = Library(library_dir).gallery(rel)
    folder = gal.path
    for d in os.listdir(folder):
        sub = os.path.join(folder, d)
        if os.path.isdir(sub) and not is_clutter_dir(d) and not d.startswith('_'):
            for _dp, _dn, fs in os.walk(sub):
                if fs:
                    raise LifecycleError(f'{rel} has folders inside it; archive or move those first')
    names = _files(folder)
    size = sum(os.path.getsize(os.path.join(folder, n)) for n in names)
    ended = []
    for sh in share_store.all():
        if sh.gallery == gal.rel:
            if sh.active(now):
                sh.revoked = now.isoformat()
                share_store.save(sh)
                ended.append(sh.id)
    manifest = {'rel': gal.rel, 'title': gal.title, 'archived': now.isoformat(), 'format': fmt,
                'photos': len(gal.photos), 'bytes': size, 'visibility': gal.settings.visibility,
                'files': names, 'version': 1}
    year_dir = os.path.join(archive_dir, str(now.year))
    dest = _unique(os.path.join(year_dir, gal.rel) + ('' if fmt == 'folder' else '.' + fmt))
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    partial = os.path.join(os.path.dirname(dest), '.' + os.path.basename(dest) + '.partial')
    if os.path.lexists(partial):
        shutil.rmtree(partial) if os.path.isdir(partial) else os.remove(partial)
    progress(f'Archiving "{gal.title}": {len(names)} files, {size / 1e6:.1f} MB as {fmt}')
    payload = json.dumps(manifest, indent=2).encode()
    if fmt == 'folder':
        os.makedirs(partial)
        for i, n in enumerate(names, 1):
            shutil.copy2(os.path.join(folder, n), os.path.join(partial, n))
            if i % 25 == 0:
                progress(f'  {i}/{len(names)}')
        with open(os.path.join(partial, MANIFEST), 'wb') as f:
            f.write(payload)
    elif fmt == 'zip':
        with zipfile.ZipFile(partial, 'w', zipfile.ZIP_STORED, allowZip64=True) as zf:
            zf.writestr(MANIFEST, payload)  # first, so listing an archive reads only its start
            for i, n in enumerate(names, 1):
                zf.write(os.path.join(folder, n), n)
                if i % 25 == 0:
                    progress(f'  {i}/{len(names)}')
    else:
        with tarfile.open(partial, 'w', format=tarfile.PAX_FORMAT) as tf:
            info = tarfile.TarInfo(MANIFEST)
            info.size, info.mtime = len(payload), int(now.timestamp())
            tf.addfile(info, io.BytesIO(payload))
            for i, n in enumerate(names, 1):
                tf.add(os.path.join(folder, n), n, recursive=False)
                if i % 25 == 0:
                    progress(f'  {i}/{len(names)}')
    _verify(partial, fmt, manifest)
    os.replace(partial, dest)
    # Only now, with a verified copy in place, do the originals leave the library.
    for n in names:
        os.remove(os.path.join(folder, n))
    leftovers = [n for n in os.listdir(folder) if not is_disposable(n, os.path.isdir(os.path.join(folder, n)))]
    if not leftovers:
        shutil.rmtree(folder)
        _prune_empty(os.path.dirname(folder), library_dir)
    progress(f'Archived to {dest}' + (f'; ended {len(ended)} share(s)' if ended else ''))
    return {'path': dest, 'ended_shares': ended, **manifest}


def _verify(path: str, fmt: str, manifest: dict) -> None:
    """Every file is in the archive at its full size before anything is removed from the library."""
    want = set(manifest['files'])
    if fmt == 'folder':
        have = set(os.listdir(path))
    elif fmt == 'zip':
        with zipfile.ZipFile(path) as zf:
            bad = zf.testzip()
            if bad:
                raise LifecycleError(f'archive check failed at {bad}')
            have = set(zf.namelist())
    else:
        with tarfile.open(path) as tf:
            have = set(tf.getnames())
    missing = want - have
    if missing:
        raise LifecycleError(f'archive is missing {len(missing)} file(s), e.g. {sorted(missing)[0]}; nothing was removed')


def _prune_empty(folder: str, root: str) -> None:
    root = os.path.realpath(root)
    folder = os.path.realpath(folder)
    while folder.startswith(root + os.sep):
        try:
            if os.listdir(folder):
                return
            os.rmdir(folder)
        except OSError:
            return
        folder = os.path.dirname(folder)


# ----- listing and restoring ---------------------------------------------------------------------------------

def _read_manifest(path: str) -> dict | None:
    try:
        if os.path.isdir(path):
            with open(os.path.join(path, MANIFEST), encoding='utf-8') as f:
                return json.load(f)
        if path.endswith('.zip'):
            with zipfile.ZipFile(path) as zf:
                return json.loads(zf.read(MANIFEST))
        if path.endswith('.tar'):
            with tarfile.open(path) as tf:
                first = tf.next()
                if first is not None and first.name == MANIFEST:
                    return json.loads(tf.extractfile(first).read())
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, tarfile.TarError):
        return None
    return None


def list_archives(archive_dir: str) -> list[dict]:
    """Everything archived, newest first. `id` is the path inside ARCHIVE_DIR."""
    if not archive_dir or not os.path.isdir(archive_dir):
        return []
    out = []
    for dirpath, dirnames, files in os.walk(archive_dir):
        dirnames[:] = [d for d in dirnames if not is_clutter_dir(d)]
        if MANIFEST in files:
            m = _read_manifest(dirpath)
            if m:
                out.append(dict(m, id=os.path.relpath(dirpath, archive_dir), size_on_disk=m.get('bytes', 0)))
            dirnames[:] = []  # a gallery folder: nothing archived inside it
            continue
        for f in files:
            if f.endswith(('.zip', '.tar')) and not f.startswith('.'):
                p = os.path.join(dirpath, f)
                m = _read_manifest(p)
                if m:
                    out.append(dict(m, id=os.path.relpath(p, archive_dir), size_on_disk=os.path.getsize(p)))
    out.sort(key=lambda m: m.get('archived', ''), reverse=True)
    return out


def _archive_path(archive_dir: str, archive_id: str) -> str:
    root = os.path.realpath(archive_dir)
    path = os.path.realpath(os.path.join(root, archive_id))
    if not path.startswith(root + os.sep) or not os.path.exists(path):
        raise LifecycleError(f'no archive {archive_id!r}')
    return path


def _safe_name(name: str) -> bool:
    return bool(name) and '/' not in name and '\\' not in name and name not in ('.', '..') and not name.startswith('.')


def restore_archive(library_dir: str, archive_dir: str, archive_id: str, today: date, progress=print) -> dict:
    path = _archive_path(archive_dir, archive_id)
    m = _read_manifest(path)
    if not m:
        raise LifecycleError(f'{archive_id} has no readable {MANIFEST}')
    rel = str(m['rel']).strip('/')
    target = os.path.join(library_dir, rel)
    if os.path.exists(target):
        target = _unique(target + ' (restored)')
    partial = os.path.join(os.path.dirname(target), '.' + os.path.basename(target) + '.restoring')
    if os.path.lexists(partial):
        shutil.rmtree(partial)
    os.makedirs(partial)
    progress(f'Restoring "{m.get("title") or rel}" to {os.path.relpath(target, library_dir)}')
    if os.path.isdir(path):
        for n in os.listdir(path):
            if n != MANIFEST and _safe_name(n) and os.path.isfile(os.path.join(path, n)):
                shutil.copy2(os.path.join(path, n), os.path.join(partial, n))
    elif path.endswith('.zip'):
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if info.filename != MANIFEST and _safe_name(info.filename) and not info.is_dir():
                    with zf.open(info) as src, open(os.path.join(partial, info.filename), 'wb') as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)
    else:
        with tarfile.open(path) as tf:
            for info in tf:
                if info.name != MANIFEST and _safe_name(info.name) and info.isfile():
                    with tf.extractfile(info) as src, open(os.path.join(partial, info.name), 'wb') as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)
    missing = set(m.get('files') or []) - set(os.listdir(partial))
    if missing:
        shutil.rmtree(partial)
        raise LifecycleError(f'the archive is missing {len(missing)} file(s); nothing was restored')
    _restart_clock(os.path.join(partial, GALLERY_FILE), today)
    os.replace(partial, target)
    if os.path.isdir(path):
        shutil.rmtree(path)
    else:
        os.remove(path)
    _prune_empty(os.path.dirname(path), archive_dir)
    new_rel = os.path.relpath(target, library_dir).replace(os.sep, '/')
    progress(f'Restored {m.get("photos", "?")} photos to {new_rel}')
    return {'rel': new_rel, 'title': m.get('title'), 'photos': m.get('photos')}


def _restart_clock(gallery_yaml: str, today: date) -> None:
    """A restored gallery starts fresh: its old ended shares and dates no longer count."""
    import yaml
    data = {}
    if os.path.exists(gallery_yaml):
        with open(gallery_yaml, encoding='utf-8') as f:
            data = yaml.safe_load(f) or {}
    for k in ('archive_on', 'hold_until'):
        data.pop(k, None)
    data['restored'] = today.isoformat()
    with open(gallery_yaml, 'w', encoding='utf-8') as f:
        f.write('# Gallery settings (edited by the I-Mage admin; hand edits are fine too).\n')
        yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True, default_flow_style=False)


# ----- zip download --------------------------------------------------------------------------------------------

class _Pipe:
    """A write-only, non-seekable sink: zipfile then writes streaming-friendly entries (data descriptors)."""

    def __init__(self):
        self.buf = bytearray()

    def write(self, b) -> int:
        self.buf += b
        return len(b)

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        out = bytes(self.buf)
        self.buf.clear()
        return out


def zip_stream(files: list[tuple[str, str]], chunk: int = 1 << 20):
    """Yield a zip of (name in zip, path) pairs as it is written, without temp files. Stored, not
    compressed: photos don't shrink, and this keeps it fast."""
    pipe = _Pipe()
    with zipfile.ZipFile(pipe, 'w', zipfile.ZIP_STORED, allowZip64=True) as zf:
        for arcname, path in files:
            info = zipfile.ZipInfo.from_file(path, arcname)
            info.compress_type = zipfile.ZIP_STORED
            with open(path, 'rb') as src, zf.open(info, 'w', force_zip64=True) as dst:
                while True:
                    block = src.read(chunk)
                    if not block:
                        break
                    dst.write(block)
                    if len(pipe.buf) >= chunk:
                        yield pipe.take()
            yield pipe.take()
    yield pipe.take()
