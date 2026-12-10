"""Command line: `python -m i_mage <command>` (the container's entrypoint).

  scan                 list galleries, visibility and photo counts
  inspect FILE…        show a JPEG's HDR gain-map details
  render [GALLERY…]    build renditions (width ladder + zoom tiles) for every photo, or the named galleries
  build [--out DIR]    render what's missing, then write the public site to a folder (default <data>/site)
  serve [--dir DIR]    preview a built site at http://127.0.0.1:8080
  publish              render what's missing, then sync the public site to the S3 bucket
  setup-bucket         create the bucket and allow anonymous reads of the site (never listing)
  share create|list|link|update|revoke   encrypted client shares (see shares.py)
  admin                the web admin (LAN only): upload, Inbox, galleries, shares, publishing
  user list|add|reset-password|remove   admin accounts (e.g. a forgotten password)
"""
from __future__ import annotations

import argparse
import functools
import getpass
import http.server
import logging
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

from . import __version__
from .auth import AuthError, UserStore, normalize_name
from .config import Config, ConfigError
from .gainmap import GainMapError, parse
from .library import Library, LibraryError
from .publish import FolderTarget, PublishError, S3Target
from .renditions import RenditionStore, Settings
from .shares import SHARES_MARKER, SHARES_PREFIX, ShareBuilder, ShareError, ShareStore, now_utc, parse_expiry
from .site_builder import SiteBuilder
from .site_config import SiteConfig

log = logging.getLogger('i_mage')


def _settings(cfg: Config, tiles: bool = True) -> Settings:
    return Settings(widths=cfg.rendition_widths, tile_size=cfg.tile_size, quality=cfg.jpeg_quality,
                    tile_quality=cfg.tile_quality, tiles=tiles)


def cmd_scan(cfg: Config, args) -> int:
    galleries = Library(cfg.library_dir).galleries()
    if not galleries:
        print(f'No galleries in {cfg.library_dir}')
        return 0
    for g in galleries:
        print(f'{g.slug:40} {g.settings.visibility:8} {len(g.photos):5} photos  {g.title}')
    print(f'{len(galleries)} galleries, {sum(len(g.photos) for g in galleries)} photos')
    return 0


def cmd_inspect(cfg: Config, args) -> int:
    status = 0
    for path in args.files:
        try:
            with open(path, 'rb') as f:
                src = parse(f.read())
        except (OSError, GainMapError) as e:
            print(f'{path}: {e}')
            status = 1
            continue
        gm = src.gainmap
        if gm is None:
            print(f'{path}: SDR (no gain map)')
            continue
        p = src.params()
        iso = 'ISO 21496-1' if any(len(s.body) > 40 for s in gm.find(b'urn:iso:std:iso:ts:21496:-1\0')) else ''
        xmp = 'Ultra HDR XMP' if 'hdrgm:GainMapMax' in gm.xmp else ''
        print(f'{path}: HDR gain map ({", ".join(x for x in (iso, xmp) if x)}), '
              f'headroom {p.get("HDRCapacityMax", "?")} stops, gain {p.get("GainMapMin")}..{p.get("GainMapMax")}, '
              f'{len(gm.data) / 1e6:.1f} MB, orientation {src.orientation}')
    return status


def _render_one(path: str, key: str, data_dir: str, settings: Settings, force: bool,
                watermark=None) -> tuple[str, str, bool, float]:
    t = time.time()
    folder, _manifest, fresh = RenditionStore(data_dir, settings).ensure(path, key=key, force=force, watermark=watermark)
    return path, folder, fresh, time.time() - t


