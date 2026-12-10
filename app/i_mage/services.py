"""Background work for the admin: previews, the ingest watcher and publish jobs.

The admin runs as ONE gunicorn worker process (with threads), so these live in that process:

  Previews   small HDR renditions (400/1200/2400 px, gain maps kept) for the admin's own pages, in
             <DATA_DIR>/previews/. One thread, one photo at a time (a 100 MP decode needs ~1 GB).
  Ingester   checks INGEST_DIR every ingest.interval seconds.
  Jobs       publish runs as a child process (`python -m i_mage publish …`), exactly like the command
             line, with its output parsed for progress. Renders happen in that child, so a crash or a
             memory spike can't take the admin down. One job at a time; the rest queue.
"""
from __future__ import annotations

import collections
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field

from .renditions import RenditionStore, Settings

log = logging.getLogger('i_mage.admin')

PREVIEW_SETTINGS = Settings(widths=(400, 1200, 2400), tiles=False, quality=85)


class Previews:
    def __init__(self, data_dir: str):
        self.store = RenditionStore(data_dir, PREVIEW_SETTINGS, subdir='previews', keys_file='preview-keys.json')
        self._queue: collections.OrderedDict[str, None] = collections.OrderedDict()
        self._failed: dict[str, str] = {}
        self._cv = threading.Condition()
        self._busy = ''
        self._thread: threading.Thread | None = None
        self._stop = False

    # key-cache passthrough for the Workspace
    def key_for(self, path): return self.store.key_for(path)
    def known_keys(self): return self.store.known_keys()
    def moved(self, old, new): self.store.moved(old, new)
    def forget(self, path): self.store.forget(path)
    def remember(self, path, key): self.store.remember(path, key)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name='previews', daemon=True)
        self._thread.start()

    def stop(self) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify_all()

    def info(self, path: str) -> dict:
        """{'key', 'ready', 'hdr', 'w', 'h'} for one photo; queues a render if it has none yet. Never hashes
        or renders in the caller's thread (a page of 500 new photos must still load instantly)."""
        cached = self._cached_key(path)
        if cached:
            m = self.store.manifest(cached)
            if m and m.get('pipeline') == PREVIEW_SETTINGS.fingerprint():
                return {'key': cached, 'ready': True, 'hdr': bool(m.get('hdr')), 'w': m['width'], 'h': m['height'],
                        'exif': m.get('exif') or {}}
        err = self._failed.get(path)
        if err:
            return {'key': cached, 'ready': False, 'error': err}
        self.request([path])
        return {'key': cached, 'ready': False}

    def _cached_key(self, path: str) -> str | None:
        try:
            st = os.stat(path)
        except OSError:
            return None
        with self.store._lock:
            self.store._key_for(None)
            entry = (self.store._keys or {}).get(os.path.abspath(path))
        if entry and entry.get('sig') == f'{st.st_size}:{st.st_mtime_ns}':
            return entry['key']
        return None

    def request(self, paths: list[str], front: bool = False) -> None:
        with self._cv:
            for p in paths:
                if p in self._queue or p == self._busy:
                    continue
                self._queue[p] = None
                if front:
                    self._queue.move_to_end(p, last=False)
            self._cv.notify_all()

    def pending(self) -> int:
        with self._cv:
            return len(self._queue) + (1 if self._busy else 0)

    def drain(self) -> None:
        """Render everything queued, in this thread (tests, and a worker that isn't started)."""
        while True:
            with self._cv:
                if not self._queue:
                    return
                path, _ = self._queue.popitem(last=False)
            self._render(path)

    def _render(self, path: str) -> None:
        try:
            if os.path.isfile(path):
                key = self.store.key_for(path)
                self.store.ensure(path, key=key)
                self._failed.pop(path, None)
        except Exception as e:  # a broken file must not stop the others
            self._failed[path] = str(e)[:300]
            log.warning('Preview failed for %s: %s', path, e)

    def _run(self) -> None:
        while True:
            with self._cv:
                while not self._queue and not self._stop:
                    self._cv.wait()
                if self._stop:
                    return
                path, _ = self._queue.popitem(last=False)
                self._busy = path
            try:
                self._render(path)
            finally:
                with self._cv:
                    self._busy = ''

    def prune(self, live_paths: set) -> int:
        """Delete previews of photos that are gone (not in the library, Inbox or Trash any more)."""
        live = set()
        for p in live_paths:
            k = self._cached_key(p)
            if k:
                live.add(k)
        removed = 0
        for key in os.listdir(self.store.root):
            if key.startswith('.') or key in live:
                continue
            folder = self.store.folder(key)
            if time.time() - os.path.getmtime(folder) < 3600:
                continue  # just made: its photo may be mid-move
            import shutil
            shutil.rmtree(folder, ignore_errors=True)
            removed += 1
        return removed


