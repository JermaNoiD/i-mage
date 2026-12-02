"""Command line: `python -m i_mage <command>` (the container's entrypoint).

  scan                 list galleries, visibility and photo counts
  inspect FILE…        show a JPEG's HDR gain-map details
  render [GALLERY…]    build renditions (width ladder + zoom tiles) for every photo, or the named galleries
  build [--out DIR]    render what's missing, then write the public site to a folder (default <data>/site)
  serve [--dir DIR]    preview a built site at http://127.0.0.1:8080
  publish              render what's missing, then sync the public site to the S3 bucket
  setup-bucket         create the bucket and allow anonymous reads of the site (never listing)
"""
from __future__ import annotations

import argparse
import functools
import http.server
import logging
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

from . import __version__
from .config import Config, ConfigError
from .gainmap import GainMapError, parse
from .library import Library, LibraryError
from .publish import FolderTarget, PublishError, S3Target
from .renditions import RenditionStore, Settings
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


def _render_one(path: str, key: str, data_dir: str, settings: Settings, force: bool) -> tuple[str, str, bool, float]:
    t = time.time()
    _key, _manifest, fresh = RenditionStore(data_dir, settings).ensure(path, key=key, force=force)
    return path, key, fresh, time.time() - t


def render_photos(cfg: Config, paths: list[str], settings: Settings, workers: int, force: bool = False,
                  quiet_up_to_date: bool = False) -> int:
    """Render renditions for paths in a process pool; returns the number that failed."""
    store = RenditionStore(cfg.data_dir, settings)
    keys = {}
    failed = 0
    for p in paths:  # hashed here: the key cache is single-process
        try:
            keys[p] = store.key_for(p)
        except OSError as e:
            failed += 1
            print(f'FAILED {p}: {e}')
    todo = [p for p in paths if p in keys and (force or not store.is_current(keys[p]))]
    skipped = len(keys) - len(todo)
    if quiet_up_to_date and not todo and not failed:
        return 0
    print(f'Rendering {len(todo)} photo(s) with {workers} worker(s)' + (f', {skipped} up to date' if skipped else ''))
    done = fresh = 0
    t0 = time.time()
    if todo:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_render_one, p, keys[p], cfg.data_dir, settings, force): p for p in todo}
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
    photos = [p.path for g in galleries for p in g.photos]
    print(f'{len(photos)} photos in {len(galleries)} galleries')
    failed = render_photos(cfg, photos, _settings(cfg, tiles=not args.no_tiles), args.workers or cfg.render_workers,
                           force=args.force)
    return 1 if failed else 0


def _build(cfg: Config, args) -> dict | None:
    site = SiteConfig.load(cfg.config_dir)
    settings = _settings(cfg)
    builder = SiteBuilder(site, Library(cfg.library_dir), RenditionStore(cfg.data_dir, settings))
    galleries = builder.public_galleries()
    photos = [p.path for g in galleries for p in g.photos]
    print(f'Site "{site.title}": {len(galleries)} public galleries, {len(photos)} photos '
          f'(private galleries are never published)')
    if render_photos(cfg, photos, settings, args.workers or cfg.render_workers, quiet_up_to_date=True):
        print('Some photos failed to render: not publishing a site with holes in it.', file=sys.stderr)
        return None
    builder.store = RenditionStore(cfg.data_dir, settings)  # pick up keys cached while rendering
    objects = builder.build()
    total = sum(o.size for o in objects.values())
    print(f'Built {len(objects)} files, {total / 1e6:.0f} MB')
    return objects


def cmd_build(cfg: Config, args) -> int:
    objects = _build(cfg, args)
    if objects is None:
        return 1
    out = args.out or os.path.join(cfg.data_dir, 'site')
    FolderTarget(out).sync(objects, prune=not args.no_prune, dry_run=args.dry_run, adopt=args.adopt)
    if not args.dry_run:
        print(f'Site written to {out}. Preview: python -m i_mage serve --dir {out}')
    return 0


def _s3(cfg: Config) -> S3Target:
    return S3Target(cfg.s3_endpoint, cfg.s3_region, cfg.s3_bucket, cfg.s3_key, cfg.s3_secret, cfg.s3_prefix)


def cmd_publish(cfg: Config, args) -> int:
    if not cfg.s3_enabled:
        print(f'error: publishing needs {", ".join(cfg.s3_missing())}', file=sys.stderr)
        return 2
    objects = _build(cfg, args)
    if objects is None:
        return 1
    t0 = time.time()
    plan = _s3(cfg).sync(objects, prune=not args.no_prune, dry_run=args.dry_run, adopt=args.adopt,
                         workers=cfg.publish_workers)
    if not args.dry_run:
        print(f'Published in {time.time() - t0:.1f}s: {len(plan.uploads)} uploaded, {len(plan.deletes)} deleted')
    return 0


def cmd_setup_bucket(cfg: Config, args) -> int:
    if not cfg.s3_enabled:
        print(f'error: needs {", ".join(cfg.s3_missing())}', file=sys.stderr)
        return 2
    _s3(cfg).setup()
    return 0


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
    p = sub.add_parser('serve', help='preview a built site')
    p.add_argument('--dir')
    p.add_argument('--port', type=int, default=8080)
    p.add_argument('--bind', default=os.getenv('SERVE_BIND', '127.0.0.1'))
    sub.add_parser('setup-bucket', help='create the bucket and allow public reads of the site')
    args = parser.parse_args(argv)
    commands = {'scan': cmd_scan, 'inspect': cmd_inspect, 'render': cmd_render, 'build': cmd_build,
                'publish': cmd_publish, 'serve': cmd_serve, 'setup-bucket': cmd_setup_bucket}
    try:
        cfg = Config.from_env()
        log.debug('config: %s', cfg.describe())
        return commands[args.command](cfg, args)
    except (ConfigError, LibraryError, PublishError) as e:
        print(f'error: {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