def render_photos(cfg: Config, paths, settings: Settings, workers: int, force: bool = False,
                  quiet_up_to_date: bool = False) -> int:
    """Render renditions in a process pool; returns the number that failed. `paths` is a list of photo paths,
    or a {path: watermark or None} dict (watermarked galleries get their marked variant)."""
    marks = paths if isinstance(paths, dict) else dict.fromkeys(paths)
    paths = list(marks)
    store = RenditionStore(cfg.data_dir, settings)
    keys = {}
    failed = 0
    for p in paths:  # hashed here: the key cache is single-process
        try:
            keys[p] = store.key_for(p)
        except OSError as e:
            failed += 1
            print(f'FAILED {p}: {e}')
    todo = [p for p in paths if p in keys and (force or not store.is_current(store.variant(keys[p], marks[p])))]
    skipped = len(keys) - len(todo)
    if quiet_up_to_date and not todo and not failed:
        return 0
    print(f'Rendering {len(todo)} photo(s) with {workers} worker(s)' + (f', {skipped} up to date' if skipped else ''))
    done = fresh = 0
    t0 = time.time()
    if todo:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_render_one, p, keys[p], cfg.data_dir, settings, force, marks[p]): p for p in todo}
            for fut in as_completed(futures):
                done += 1
                try:
                    path, key, was_fresh, secs = fut.result()
                except Exception as e:  # one bad file must not stop the rest
                    failed += 1
                    print(f'[{done}/{len(todo)}] FAILED {futures[fut]}: {e}')
                    continue
                fresh += was_fresh
                print(f'[{done}/{len(todo)}] {os.path.relpath(path, cfg.library_dir)} -> {key} (rendered in {secs:.1f}s)')
    print(f'Done in {time.time() - t0:.1f}s: {fresh} rendered, {skipped} up to date, {failed} failed')
    return failed


def cmd_render(cfg: Config, args) -> int:
    lib = Library(cfg.library_dir)
    galleries = [lib.gallery(ref) for ref in args.galleries] if args.galleries else lib.galleries()
    site_cfg = SiteConfig.load(cfg.config_dir, default_base_url=cfg.s3_public_url)
    photos = SiteBuilder(site_cfg, lib, RenditionStore(cfg.data_dir, _settings(cfg))).render_jobs(galleries)
    print(f'{len(photos)} photos in {len(galleries)} galleries')
    failed = render_photos(cfg, photos, _settings(cfg, tiles=not args.no_tiles), args.workers or cfg.render_workers,
                           force=args.force)
    return 1 if failed else 0


def _build(cfg: Config, args, site: bool = True, shares: bool = True) -> tuple[dict, dict] | None:
    """Render what's missing, then the public site's objects and the shares' objects."""
    site_cfg = SiteConfig.load(cfg.config_dir, default_base_url=cfg.s3_public_url)
    settings = _settings(cfg)
    builder = SiteBuilder(site_cfg, Library(cfg.library_dir), RenditionStore(cfg.data_dir, settings))
    share_builder = ShareBuilder(builder, ShareStore(cfg.data_dir), site_cfg.shares.downloads)
    galleries = builder.public_galleries() if site else []
    active = [s for s in share_builder.store.all() if s.active()] if shares else []
    shared = list(share_builder.galleries(active).values())
    photos = builder.render_jobs(galleries + shared)  # {path: watermark or None}
    parts = []
    if site:
        parts.append(f'{len(galleries)} public galleries')
    if shares:
        parts.append(f'{len(active)} active shares')
    print(f'Site "{site_cfg.title}": {", ".join(parts)}, {len(photos)} photos to publish')
    marked = sum(1 for wm in photos.values() if wm is not None)
    if marked:
        print(f'{marked} of them watermarked')
    if render_photos(cfg, photos, settings, getattr(args, 'workers', 0) or cfg.render_workers, quiet_up_to_date=True):
        print('Some photos failed to render: not publishing a site with holes in it.', file=sys.stderr)
        return None
    builder.store = RenditionStore(cfg.data_dir, settings)  # pick up keys cached while rendering
    site_objects = builder.build() if site else {}
    share_objects = share_builder.build() if shares else {}
    for name, objs in (('site', site_objects), ('shares', share_objects)):
        if objs:
            print(f'Built {name}: {len(objs)} files, {sum(o.size for o in objs.values()) / 1e6:.0f} MB')
    return site_objects, share_objects