class Ingester:
    def __init__(self, workspace, settings, on_change=None):
        self.ws = workspace
        self.settings = settings
        self.on_change = on_change
        self.last: dict = {}
        self.last_run = 0.0
        self.error = ''
        self._wake = threading.Event()
        self._stop = False

    @property
    def configured(self) -> bool:
        return bool(self.ws.cfg.ingest_dir)

    def start(self) -> None:
        if self.configured:
            threading.Thread(target=self._run, name='ingest', daemon=True).start()

    def stop(self) -> None:
        self._stop = True
        self._wake.set()

    def poke(self) -> None:
        self._wake.set()

    def _run(self) -> None:
        while not self._stop:
            if self.settings.get('ingest.enabled'):
                try:
                    if not os.path.isdir(self.ws.cfg.ingest_dir):
                        self.error = f'{self.ws.cfg.ingest_dir} does not exist'
                    else:
                        self.last = self.ws.ingest_once()
                        self.error = ''
                        if self.last.get('added') and self.on_change:
                            self.on_change()
                except Exception as e:
                    self.error = str(e)
                    log.exception('Ingest pass failed')
                self.last_run = time.time()
            wait = self.settings.get('ingest.interval')
            if self.last.get('waiting'):  # files still arriving: look again soon, not a whole interval later
                wait = min(wait, self.settings.get('ingest.settle'))
            self._wake.wait(wait)
            self._wake.clear()

    def status(self) -> dict:
        return {'configured': self.configured, 'folder': self.ws.cfg.ingest_dir,
                'enabled': self.settings.get('ingest.enabled'), 'mode': self.settings.get('ingest.mode'),
                'last_run': self.last_run, 'last': self.last, 'error': self.error}


QUEUED, RUNNING, DONE, FAILED, CANCELLED = 'queued', 'running', 'done', 'failed', 'cancelled'
_RENDER = re.compile(r'^\[(\d+)/(\d+)\]')
_UPLOADED = re.compile(r'uploaded (\d+)/(\d+)')
_DELETED = re.compile(r'^  deleted (\d+)/(\d+)')
_PLAN = re.compile(r': (\d+) to upload, (\d+) unchanged, (\d+) to delete')


@dataclass
class Job:
    id: str
    kind: str
    title: str
    args: list
    state: str = QUEUED
    created: float = field(default_factory=time.time)
    started: float = 0.0
    finished: float = 0.0
    phase: str = 'Waiting'
    done: int = 0
    total: int = 0
    returncode: int | None = None
    summary: str = ''
    lines: collections.deque = field(default_factory=lambda: collections.deque(maxlen=3000))
    maps: list = field(default_factory=list)  # publish's change maps (`@map` lines), advanced by progress lines
    saved_changes: dict | None = None  # changes() of an old job whose maps were dropped from the history file
    _proc: subprocess.Popen | None = None

    def to_dict(self, log_lines: int = 0) -> dict:
        d = {'id': self.id, 'kind': self.kind, 'title': self.title, 'state': self.state, 'created': self.created,
             'started': self.started, 'finished': self.finished, 'phase': self.phase, 'done': self.done,
             'total': self.total, 'returncode': self.returncode, 'summary': self.summary}
        d['changes'] = self.changes()
        if log_lines:
            d['log'] = list(self.lines)[-log_lines:]
            d['maps'] = self.maps
        return d

    def changes(self) -> dict | None:
        """Blocks added / updated / removed across the maps (None: not a publish, or from before maps)."""
        if not self.maps:
            return self.saved_changes
        out = {'n': 0, 'u': 0, 'd': 0}
        for m in self.maps:
            for g in m['groups']:
                for k in out:
                    out[k] += g[k]
        return out

    def feed(self, line: str) -> None:
        if line.startswith('@map '):
            try:
                m = json.loads(line[5:])
            except ValueError:
                return
            m['done'] = m['deld'] = 0
            self.maps.append(m)
            return
        m = _DELETED.match(line)
        if m and self.maps:
            self.maps[-1]['deld'] = int(m.group(1))
        self.lines.append(line)
        m = _RENDER.match(line)
        if m:
            self.phase, self.done, self.total = 'Rendering', int(m.group(1)), int(m.group(2))
            return
        if line.startswith('Rendering ') and 'photo' in line:
            n = re.match(r'Rendering (\d+)', line)
            self.phase, self.done, self.total = 'Rendering', 0, int(n.group(1)) if n else 0
            return
        m = _PLAN.search(line)
        if m:
            self.phase, self.done, self.total = 'Uploading', 0, int(m.group(1))
            return
        m = _UPLOADED.search(line)
        if m:
            self.phase, self.done, self.total = 'Uploading', int(m.group(1)), int(m.group(2))
            if self.maps:
                self.maps[-1]['done'] = self.done
            return
        if line.startswith(('Published in', 'Site written', 'Built ')):
            self.summary = line


