"""Settings, read once from the environment, validated strictly, logged at startup."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass


class ConfigError(ValueError):
    pass


def _int(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.getenv(name, '').strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as e:
        raise ConfigError(f'{name} must be a whole number, got {raw!r}') from e
    if not lo <= value <= hi:
        raise ConfigError(f'{name} must be between {lo} and {hi}, got {value}')
    return value


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name, '').strip().lower()
    if not raw:
        return default
    if raw in ('1', 'true', 'yes', 'on'):
        return True
    if raw in ('0', 'false', 'no', 'off'):
        return False
    raise ConfigError(f'{name} must be true or false, got {raw!r}')


def _widths(raw: str) -> tuple[int, ...]:
    try:
        widths = sorted({int(w) for w in raw.split(',') if w.strip()})
    except ValueError as e:
        raise ConfigError(f'RENDITION_WIDTHS must be comma-separated numbers, got {raw!r}') from e
    if not widths or widths[0] < 64 or widths[-1] > 16384:
        raise ConfigError('RENDITION_WIDTHS must list widths between 64 and 16384')
    return tuple(widths)


def _endpoint(raw: str) -> str:
    raw = raw.strip().rstrip('/')
    if raw and not re.fullmatch(r'https?://[^\s/]+', raw):
        raise ConfigError(f'S3_ENDPOINT must look like http://rustfs:9000 (no path), got {raw!r}')
    return raw


def _public_url(raw: str) -> str:
    raw = raw.strip().rstrip('/')
    if raw and not re.fullmatch(r'https?://[^\s/?#]+(/[^\s?#]*)?', raw):
        raise ConfigError(f'S3_PUBLIC_URL must look like https://photos.example.com, got {raw!r}')
    return raw


def _prefix(raw: str) -> str:
    raw = raw.strip().strip('/')
    if raw and not re.fullmatch(r'[\w.\-/]+', raw):
        raise ConfigError(f'S3_PREFIX may only hold letters, digits, . - _ and /, got {raw!r}')
    return raw


@dataclass(frozen=True)
class Config:
    library_dir: str = '/library'  # galleries: one folder each, delivered photos inside (read-only is fine)
    data_dir: str = '/data'  # renditions cache and app state (local disk, not NFS)
    rendition_widths: tuple[int, ...] = (400, 800, 1200, 1600, 2400, 3200)  # srcset ladder, gain maps kept
    tile_size: int = 512  # deep-zoom tiles (each its own gain-map JPEG)
    jpeg_quality: int = 90
    tile_quality: int = 85
    render_workers: int = 2  # each 100 MP render holds ~1 GB while decoding
    config_dir: str = '/config'  # site.yaml, themes/, assets/
    s3_endpoint: str = ''
    s3_region: str = 'us-east-1'
    s3_bucket: str = ''
    s3_key: str = ''
    s3_secret: str = ''
    s3_prefix: str = ''
    s3_public_url: str = ''  # where visitors reach the bucket's site (e.g. a Traefik host), when it isn't S3_ENDPOINT
    publish_workers: int = 16
    # Web admin (step 4)
    inbox_dir: str = ''  # new photos waiting to be sorted into galleries (default <library>/_inbox)
    trash_dir: str = ''  # deleted photos, until the trash is emptied (default <library>/_trash)
    ingest_dir: str = ''  # watched drop folder; '' = off
    archive_dir: str = ''  # where expired galleries are archived; '' = archiving off (Outbox only)
    smtp_password: str = ''  # Settings -> Email: only from the environment, never stored by the admin
    admin_bind: str = '0.0.0.0'
    admin_port: int = 8090
    admin_threads: int = 8
    admin_cookie_secure: bool = False  # set when the admin is only reached over HTTPS
    admin_trust_proxy: bool = False  # honour X-Forwarded-For/-Proto from one reverse proxy
    max_upload_mb: int = 2048

    def __post_init__(self):
        if not self.inbox_dir:
            object.__setattr__(self, 'inbox_dir', os.path.join(self.library_dir, '_inbox'))
        if not self.trash_dir:
            object.__setattr__(self, 'trash_dir', os.path.join(self.library_dir, '_trash'))

    @property
    def s3_enabled(self) -> bool:
        return all([self.s3_endpoint, self.s3_bucket, self.s3_key, self.s3_secret])

    def s3_missing(self) -> list[str]:
        return [n for n, v in (('S3_ENDPOINT', self.s3_endpoint), ('S3_BUCKET', self.s3_bucket),
                               ('S3_KEY', self.s3_key), ('S3_SECRET', self.s3_secret)) if not v]

    @classmethod
    def from_env(cls) -> 'Config':
        return cls(
            library_dir=os.getenv('LIBRARY_DIR', '/library').strip() or '/library',
            data_dir=os.getenv('DATA_DIR', '/data').strip() or '/data',
            rendition_widths=_widths(os.getenv('RENDITION_WIDTHS', '400,800,1200,1600,2400,3200')),
            tile_size=_int('TILE_SIZE', 512, 128, 2048),
            jpeg_quality=_int('JPEG_QUALITY', 90, 50, 100),
            tile_quality=_int('TILE_QUALITY', 85, 50, 100),
            render_workers=_int('RENDER_WORKERS', 2, 1, 32),
            config_dir=os.getenv('CONFIG_DIR', '/config').strip() or '/config',
            s3_endpoint=_endpoint(os.getenv('S3_ENDPOINT', '')),
            s3_region=os.getenv('S3_REGION', '').strip() or 'us-east-1',
            s3_bucket=os.getenv('S3_BUCKET', '').strip(),
            s3_key=os.getenv('S3_KEY', '').strip(),
            s3_secret=os.getenv('S3_SECRET', '').strip(),
            s3_prefix=_prefix(os.getenv('S3_PREFIX', '')),
            s3_public_url=_public_url(os.getenv('S3_PUBLIC_URL', '')),
            publish_workers=_int('PUBLISH_WORKERS', 16, 1, 64),
            inbox_dir=os.getenv('INBOX_DIR', '').strip(),
            trash_dir=os.getenv('TRASH_DIR', '').strip(),
            ingest_dir=os.getenv('INGEST_DIR', '').strip(),
            archive_dir=os.getenv('ARCHIVE_DIR', '').strip(),
            smtp_password=os.getenv('SMTP_PASSWORD', ''),
            admin_bind=os.getenv('ADMIN_BIND', '0.0.0.0').strip() or '0.0.0.0',
            admin_port=_int('ADMIN_PORT', 8090, 1, 65535),
            admin_threads=_int('ADMIN_THREADS', 8, 2, 64),
            admin_cookie_secure=_bool('ADMIN_COOKIE_SECURE'),
            admin_trust_proxy=_bool('ADMIN_TRUST_PROXY'),
            max_upload_mb=_int('MAX_UPLOAD_MB', 2048, 1, 65536),
        )

    def describe(self) -> str:
        return (f'library={self.library_dir} data={self.data_dir} widths={",".join(map(str, self.rendition_widths))} '
                f'tile={self.tile_size} quality={self.jpeg_quality}/{self.tile_quality} workers={self.render_workers} '
                f'config={self.config_dir} s3={"s3://" + self.s3_bucket + "/" + self.s3_prefix if self.s3_enabled else "off"} '
                f'secret={"set" if self.s3_secret else "unset"} inbox={self.inbox_dir} ingest={self.ingest_dir or "off"} '
                f'archive={self.archive_dir or "off"}')