def cmd_build(cfg: Config, args) -> int:
    built = _build(cfg, args)
    if built is None:
        return 1
    site_objects, share_objects = built
    out = args.out or os.path.join(cfg.data_dir, 'site')
    kw = dict(prune=not args.no_prune, dry_run=args.dry_run, adopt=args.adopt)
    memory = os.path.join(cfg.data_dir, 'build-labels-{}.json')
    FolderTarget(out).sync(site_objects, memory=memory.format('site'), **kw)
    FolderTarget(os.path.join(out, 'shares')).sync(share_objects, marker=SHARES_MARKER, protected=(), name='shares',
                                                   memory=memory.format('shares'), **kw)
    if not args.dry_run:
        print(f'Site written to {out}. Preview: python -m i_mage serve --dir {out}')
    return 0


def _s3(cfg: Config) -> S3Target:
    return S3Target(cfg.s3_endpoint, cfg.s3_region, cfg.s3_bucket, cfg.s3_key, cfg.s3_secret, cfg.s3_prefix,
                    pool=cfg.publish_workers)


def _publish(cfg: Config, args, site: bool = True) -> int:
    if not cfg.s3_enabled:
        print(f'error: publishing needs {", ".join(cfg.s3_missing())}', file=sys.stderr)
        return 2
    built = _build(cfg, args, site=site)
    if built is None:
        return 1
    site_objects, share_objects = built
    t0 = time.time()
    target = _s3(cfg)
    kw = dict(prune=not getattr(args, 'no_prune', False), dry_run=getattr(args, 'dry_run', False),
              adopt=getattr(args, 'adopt', False), workers=cfg.publish_workers)
    uploaded = deleted = 0
    memory = os.path.join(cfg.data_dir, 'publish-labels-{}.json')  # what each published file was (for removals)
    if site:
        plan = target.sync(site_objects, memory=memory.format('site'), **kw)
        uploaded, deleted = len(plan.uploads), len(plan.deletes)
    plan = target.child(SHARES_PREFIX).sync(share_objects, marker=SHARES_MARKER, protected=(), name='shares',
                                            memory=memory.format('shares'), **kw)
    uploaded, deleted = uploaded + len(plan.uploads), deleted + len(plan.deletes)
    if not kw['dry_run']:
        print(f'Published in {time.time() - t0:.1f}s: {uploaded} uploaded, {deleted} deleted')
    return 0


def cmd_publish(cfg: Config, args) -> int:
    return _publish(cfg, args, site=not getattr(args, 'shares_only', False))


def cmd_setup_bucket(cfg: Config, args) -> int:
    if not cfg.s3_enabled:
        print(f'error: needs {", ".join(cfg.s3_missing())}', file=sys.stderr)
        return 2
    _s3(cfg).setup()
    return 0


def _password(confirm: bool = True) -> str:
    """From SHARE_PASSWORD (scripts) or a prompt. Never a command-line argument (shell history)."""
    pw = os.getenv('SHARE_PASSWORD')
    if pw is None:
        if not sys.stdin.isatty():
            raise ShareError('--password needs a terminal (docker run -it) or SHARE_PASSWORD in the environment')
        pw = getpass.getpass('Share password: ')
        if confirm and getpass.getpass('Again: ') != pw:
            raise ShareError('the passwords did not match')
    if len(pw) < 8:
        raise ShareError('use a password of at least 8 characters')
    return pw


def _share_line(share, now=None) -> str:
    exp = share.expires[:10] if share.expires else 'never'
    flags = ', '.join(x for x in ('password' if share.password else '', f'downloads {share.downloads}') if x)
    label = share.title or share.gallery
    return f'{share.id}  {share.status(now):8} expires {exp:10}  {label}  ({flags}){"  - " + share.note if share.note else ""}'