class Jobs:
    """Runs `python -m i_mage …` child processes one at a time and keeps their output."""

    KEEP = 100  # job history kept (the Publish page shows 10/25/50/all of it)

    def __init__(self, data_dir: str, env: dict | None = None):
        self.history_path = os.path.join(data_dir, 'admin', 'jobs.json')
        self.env = env
        self.env_hook = None  # () -> dict of extra environment for each job (the admin's current settings)
        self.on_finish = None  # callback(job) after a job ends
        self._jobs: collections.OrderedDict[str, Job] = collections.OrderedDict()
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._load_history()
        threading.Thread(target=self._run, name='jobs', daemon=True).start()

    def _load_history(self) -> None:
        try:
            with open(self.history_path) as f:
                for d in json.load(f):
                    job = Job(d['id'], d['kind'], d['title'], [], state=d['state'], created=d['created'],
                              started=d['started'], finished=d['finished'], phase=d['phase'], done=d['done'],
                              total=d['total'], returncode=d['returncode'], summary=d['summary'])
                    job.lines.extend(d.get('log', []))
                    job.maps = d.get('maps') or []
                    job.saved_changes = d.get('changes')
                    if job.state in (QUEUED, RUNNING):  # the admin restarted under it
                        job.state, job.summary = FAILED, 'Interrupted: the admin restarted while this ran.'
                    self._jobs[job.id] = job
        except (OSError, ValueError, KeyError):
            pass

    def _save_history(self) -> None:
        with self._lock:
            jobs = list(self._jobs.values())
            data = [j.to_dict(log_lines=400) for j in jobs]
            for d in data[:-10]:  # change maps only for the latest few: they can be big
                d.pop('maps', None)
        tmp = self.history_path + '.tmp'
        os.makedirs(os.path.dirname(self.history_path), mode=0o700, exist_ok=True)
        with open(tmp, 'w') as f:
            json.dump(data, f)
        os.replace(tmp, self.history_path)

    def submit(self, kind: str, title: str, args: list[str]) -> Job:
        with self._cv:
            for j in self._jobs.values():  # the same job already waiting: don't queue it twice
                if j.state == QUEUED and j.args == args:
                    return j
            job = Job(uuid.uuid4().hex[:12], kind, title, list(args))
            self._jobs[job.id] = job
            while len(self._jobs) > self.KEEP:
                oldest = next(iter(self._jobs.values()))
                if oldest.state in (QUEUED, RUNNING):
                    break
                self._jobs.popitem(last=False)
            self._cv.notify_all()
        self._save_history()
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def all(self) -> list[Job]:
        with self._lock:
            return list(reversed(self._jobs.values()))

    def active(self) -> list[Job]:
        return [j for j in self.all() if j.state in (QUEUED, RUNNING)]

    def cancel(self, job_id: str) -> Job | None:
        with self._cv:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if job.state == QUEUED:
                job.state, job.finished, job.summary = CANCELLED, time.time(), 'Cancelled before it started.'
            elif job.state == RUNNING and job._proc is not None:
                job.state = CANCELLED
                try:
                    os.killpg(job._proc.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError, AttributeError):
                    job._proc.terminate()
        self._save_history()
        return job

    def _run(self) -> None:
        while True:
            with self._cv:
                job = next((j for j in self._jobs.values() if j.state == QUEUED), None)
                while job is None:
                    self._cv.wait()
                    job = next((j for j in self._jobs.values() if j.state == QUEUED), None)
                job.state, job.started, job.phase = RUNNING, time.time(), 'Starting'
            self._execute(job)
            self._save_history()
            if self.on_finish:
                try:
                    self.on_finish(job)
                except Exception:
                    log.exception('on_finish failed')

    def _execute(self, job: Job) -> None:
        pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = dict(self.env if self.env is not None else os.environ)
        if self.env_hook is not None:
            try:
                env.update(self.env_hook())
            except Exception:
                log.exception('job env hook failed')
        env['PYTHONUNBUFFERED'] = '1'
        env['PYTHONPATH'] = pkg_parent + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
        try:
            proc = subprocess.Popen([sys.executable, '-m', 'i_mage', *job.args], cwd=pkg_parent, env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    text=True, bufsize=1, start_new_session=True)
        except OSError as e:
            job.state, job.finished, job.summary = FAILED, time.time(), f'Could not start: {e}'
            return
        job._proc = proc
        assert proc.stdout is not None
        for line in proc.stdout:
            job.feed(line.rstrip('\n'))
        rc = proc.wait()
        job._proc = None
        job.returncode = rc
        job.finished = time.time()
        if job.state == CANCELLED:
            job.summary = 'Cancelled. Anything already uploaded stays; the next publish finishes the job.'
        elif rc == 0:
            job.state, job.phase = DONE, 'Done'
            job.summary = job.summary or 'Finished.'
        else:
            job.state = FAILED
            errors = [ln for ln in job.lines if ln.startswith(('error:', 'Traceback', 'FAILED')) or 'Error' in ln]
            job.summary = (errors[-1] if errors else f'Exited with code {rc}')[:500]
        log.info('Job %s (%s) %s: %s', job.id, job.kind, job.state, job.summary)
