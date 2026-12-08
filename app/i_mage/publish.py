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
             workers: int = 8, log=print, marker: str = MARKER, protected: tuple = PROTECTED_PREFIXES) -> Plan:
        existing = self.existing()
        _check_ownership(existing, adopt, self.root, marker, protected)
        plan = make_plan(objects, existing, prune, self._md5, protected)
        log(f'{self.root}: {plan.summary()}')
        if dry_run:
            return plan
        for obj in plan.uploads:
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
        for key in plan.deletes:
            os.remove(os.path.join(self.root, key))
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
             workers: int = 16, log=print, marker: str = MARKER, protected: tuple = PROTECTED_PREFIXES) -> Plan:
        existing = self.existing()
        _check_ownership(existing, adopt, self.describe(), marker, protected)
        plan = make_plan(objects, existing, prune, protected=protected)
        log(f'{self.describe()}: {plan.summary()}')
        if dry_run:
            return plan
        groups: list[list[Obj]] = [[], [], []]
        for obj in plan.uploads:
            groups[0 if obj.immutable else 2 if obj.key.endswith('.html') else 1].append(obj)
        done = 0
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for group in groups:  # a group finishes before the next starts: pages never go up early
                for _ in pool.map(self._put, group):
                    done += 1
                    if done % 100 == 0 or done == len(plan.uploads):
                        log(f'  uploaded {done}/{len(plan.uploads)}')
        for i in range(0, len(plan.deletes), 1000):
            batch = plan.deletes[i:i + 1000]
            resp = self.client.delete_objects(Bucket=self.bucket, Delete={
                'Objects': [{'Key': self.prefix + k} for k in batch], 'Quiet': True})
            errors = resp.get('Errors') or []
            if errors:
                raise PublishError(f'could not delete {len(errors)} object(s), e.g. {errors[0]}')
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