def _after_change(cfg: Config, args) -> int:
    if getattr(args, 'no_publish', False):
        print('Not published yet: run `publish` to upload the change.')
        return 0
    if not cfg.s3_enabled:
        print('S3 is not configured, so nothing was uploaded. `build` writes shares to the local site folder.')
        return 0
    return _publish(cfg, args, site=False)


def cmd_share(cfg: Config, args) -> int:
    site_cfg = SiteConfig.load(cfg.config_dir, default_base_url=cfg.s3_public_url)
    store = ShareStore(cfg.data_dir)
    if args.share_cmd == 'list':
        shares = [s for s in store.all() if args.all or s.active()]
        for share in shares:
            print(_share_line(share))
        hidden = len(store.all()) - len(shares)
        print(f'{len(shares)} share(s)' + (f' ({hidden} expired or revoked: --all to show)' if hidden else ''))
        return 0
    if args.share_cmd == 'create':
        gallery = Library(cfg.library_dir).gallery(args.gallery)
        expires = parse_expiry(args.expires, site_cfg.shares.expires_days)
        password = _password() if args.password else None
        share = store.create(gallery.rel, expires, args.downloads, password, args.title or '', args.note or '',
                             preview=args.preview)
        print(f'Created share {share.id} for "{share.title or gallery.title}" ({len(gallery.photos)} photos), '
              f'expires {share.expires[:10] if share.expires else "never"}')
        status = _after_change(cfg, args)
        print(f'Link: {share.url(site_cfg.base_url)}')
        if not site_cfg.base_url:
            print('(set S3_PUBLIC_URL, or base_url in site.yaml, to get full links)')
        return status
    share = store.get(args.id)
    if args.share_cmd == 'link':
        print(share.url(site_cfg.base_url))
        return 0
    if args.share_cmd == 'revoke':
        if share.revoked:
            print(f'Share {share.id} was already revoked')
        else:
            share.revoked = now_utc().isoformat()
            store.save(share)
            print(f'Revoked share {share.id}: its files are deleted from the bucket on publish')
        return _after_change(cfg, args)
    if args.share_cmd == 'update':
        if args.gallery:
            share.gallery = Library(cfg.library_dir).gallery(args.gallery).rel
        if args.title is not None:
            share.title = args.title.strip()
        if args.note is not None:
            share.note = args.note.strip()
        if args.downloads:
            share.downloads = args.downloads
        if args.preview is not None:
            share.preview = args.preview
        if args.expires:
            share.set_expiry(parse_expiry(args.expires, site_cfg.shares.expires_days))
        if args.password and args.no_password:
            raise ShareError('choose --password or --no-password, not both')
        if args.password:
            share.set_secret(_password())
        elif args.no_password:
            share.set_secret(None)
        store.save(share)
        print(_share_line(share))
        return _after_change(cfg, args)
    raise ShareError(f'unknown share command {args.share_cmd}')


def _new_password(prompt: str = 'New password: ') -> str:
    pw = os.getenv('ADMIN_PASSWORD')
    if pw is None:
        if not sys.stdin.isatty():
            raise AuthError('needs a terminal (docker exec -it / docker run -it) or ADMIN_PASSWORD in the environment')
        pw = getpass.getpass(prompt)
        if getpass.getpass('Again: ') != pw:
            raise AuthError('the passwords did not match')
    return pw


def cmd_archive(cfg: Config, args) -> int:
    from .lifecycle import archive_gallery
    from .shares import ShareStore
    fmt = args.format
    if not fmt:
        from .app_settings import AppSettings
        fmt = AppSettings(cfg.data_dir).get('lifecycle.format')
    archive_gallery(cfg.library_dir, cfg.archive_dir, args.gallery, fmt, ShareStore(cfg.data_dir), now_utc())
    if args.no_publish:
        print('Not published yet: the next publish removes it from the bucket.')
        return 0
    if not cfg.s3_enabled:
        return 0
    return _publish(cfg, args, site=True)


def cmd_restore(cfg: Config, args) -> int:
    from .lifecycle import restore_archive
    restore_archive(cfg.library_dir, cfg.archive_dir, args.id, now_utc().date())  # UTC, like the due dates
    return 0


