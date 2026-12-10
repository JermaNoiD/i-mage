"""Publish the site: sync its objects to a folder or an S3 bucket (RustFS).

Only changed objects are written: renditions and hashed assets are immutable (same key = same bytes), so
an existing one of the right size is skipped; pages are compared by MD5. Order matters for visitors:
renditions and assets go up first, then pages, then stale objects are deleted, so a live page never
points at a missing file.

Pruning deletes everything under the target that the site no longer contains (a gallery made private
disappears), except `shares/` (encrypted shares). It refuses to touch a target that holds files but no
`.i-mage-site` marker, so pointing it at the wrong bucket/folder cannot wipe it (override: adopt=True).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .site_builder import MARKER, PROTECTED_PREFIXES, Obj


class PublishError(RuntimeError):
    pass


@dataclass
class Existing:
    size: int
    etag: str = ''  # MD5 hex for single-part uploads; '' if unknown


@dataclass
class Plan:
    uploads: list[Obj] = field(default_factory=list)
    deletes: list[str] = field(default_factory=list)
    unchanged: int = 0

    def summary(self) -> str:
        return f'{len(self.uploads)} to upload, {self.unchanged} unchanged, {len(self.deletes)} to delete'


def make_plan(objects: dict[str, Obj], existing: dict[str, Existing], prune: bool, md5_of=None,
              protected: tuple = PROTECTED_PREFIXES) -> Plan:
    plan = Plan()
    for key, obj in objects.items():
        ex = existing.get(key)
        if ex is None or ex.size != obj.size:
            plan.uploads.append(obj)
            continue
        if obj.immutable:
            plan.unchanged += 1
            continue
        etag = ex.etag or (md5_of(key) if md5_of else '')
        if etag == obj.md5:
            plan.unchanged += 1
        else:
            plan.uploads.append(obj)
    if prune:
        plan.deletes = sorted(k for k in existing if k not in objects and not (protected and k.startswith(protected)))
    # Upload order: immutable files, then the marker and other mutable data, pages last.
    plan.uploads.sort(key=lambda o: (0 if o.immutable else 2 if o.key.endswith('.html') else 1, o.key))
    return plan


# ----- the change map: what a publish does, one block per photo or page (the admin draws it) ----------------
# Builders tag each Obj with `unit = (unit id, group, label)`: every tile and width of a photo is one unit,
# grouped by gallery or share. Removed files have no Obj any more, so the last run's labels are remembered
# (`memory`, a small JSON file) to say WHAT was removed. A map is printed as one `@map {json}` line; the
# progress lines that follow (`uploaded n/N`, `deleted n/N`) advance it: a unit is done once the upload
# count passes its last file (`e`, 1-based, in plan order) and, if it lost files, once deletes finished.

MAP_CAP = 400  # changed blocks listed per group; the rest only counted


def guess_unit(key: str, shares: bool) -> str:
    parts = key.split('/')
    if not shares:
        return f'r/{parts[1]}/' if parts[0] == 'r' and len(parts) > 2 else key
    if len(parts) >= 2 and parts[0] != '_app' and not parts[0].startswith('.'):
        return f'{parts[0]}/page' if len(parts) == 2 else f'{parts[0]}/?'
    return key


def _fallback(unit: str, shares: bool) -> tuple[str, str]:
    if not shares:
        if unit.startswith('r/'):
            return 'Removed', 'A photo'
        if unit.endswith('/index.html'):
            return 'Removed', unit[:-len('/index.html')] + ' (gallery page)'
        return 'Site', unit
    if unit.endswith('/page'):
        return 'Removed', f'Share {unit[:-5]} (page)'
    if unit.endswith('/?'):
        return 'Removed', f'Share {unit[:-2]} (photo files)'
    return 'Share viewer', unit


def change_map(name: str, objects: dict[str, Obj], existing: dict[str, Existing], plan: 'Plan',
               shares: bool = False, memory: str | None = None, cap: int = MAP_CAP) -> dict:
    try:
        with open(memory or '') as f:
            prev = json.load(f)
    except (OSError, ValueError):
        prev = {}
    prev_units, prev_keys = prev.get('units', {}), prev.get('keys', {})
    up_index = {o.key: i + 1 for i, o in enumerate(plan.uploads)}
    deleting = set(plan.deletes)
    units: dict[str, dict] = {}

    def unit(key: str, obj: Obj | None) -> dict:
        tag = getattr(obj, 'unit', None) if obj is not None else None
        if tag:
            uid, group, label = tag
        else:
            uid = prev_keys.get(key) or guess_unit(key, shares)
            group, label = prev_units.get(uid) or _fallback(uid, shares)
        u = units.get(uid)
        if u is None:
            u = units[uid] = {'g': group, 'l': label, 'have': 0, 'had': 0, 'e': 0, 'del': 0}
        return u

    for key, obj in objects.items():
        u = unit(key, obj)
        u['have'] += 1
        if key in existing:
            u['had'] += 1
        u['e'] = max(u['e'], up_index.get(key, 0))
    for key in deleting:
        unit(key, None)['del'] += 1
    groups: dict[str, dict] = {}
    for uid, u in units.items():
        if not u['have']:
            state = 'd'
        elif u['e'] == 0 and not u['del']:
            state = 's'
        else:
            state = 'n' if u['had'] == 0 else 'u'
        g = groups.setdefault(u['g'], {'g': u['g'], 'n': 0, 'u': 0, 'd': 0, 's': 0, 'items': [], 'more': 0})
        g[state] += 1
        if state == 's':
            continue
        if len(g['items']) < cap:
            g['items'].append([u['l'], state, u['e'], 1 if u['del'] else 0])
        else:
            g['more'] += 1
    order = {g: i for i, g in enumerate(dict.fromkeys(u['g'] for u in units.values()))}
    tail = ('Site', 'Share viewer', 'Removed')  # shared files after the galleries and shares
    out = sorted(groups.values(), key=lambda g: (g['n'] + g['u'] + g['d'] == 0, g['g'] in tail,
                                                 tail.index(g['g']) if g['g'] in tail else 0, order[g['g']]))
    for g in out:
        g['items'].sort(key=lambda it: (it[2] or 1 << 30, it[0]))
    if memory and objects:
        keep = {'units': {uid: [u['g'], u['l']] for uid, u in units.items() if u['have']},
                'keys': {k: o.unit[0] for k, o in objects.items()
                         if getattr(o, 'unit', None) and o.unit[0] != guess_unit(k, shares)}}
        memory_next[memory] = keep
    return {'t': name, 'up': len(plan.uploads), 'del': len(plan.deletes), 'groups': out}


memory_next: dict[str, dict] = {}  # written by remember() once a publish really happened


def remember(memory: str | None) -> None:
    data = memory_next.pop(memory or '', None)
    if data is None:
        return
    tmp = memory + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(data, f, separators=(',', ':'))
    os.replace(tmp, memory)


class _Progress:
    """`uploaded n/N` lines: often enough to animate, never more than ~4 a second."""

    def __init__(self, log, total: int, word: str = 'uploaded'):
        self.log, self.total, self.word, self.last = log, total, word, 0.0

    def __call__(self, done: int) -> None:
        now = time.monotonic()
        if done == self.total or now - self.last >= 0.25:
            self.last = now
            self.log(f'  {self.word} {done}/{self.total}')


def _check_ownership(existing: dict[str, Existing], adopt: bool, where: str, marker: str, protected: tuple) -> None:
    ours = marker in existing
    others = [k for k in existing if not (protected and k.startswith(protected))]
    if others and not ours and not adopt:
        raise PublishError(f'{where} already holds {len(others)} file(s) that I-Mage did not publish '
                           f'(no {marker} marker), e.g. {others[0]!r}. Publishing would delete them. '
                           f'Use an empty bucket/prefix, or pass --adopt if they really are an old I-Mage site.')


class FolderTarget:
    """A plain folder (for `serve`, or any static web server)."""

    def __init__(self, root: str):
        self.root = os.path.abspath(root)

    def describe(self) -> str:
        return self.root

    def existing(self) -> dict[str, Existing]:
        out = {}
        if not os.path.isdir(self.root):
            return out
        for dirpath, _dirs, files in os.walk(self.root):
            for name in files:
                full = os.path.join(dirpath, name)
                key = os.path.relpath(full, self.root).replace(os.sep, '/')
                out[key] = Existing(os.path.getsize(full))
        return out

    def _md5(self, key: str) -> str:
        h = hashlib.md5()
        with open(os.path.join(self.root, key), 'rb') as f:
            for chunk in iter(lambda: f.read(1 << 20), b''):
                h.update(chunk)
        return h.hexdigest()

    def sync(self, objects: dict[str, Obj], prune: bool = True, dry_run: bool = False, adopt: bool = False,
             workers: int = 8, log=print, marker: str = MARKER, protected: tuple = PROTECTED_PREFIXES,
             name: str = 'site', memory: str | None = None, show_map: bool = True) -> Plan:
        existing = self.existing()
        _check_ownership(existing, adopt, self.root, marker, protected)
        plan = make_plan(objects, existing, prune, self._md5, protected)
        log(f'{self.root}: {plan.summary()}')
        if show_map:
            log('@map ' + json.dumps(change_map(name, objects, existing, plan, name == 'shares', memory),
                                     separators=(',', ':'), ensure_ascii=False))
        if dry_run:
            return plan
        progress = _Progress(log, len(plan.uploads))
        for n, obj in enumerate(plan.uploads):
            progress(n)
            dest = os.path.join(self.root, obj.key)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            tmp = dest + '.tmp'
            if os.path.lexists(tmp):
                os.remove(tmp)
            src = obj.publishable_path
            if src is not None and obj.immutable:
                if os.path.exists(dest) and os.path.samefile(src, dest):
                    continue  # already this very file (rename() onto a hard link of itself is a no-op)
                try:
                    os.link(src, tmp)  # renditions never change in place: share the bytes
                except OSError:
                    shutil.copyfile(src, tmp)
            else:
                with open(tmp, 'wb') as f:
                    f.write(obj.read())
            os.replace(tmp, dest)
        if plan.uploads:
            progress(len(plan.uploads))
        for key in plan.deletes:
            os.remove(os.path.join(self.root, key))
        if plan.deletes:
            log(f'  deleted {len(plan.deletes)}/{len(plan.deletes)}')
        remember(memory)
        # remove folders left empty
        for dirpath, dirs, files in sorted(os.walk(self.root), key=lambda t: -len(t[0])):
            if dirpath != self.root and not os.listdir(dirpath):
                os.rmdir(dirpath)
        return plan


class S3Target:
    def child(self, sub: str) -> 'S3Target':
        """The same bucket and client, one folder down (e.g. shares/)."""
        return S3Target(self.endpoint, '', self.bucket, '', '', prefix=self.prefix + sub, client=self.client)

    def __init__(self, endpoint: str, region: str, bucket: str, key: str, secret: str, prefix: str = '', client=None,
                 pool: int = 32):
        self.bucket = bucket
        self.prefix = prefix.strip('/') + '/' if prefix.strip('/') else ''
        self.endpoint = endpoint
        if client is None:
            import boto3
            from botocore.config import Config as BotoConfig
            client = boto3.client('s3', endpoint_url=endpoint, region_name=region or 'us-east-1',
                                  aws_access_key_id=key, aws_secret_access_key=secret,
                                  config=BotoConfig(s3={'addressing_style': 'path'}, signature_version='s3v4',
                                                    retries={'max_attempts': 5, 'mode': 'standard'},
                                                    max_pool_connections=max(32, pool)))
        self.client = client

    def describe(self) -> str:
        return f's3://{self.bucket}/{self.prefix}'

    def existing(self) -> dict[str, Existing]:
        out = {}
        paginator = self.client.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=self.bucket, Prefix=self.prefix):
            for item in page.get('Contents', []):
                key = item['Key'][len(self.prefix):]
                etag = item.get('ETag', '').strip('"')
                out[key] = Existing(item['Size'], '' if '-' in etag else etag)
        return out

    def _put(self, obj: Obj) -> None:
        args = dict(Bucket=self.bucket, Key=self.prefix + obj.key, ContentType=obj.ctype, CacheControl=obj.cache)
        src = obj.publishable_path
        if src is not None:
            with open(src, 'rb') as f:
                self.client.put_object(Body=f, **args)
        else:
            self.client.put_object(Body=obj.read(), **args)

    def sync(self, objects: dict[str, Obj], prune: bool = True, dry_run: bool = False, adopt: bool = False,
             workers: int = 16, log=print, marker: str = MARKER, protected: tuple = PROTECTED_PREFIXES,
             name: str = 'site', memory: str | None = None, show_map: bool = True) -> Plan:
        existing = self.existing()
        _check_ownership(existing, adopt, self.describe(), marker, protected)
        plan = make_plan(objects, existing, prune, protected=protected)
        log(f'{self.describe()}: {plan.summary()}')
        if show_map:
            log('@map ' + json.dumps(change_map(name, objects, existing, plan, name == 'shares', memory),
                                     separators=(',', ':'), ensure_ascii=False))
        if dry_run:
            return plan
        groups: list[list[Obj]] = [[], [], []]
        for obj in plan.uploads:
            groups[0 if obj.immutable else 2 if obj.key.endswith('.html') else 1].append(obj)
        done = 0
        progress = _Progress(log, len(plan.uploads))
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for group in groups:  # a group finishes before the next starts: pages never go up early
                for _ in pool.map(self._put, group):  # in order: `done` = the first `done` of the plan
                    done += 1
                    progress(done)
        for i in range(0, len(plan.deletes), 1000):
            batch = plan.deletes[i:i + 1000]
            resp = self.client.delete_objects(Bucket=self.bucket, Delete={
                'Objects': [{'Key': self.prefix + k} for k in batch], 'Quiet': True})
            errors = resp.get('Errors') or []
            if errors:
                raise PublishError(f'could not delete {len(errors)} object(s), e.g. {errors[0]}')
            log(f'  deleted {i + len(batch)}/{len(plan.deletes)}')
        remember(memory)
        return plan

    # ----- bucket setup ------------------------------------------------------------------------------

    def public_read_policy(self) -> dict:
        return {'Version': '2012-10-17', 'Statement': [self._statement()]}

    def _statement(self) -> dict:
        return {'Sid': 'IMagePublicRead', 'Effect': 'Allow', 'Principal': {'AWS': ['*']}, 'Action': ['s3:GetObject'],
                'Resource': [f'arn:aws:s3:::{self.bucket}/{self.prefix}*']}

    def setup(self, log=print) -> None:
        """Create the bucket if needed and allow anonymous GetObject (only) on the site prefix.
        Existing policy statements are kept; listing stays private."""
        from botocore.exceptions import ClientError
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except ClientError:
            self.client.create_bucket(Bucket=self.bucket)
            log(f'created bucket {self.bucket}')
        statements = []
        try:
            current = json.loads(self.client.get_bucket_policy(Bucket=self.bucket)['Policy'])
            statements = [s for s in current.get('Statement', []) if s.get('Sid') != 'IMagePublicRead']
        except ClientError:
            pass
        for s in statements:
            actions = s.get('Action', [])
            actions = [actions] if isinstance(actions, str) else actions
            principal = json.dumps(s.get('Principal', ''))
            if s.get('Effect') == 'Allow' and '*' in principal and any(a in ('s3:ListBucket', 's3:*') for a in actions):
                log(f'WARNING: the existing policy lets anyone LIST bucket {self.bucket} (statement {s.get("Sid", "?")}); '
                    f'visitors could enumerate every object, including encrypted shares.')
        policy = {'Version': '2012-10-17', 'Statement': statements + [self._statement()]}
        self.client.put_bucket_policy(Bucket=self.bucket, Policy=json.dumps(policy))
        log(f'public read (GetObject only) enabled on s3://{self.bucket}/{self.prefix}*')