def cmd_archives(cfg: Config, args) -> int:
    from .lifecycle import list_archives
    items = list_archives(cfg.archive_dir)
    for m in items:
        print(f'{m["archived"][:10]}  {m["format"]:6} {m["photos"]:>5} photos  {m["bytes"] / 1e6:>9.1f} MB  {m["id"]}')
    print(f'{len(items)} archived galler{"y" if len(items) == 1 else "ies"}'
          + ('' if cfg.archive_dir else ' (ARCHIVE_DIR is not set)'))
    return 0


def cmd_user(cfg: Config, args) -> int:
    users = UserStore(cfg.data_dir)
    if args.user_cmd == 'list':
        for u in users.all():
            print(f'{u.name:24} {u.role}')
        if not users.has_users():
            print('No accounts yet: open the admin to set it up (the setup code is in its log).')
        return 0
    if args.user_cmd == 'add':
        users.add(args.name, _new_password(), 'admin')
        print(f'Added {normalize_name(args.name)}')
        return 0
    if args.user_cmd == 'reset-password':
        users.set_password(normalize_name(args.name), _new_password())
        print(f'Password changed for {normalize_name(args.name)}; their other sessions are signed out')
        return 0
    if args.user_cmd == 'remove':
        users.remove(normalize_name(args.name))
        print(f'Removed {normalize_name(args.name)}')
        return 0
    raise AuthError(f'unknown user command {args.user_cmd}')


def cmd_admin(cfg: Config, args) -> int:
    from .admin.server import run
    return run(cfg)


class _SiteHandler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header('Cache-Control', 'no-cache')
        super().end_headers()

    def log_message(self, format, *args):  # noqa: A002 (stdlib signature)
        if os.getenv('SERVE_LOG'):
            super().log_message(format, *args)


def cmd_serve(cfg: Config, args) -> int:
    folder = args.dir or os.path.join(cfg.data_dir, 'site')
    if not os.path.isfile(os.path.join(folder, 'index.html')):
        print(f'error: no site in {folder} (run build first)', file=sys.stderr)
        return 2
    handler = functools.partial(_SiteHandler, directory=folder)
    server = http.server.ThreadingHTTPServer((args.bind, args.port), handler)
    print(f'Serving {folder} at http://{args.bind}:{args.port}/ (Ctrl-C to stop)', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    parser = argparse.ArgumentParser(prog='i-mage', description=f'I-Mage {__version__}: HDR photo hosting')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('scan', help='list galleries')
    p = sub.add_parser('inspect', help="show a JPEG's HDR gain map")
    p.add_argument('files', nargs='+')
    p = sub.add_parser('render', help='build renditions')
    p.add_argument('galleries', nargs='*', help='gallery paths or slugs (default: all)')
    p.add_argument('--force', action='store_true', help='rebuild even if up to date')
    p.add_argument('--no-tiles', action='store_true', help='width ladder only, no zoom tiles')
    p.add_argument('--workers', type=int, default=0)
    for name, help_text in (('build', 'write the public site to a folder'), ('publish', 'sync the public site to S3')):
        p = sub.add_parser(name, help=help_text)
        if name == 'build':
            p.add_argument('--out', help='folder (default: <DATA_DIR>/site)')
        p.add_argument('--dry-run', action='store_true', help='show what would change')
        p.add_argument('--no-prune', action='store_true', help='keep files the site no longer contains')
        p.add_argument('--adopt', action='store_true', help='take over a target without the I-Mage marker')
        p.add_argument('--workers', type=int, default=0, help='render workers')
        if name == 'publish':
            p.add_argument('--shares-only', action='store_true', help='only the encrypted shares, not the site')
    p = sub.add_parser('serve', help='preview a built site')
    p.add_argument('--dir')
    p.add_argument('--port', type=int, default=8080)
    p.add_argument('--bind', default=os.getenv('SERVE_BIND', '127.0.0.1'))
    sub.add_parser('setup-bucket', help='create the bucket and allow public reads of the site')
    sh = sub.add_parser('share', help='encrypted client shares').add_subparsers(dest='share_cmd', required=True)
    p = sh.add_parser('create', help='share a gallery (prints the link)')
    p.add_argument('gallery', help='gallery path or slug')
    p.add_argument('--expires', help='30d, 6w, 2027-01-31 or never (default: site.yaml shares.expires_days)')
    p.add_argument('--downloads', choices=('default', 'yes', 'no'), default='default',
                   help='may the client download originals (default: gallery.yaml, then site.yaml)')
    p.add_argument('--password', action='store_true', help='also require a password (prompted)')
    p.add_argument('--title', help='title shown to the client (default: the gallery title)')
    p.add_argument('--note', help='private label for your list')
    p.add_argument('--preview', action='store_true',
                   help='link previews show the title and cover (published unencrypted); default: a branded card')
    p.add_argument('--no-publish', action='store_true')
    p = sh.add_parser('list', help='shares and their status')
    p.add_argument('--all', action='store_true', help='include expired and revoked')
    p = sh.add_parser('link', help="print a share's link again")
    p.add_argument('id')
    p = sh.add_parser('update', help='change expiry, downloads, password, title or gallery')
    p.add_argument('id')
    p.add_argument('--expires')
    p.add_argument('--downloads', choices=('default', 'yes', 'no'))
    p.add_argument('--password', action='store_true', help='set or change the password (prompted)')
    p.add_argument('--no-password', action='store_true', help='remove the password (the link alone opens it)')
    p.add_argument('--title')
    p.add_argument('--note')
    p.add_argument('--gallery', help='point the share at another gallery (e.g. after renaming the folder)')
    p.add_argument('--preview', action=argparse.BooleanOptionalAction, default=None,
                   help='show the title and cover in link previews (--no-preview: a branded card only)')
    p.add_argument('--no-publish', action='store_true')
    p = sh.add_parser('revoke', help='stop a share now (its files are deleted on publish)')
    p.add_argument('id')
    p.add_argument('--no-publish', action='store_true')
    p = sub.add_parser('archive', help='move a gallery into ARCHIVE_DIR (ends its shares, removes it from the site)')
    p.add_argument('gallery', help='gallery path or slug')
    p.add_argument('--format', choices=('folder', 'zip', 'tar'), help='default: the admin setting (folder)')
    p.add_argument('--no-publish', action='store_true')
    p = sub.add_parser('restore', help='put an archived gallery back in the library')
    p.add_argument('id', help='its path inside ARCHIVE_DIR (see `archives`)')
    sub.add_parser('archives', help='list archived galleries')
    sub.add_parser('admin', help='run the web admin (port ADMIN_PORT, default 8090)')
    us = sub.add_parser('user', help='admin accounts').add_subparsers(dest='user_cmd', required=True)
    us.add_parser('list', help='list accounts')
    for name, help_text in (('add', 'add an account (password prompted, or ADMIN_PASSWORD)'),
                            ('reset-password', 'set a new password (signs out their sessions)'),
                            ('remove', 'delete an account')):
        p = us.add_parser(name, help=help_text)
        p.add_argument('name')
    args = parser.parse_args(argv)
    commands = {'scan': cmd_scan, 'inspect': cmd_inspect, 'render': cmd_render, 'build': cmd_build,
                'publish': cmd_publish, 'serve': cmd_serve, 'setup-bucket': cmd_setup_bucket, 'share': cmd_share,
                'admin': cmd_admin, 'user': cmd_user, 'archive': cmd_archive, 'restore': cmd_restore,
                'archives': cmd_archives}
    try:
        cfg = Config.from_env()
        log.debug('config: %s', cfg.describe())
        return commands[args.command](cfg, args)
    except (ConfigError, LibraryError, PublishError, AuthError) as e:
        print(f'error: {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
