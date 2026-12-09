"""JSON API behind the admin pages. Every route is signed-in only and every change needs the CSRF header
(both enforced in app.before_request)."""
from __future__ import annotations

import logging
import os
import shutil
import time
from datetime import date, timedelta

from flask import Blueprint, Response, g, jsonify, request, stream_with_context

from ..app_settings import SITE_SECTIONS, AppSettings, SettingsError
from ..auth import AuthError
from ..curate import CurateError
from ..formats import LABELS, PHOTO_EXTENSIONS, is_photo_name
from ..library import VISIBILITIES, GallerySettings, Library, LibraryError, slugify
from ..tags import auto_tags
from ..shares import ShareError, now_utc, parse_expiry
from ..site_config import SiteConfig

bp = Blueprint('api', __name__, url_prefix='/api')
log = logging.getLogger('i_mage.admin')
MAX_JSON = 1 << 20


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@bp.errorhandler(ApiError)
def _api_error(e: ApiError):
    return jsonify(error=str(e)), e.status


@bp.errorhandler(LibraryError)  # CurateError, ShareError, SiteConfigError are LibraryErrors
def _library_error(e):
    return jsonify(error=str(e)), 400


@bp.errorhandler(SettingsError)
@bp.errorhandler(AuthError)
def _value_error(e):
    return jsonify(error=str(e)), 400


def body() -> dict:
    if request.content_length and request.content_length > MAX_JSON:
        raise ApiError('request too large', 413)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError('expected a JSON object', 415)
    return data


def svc():
    return g.svc


def _refs(data: dict) -> list[tuple[str, str]]:
    photos = data.get('photos')
    if not isinstance(photos, list) or not photos or len(photos) > 5000:
        raise ApiError('choose some photos')
    out = []
    for p in photos:
        if not isinstance(p, dict) or p.get('area') not in ('library', 'inbox', 'trash') or not isinstance(p.get('rel'), str):
            raise ApiError('bad photo reference')
        out.append((p['area'], p['rel']))
    return out


def _photo(area: str, path: str, name: str | None = None, size: int | None = None) -> dict:
    s = svc()
    info = s.previews.info(path)
    if size is None:
        size = os.stat(path).st_size
    name = name or os.path.basename(path)
    mine = [['tag', t] for t in s.tags.get(info.get('key'))]
    return {'area': area, 'rel': s.ws.rel(area, path), 'name': name, 'size': size, **info,
            'tags': mine + auto_tags(info, name)}


# ----- status ---------------------------------------------------------------------------------------

@bp.get('/status')
def status():
    s = svc()
    return jsonify(previews=s.previews.pending(), jobs=[j.to_dict() for j in s.jobs.active()], state=s.state.get(),
                   inbox=sum(len(b['photos']) for b in s.ws.batches()), outbox=s.outbox_count())


# ----- inbox ----------------------------------------------------------------------------------------

@bp.get('/inbox')
def inbox():
    s = svc()
    batches = []
    for b in s.ws.batches():
        batches.append({'name': b['name'], 'mtime': b['mtime'], 'folder': b.get('folder', ''),
                        'photos': [dict(_photo('inbox', p['path'], p['name'], p['size']), sub=p.get('sub', ''))
                                   for p in b['photos']]})
    return jsonify(batches=batches, ingest=s.ingester.status(), trash=s.ws.trash_summary(),
                   grouping=s.settings.get('inbox.grouping'), max_upload_mb=s.cfg.max_upload_mb,
                   formats={'extensions': list(PHOTO_EXTENSIONS), 'labels': LABELS},
                   previews=s.previews.pending())


@bp.post('/inbox/batches')
def new_batch():
    data = body()
    s = svc()
    if s.settings.get('inbox.grouping') == 'date':
        return jsonify(batch=None)  # each photo goes to the folder of the day it was taken
    return jsonify(batch=s.ws.new_batch(str(data.get('label') or 'Upload')))


@bp.post('/inbox/galleries')
def inbox_to_galleries():
    """Make galleries from Inbox photos: {visibility, galleries: [{title, photos: [inbox rel, ...]}, ...]}.
    Each is a top-level gallery of its own (base-2 if the name is taken). Everything is checked before
    anything moves."""
    data = body()
    s = svc()
    visibility = data.get('visibility', 'private')
    if visibility not in VISIBILITIES:
        raise ApiError('visibility must be public, unlisted or private')
    wanted = data.get('galleries')
    if not isinstance(wanted, list) or not wanted or len(wanted) > 200:
        raise ApiError('which galleries?')
    plan, seen = [], set()
    for g in wanted:
        if not isinstance(g, dict):
            raise ApiError('bad gallery')
        title = str(g.get('title') or '').strip()
        photos = g.get('photos')
        if not title:
            raise ApiError('Every gallery needs a name.')
        if not isinstance(photos, list) or not photos or not all(isinstance(p, str) for p in photos):
            raise ApiError(f'“{title}” has no photos.')
        for rel in photos:
            if rel in seen:
                raise ApiError('A photo can only go into one gallery.')
            seen.add(rel)
            try:
                s.ws.resolve('inbox', rel)
            except CurateError as e:
                raise ApiError(f'Some photos are no longer in the Inbox; reload and try again. ({e})') from e
        plan.append((title, photos))
    made, moved, dupes = [], [], []
    for title, photos in plan:
        rel = s.ws.create_gallery(_free_rel(slugify(title) or 'gallery'), title, visibility)
        r = s.ws.move_to_gallery([('inbox', p) for p in photos], rel)
        made.append({'rel': rel, 'title': title, 'photos': len(r['moved'])})
        log.info('Inbox -> gallery %s (%r): %d moved, %d already there; %d asked for', rel, title, len(r['moved']),
                 len(r['duplicates']), len(photos))
        moved += r['moved']
        dupes += r['duplicates']
    s.state.touch()
    return jsonify(galleries=made, moved=moved, duplicates=dupes)


@bp.put('/upload')
def upload():
    """Raw body = the file (streamed to disk, never held in memory). ?name=…&batch=…"""
    s = svc()
    name = request.args.get('name', '')
    batch = request.args.get('batch')
    length = request.content_length
    limit = s.cfg.max_upload_mb * 1024 * 1024
    if length is not None and length > limit:
        raise ApiError(f'{name} is larger than the {s.cfg.max_upload_mb} MB limit', 413)
    r = s.ws.receive(request.stream, name, batch if batch else None, limit=limit)
    if r.status == 'added':
        s.previews.request([os.path.join(s.ws._batch_dir(r.batch), r.name)], front=True)
    return jsonify(status=r.status, name=r.name, batch=r.batch, existing=r.existing)


@bp.post('/ingest/run')
def ingest_run():
    s = svc()
    if not s.ingester.configured:
        raise ApiError('No ingest folder is set up (INGEST_DIR).')
    s.ingester.poke()
    return jsonify(ok=True)


@bp.post('/photos/move')
def move_photos():
    data = body()
    s = svc()
    refs = _refs(data)
    to = data.get('to') or {}
    if 'gallery' in to:
        result = s.ws.move_to_gallery(refs, str(to['gallery']))
    elif to.get('inbox'):
        result = s.ws.move_to_inbox(refs, label=str(to.get('label') or 'Returned'))
    else:
        raise ApiError('choose where to move them')
    if any(a == 'library' for a, _ in refs) or 'gallery' in to:
        s.state.touch()
    return jsonify(result)


@bp.post('/photos/trash')
def trash_photos():
    data = body()
    s = svc()
    refs = _refs(data)
    n = s.ws.trash(refs)
    if any(a == 'library' for a, _ in refs):
        s.state.touch()
    return jsonify(trashed=n, trash=s.ws.trash_summary())


@bp.post('/trash/restore')
def trash_restore():
    body()
    return jsonify(svc().ws.restore_trash())


@bp.post('/trash/empty')
def trash_empty():
    body()
    s = svc()
    return jsonify(deleted=s.ws.empty_trash(), trash=s.ws.trash_summary())


# ----- galleries ------------------------------------------------------------------------------------

def _settings_json(st: GallerySettings) -> dict:
    return {k: (list(getattr(st, k)) if isinstance(getattr(st, k), tuple) else getattr(st, k)) for k in GallerySettings.FIELDS}


@bp.get('/galleries')
def galleries():
    s = svc()
    try:
        gals = Library(s.cfg.library_dir).galleries()
    except LibraryError as e:
        raise ApiError(f'The library has a problem: {e}', 409) from e
    shares = s.shares.all()
    out = []
    for gal in gals:
        if not gal.rel:
            continue  # photos loose in the library root: not managed here
        cover = gal.cover
        active = [sh for sh in shares if sh.active() and sh.gallery == gal.rel]
        out.append({'rel': gal.rel, 'slug': gal.slug, 'title': gal.title, 'visibility': gal.settings.visibility,
                    'photos': len(gal.photos), 'bytes': sum(p.size for p in gal.photos), 'shares': len(active),
                    'description': gal.settings.description,
                    'cover': _photo('library', cover.path, cover.name, cover.size) if cover else None})
    return jsonify(galleries=out, state=s.state.get())


@bp.post('/galleries')
def create_gallery():
    data = body()
    s = svc()
    visibility = data.get('visibility', 'private')
    if visibility not in VISIBILITIES:
        raise ApiError('visibility must be public, unlisted or private')
    rel = s.ws.create_gallery(str(data.get('rel') or ''), str(data.get('title') or ''), visibility)
    s.state.touch()
    return jsonify(rel=rel)


def _rel_arg() -> str:
    rel = (request.args.get('rel') or '').strip('/')
    if not rel:
        raise ApiError('which gallery?')
    return rel


@bp.get('/gallery')
def gallery_get():
    s = svc()
    rel = _rel_arg()
    try:
        gal = Library(s.cfg.library_dir).gallery(rel)
    except LibraryError as e:
        raise ApiError(str(e), 404) from e
    all_shares = s.shares.all()
    shares = [_share_json(sh) for sh in all_shares if sh.gallery == gal.rel]
    from ..lifecycle import status as lifecycle_status
    life = lifecycle_status(gal, all_shares, s.settings.get('lifecycle.action'), s.settings.get('lifecycle.grace_days'),
                            now_utc()).to_json()
    photos = [_photo('library', p.path, p.name, p.size) for p in gal.photos]
    page_url = _public_url(gal.slug) if gal.published else ''
    if page_url:  # each photo's own address on the site (the viewer opens at #<id>)
        from ..site_builder import photo_id
        ids: set = set()
        for p in photos:
            p['link'] = f'{page_url}#{photo_id(p["name"], ids)}'
    return jsonify(rel=gal.rel, slug=gal.slug, title=gal.title, settings=_settings_json(gal.settings), lifecycle=life,
                   archive_dir=bool(s.cfg.archive_dir),
                   bytes=sum(p.size for p in gal.photos),
                   photos=photos,
                   cover=gal.cover.name if gal.cover else '', shares=shares,
                   public_url=_public_url(gal.slug) if gal.published else '')


@bp.patch('/gallery')
def gallery_patch():
    data = body()
    s = svc()
    rel = _rel_arg()
    changes = data.get('settings') or {}
    if not isinstance(changes, dict):
        raise ApiError('settings must be an object')
    if changes.get('grace_days') == '':
        changes['grace_days'] = None
    st = s.ws.update_gallery(rel, changes)
    s.state.touch()
    s._outbox_cache = None
    return jsonify(settings=_settings_json(st))


@bp.post('/gallery/rename')
def gallery_rename():
    data = body()
    s = svc()
    new_rel = s.ws.rename_gallery(_rel_arg(), str(data.get('to') or ''), s.shares)
    s.state.touch()
    return jsonify(rel=new_rel)


@bp.delete('/gallery')
def gallery_delete():
    body()
    s = svc()
    result = s.ws.delete_gallery(_rel_arg(), s.shares)
    s.state.touch()
    return jsonify(result)


@bp.post('/gallery/order')
def gallery_order():
    data = body()
    names = data.get('names')
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ApiError('names must be a list of file names')
    s = svc()
    st = s.ws.reorder(_rel_arg(), names)
    s.state.touch()
    return jsonify(settings=_settings_json(st))


# ----- shares ---------------------------------------------------------------------------------------

def _site() -> SiteConfig:
    try:
        return SiteConfig.load(svc().cfg.config_dir, default_base_url=svc().cfg.s3_public_url)
    except LibraryError as e:
        raise ApiError(f'site.yaml has a problem: {e}', 409) from e


def _public_url(slug: str) -> str:
    base = _site().base_url
    return f'{base}/{slug}/' if base else ''


def _share_json(sh) -> dict:
    site = _site()
    return {'id': sh.id, 'gallery': sh.gallery, 'title': sh.title, 'note': sh.note, 'status': sh.status(),
            'created': sh.created, 'expires': sh.expires, 'downloads': sh.downloads, 'password': sh.password,
            'preview': sh.preview,
            'revoked': sh.revoked, 'url': sh.url(site.base_url), 'full_url': bool(site.base_url)}


def _republish_shares(reason: str):
    s = svc()
    if not s.cfg.s3_enabled:
        return None
    return s.jobs.submit('shares', f'Update shares ({reason})', ['publish', '--shares-only']).to_dict()


def _share_password(data: dict) -> str | None:
    pw = data.get('password')
    if pw in (None, ''):
        return None
    pw = str(pw)
    if len(pw) < 8:
        raise ApiError('Use a share password of at least 8 characters.')
    return pw


@bp.get('/shares')
def shares_list():
    s = svc()
    site = _site()
    return jsonify(shares=[_share_json(sh) for sh in reversed(s.shares.all())], s3=s.cfg.s3_enabled,
                   defaults={'expires_days': site.shares.expires_days, 'downloads': site.shares.downloads},
                   base_url=site.base_url)


@bp.post('/shares')
def shares_create():
    data = body()
    s = svc()
    site = _site()
    gal = Library(s.cfg.library_dir).gallery(str(data.get('gallery') or ''))
    downloads = data.get('downloads', 'default')
    if downloads not in ('default', 'yes', 'no'):
        raise ApiError('downloads must be default, yes or no')
    expires = parse_expiry(data.get('expires') or None, site.shares.expires_days)
    sh = s.shares.create(gal.rel, expires, downloads, _share_password(data), str(data.get('title') or ''),
                         str(data.get('note') or ''), preview=data.get('preview') is True)
    return jsonify(share=_share_json(sh), job=_republish_shares('new share'))


@bp.patch('/shares/<share_id>')
def shares_update(share_id: str):
    data = body()
    s = svc()
    site = _site()
    sh = s.shares.get(share_id)
    if sh.revoked:
        raise ApiError('This share was revoked; make a new one instead.')
    if 'title' in data:
        sh.title = str(data['title'] or '').strip()
    if 'note' in data:
        sh.note = str(data['note'] or '').strip()
    if 'downloads' in data:
        if data['downloads'] not in ('default', 'yes', 'no'):
            raise ApiError('downloads must be default, yes or no')
        sh.downloads = data['downloads']
    if 'preview' in data:
        if not isinstance(data['preview'], bool):
            raise ApiError('preview must be true or false')
        sh.preview = data['preview']
    if data.get('expires'):
        sh.set_expiry(parse_expiry(str(data['expires']), site.shares.expires_days))
    if data.get('remove_password'):
        sh.set_secret(None)
    elif data.get('password'):
        sh.set_secret(_share_password(data))
    s.shares.save(sh)
    return jsonify(share=_share_json(sh), job=_republish_shares('share changed'))


@bp.post('/shares/<share_id>/revoke')
def shares_revoke(share_id: str):
    body()
    s = svc()
    sh = s.shares.get(share_id)
    if not sh.revoked:
        sh.revoked = now_utc().isoformat()
        s.shares.save(sh)
    return jsonify(share=_share_json(sh), job=_republish_shares('share revoked'))


# ----- publishing -----------------------------------------------------------------------------------

@bp.get('/jobs')
def jobs_list():
    s = svc()
    try:
        public_url = _site().base_url
    except ApiError:
        public_url = ''
    return jsonify(jobs=[j.to_dict() for j in s.jobs.all()], s3=s.cfg.s3_enabled, state=s.state.get(),
                   missing=s.cfg.s3_missing(), public_url=public_url)


@bp.get('/jobs/<job_id>')
def jobs_get(job_id: str):
    job = svc().jobs.get(job_id)
    if job is None:
        raise ApiError('no such job', 404)
    return jsonify(job=job.to_dict(log_lines=int(request.args.get('log', 200))))


@bp.post('/jobs/<job_id>/cancel')
def jobs_cancel(job_id: str):
    body()
    job = svc().jobs.cancel(job_id)
    if job is None:
        raise ApiError('no such job', 404)
    return jsonify(job=job.to_dict())


@bp.post('/publish')
def publish():
    data = body()
    s = svc()
    if not s.cfg.s3_enabled:
        raise ApiError(f'Publishing needs {", ".join(s.cfg.s3_missing())} in the admin\'s environment.', 409)
    args = ['publish']
    title = 'Publish site and shares'
    if data.get('dry_run'):
        args.append('--dry-run')
        title = 'Check what a publish would change'
    job = s.jobs.submit('check' if data.get('dry_run') else 'publish', title, args)
    return jsonify(job=job.to_dict())


# ----- settings and accounts ------------------------------------------------------------------------

@bp.get('/settings')
def settings_get():
    s = svc()
    site = None
    site_error = ''
    try:
        st = SiteConfig.load(s.cfg.config_dir, default_base_url=s.cfg.s3_public_url)
        site = {'title': st.title, 'description': st.description, 'base_url': st.base_url, 'theme': st.theme,
                'footer': st.footer, 'show_exif': st.show_exif, 'custom_css': st.custom_css,
                'fonts': [f.family for f in st.fonts],
                'loading': {'enabled': st.loading.enabled, 'text': st.loading.text, 'subtext': st.loading.subtext,
                            'logo': st.loading.logo, 'font': st.loading.font, 'hold': st.loading.hold,
                            'once': st.loading.once},
                'shares': {'downloads': st.shares.downloads, 'expires_days': st.shares.expires_days}}
    except LibraryError as e:
        site_error = str(e)
    cfg = s.cfg
    try:
        images = [a['name'] for a in s.site.assets()['images']]
    except (LibraryError, OSError):
        images = []
    return jsonify(schema=s.settings.schema(), values=s.settings.values(), site=site, site_error=site_error,
                   images=images,
                   site_file=os.path.join(cfg.config_dir, 'site.yaml'),
                   paths={'library': cfg.library_dir, 'inbox': cfg.inbox_dir, 'trash': cfg.trash_dir,
                          'ingest': cfg.ingest_dir, 'archive': cfg.archive_dir, 'data': cfg.data_dir,
                          'config': cfg.config_dir},
                   s3={'enabled': cfg.s3_enabled, 'bucket': cfg.s3_bucket, 'prefix': cfg.s3_prefix,
                       'endpoint': cfg.s3_endpoint, 'public_url': cfg.s3_public_url})


@bp.patch('/settings')
def settings_patch():
    data = body()
    s = svc()
    values = s.settings.update(data.get('values') or {})
    from ..library import set_skip_patterns
    set_skip_patterns(values.get('ingest.skip', ''))
    s.ingester.poke()
    return jsonify(values=values)


# ----- site settings (site.yaml) --------------------------------------------------------------------

def _site_state() -> dict:
    s = svc()
    try:
        state = s.site.state()
        error = ''
    except LibraryError as e:  # a broken hand edit: show it, and still let the page fix things
        state = {'values': {}, 'fonts': [], 'css': '', 'css_file': 'custom.css', 'themes': s.site.themes(),
                 'assets': s.site.assets(), 'writable': s.site.writable, 'version': s.site.version(),
                 'file': s.site.path}
        error = str(e)
    preview = next((j for j in s.jobs.all() if j.kind == 'preview'), None)
    index = os.path.join(s.preview_dir, 'index.html')
    built = os.path.isfile(index)
    stale = built and _newest_mtime(os.path.dirname(s.site.path)) > os.path.getmtime(index)
    return dict(state, error=error, schema=AppSettings.schema(SITE_SECTIONS), public_url=s.cfg.s3_public_url,
                preview={'built': built, 'stale': stale, 'job': preview.to_dict() if preview else None})


def _newest_mtime(folder):
    """Newest change under the config folder (site.yaml, themes, assets, fonts, custom CSS)."""
    newest = 0.0
    for root, _dirs, files in os.walk(folder):
        for name in files:
            try:
                newest = max(newest, os.path.getmtime(os.path.join(root, name)))
            except OSError:
                pass
    return newest


@bp.get('/site')
def site_get():
    return jsonify(_site_state())


@bp.patch('/site')
def site_patch():
    data = body()
    s = svc()
    values = data.get('values') or {}
    if not isinstance(values, dict):
        raise ApiError('values must be an object')
    css = data.get('css')
    if css is not None and not isinstance(css, str):
        raise ApiError('css must be text')
    s.site.update(values, data.get('fonts'), css, version=data.get('version'))
    s.state.touch()
    return jsonify(_site_state())


@bp.put('/site/assets')
def site_asset_upload():
    s = svc()
    kind = request.args.get('kind')
    if kind not in ('image', 'font'):
        raise ApiError('kind must be image or font')
    name = s.site.save_asset(request.args.get('name', ''), request.stream, kind)
    return jsonify(name=name, assets=s.site.assets())


@bp.delete('/site/assets')
def site_asset_delete():
    body()
    s = svc()
    s.site.delete_asset(request.args.get('name', ''))
    return jsonify(assets=s.site.assets())


@bp.get('/site/watermark-sample')
def site_watermark_sample():
    """One of your photos with the SAVED watermark settings burned in (an SDR JPEG, about 1200 px), so the
    Site page can show the look without a publish. Prefers a photo from a gallery that has it turned on."""
    import io

    from flask import Response
    from PIL import Image

    s = svc()
    try:
        wm = SiteConfig.load(s.cfg.config_dir).watermark_spec()
    except LibraryError as e:
        raise ApiError(str(e)) from e
    galleries = s.ws.library.galleries()
    candidates = [p.path for g in galleries if g.settings.watermark for p in g.photos] + \
                 [p.path for g in galleries for p in g.photos]
    for path in candidates[:200]:
        key = s.previews._cached_key(path)
        m = s.previews.store.manifest(key) if key else None
        if not m:
            continue
        widths = sorted(w['width'] for w in m['widths'])
        width = next((w for w in widths if w >= 1200), widths[-1])
        with Image.open(os.path.join(s.previews.store.folder(key), f'w{width}.jpg')) as im:
            img = im.convert('RGB')
        wm.apply(img)
        out = io.BytesIO()
        img.save(out, 'JPEG', quality=88)
        return Response(out.getvalue(), mimetype='image/jpeg', headers={'Cache-Control': 'no-store'})
    raise ApiError('No photo to show it on yet: add photos to a gallery first.')


@bp.post('/site/preview')
def site_preview():
    body()
    s = svc()
    job = s.jobs.submit('preview', 'Build a preview of the site', ['build', '--out', s.preview_dir])
    return jsonify(job=job.to_dict())


@bp.get('/users')
def users_list():
    s = svc()
    return jsonify(users=[{'name': u.name, 'role': u.role, 'created': u.created, 'me': u.name == g.user.name}
                          for u in s.users.all()])


@bp.post('/users')
def users_add():
    data = body()
    user = svc().users.add(str(data.get('name') or ''), str(data.get('password') or ''), 'admin')
    return jsonify(name=user.name)


@bp.delete('/users/<name>')
def users_remove(name: str):
    body()
    if name == g.user.name:
        raise ApiError("You can't remove your own account while signed in to it.")
    svc().users.remove(name)
    return jsonify(ok=True)


@bp.get('/time')
def server_time():  # lets the page show "x minutes ago" without trusting the browser's clock
    return jsonify(now=time.time())


# ----- lifecycle: Outbox and archive ------------------------------------------------------------------------

def _gallery_or_404(rel: str):
    try:
        return Library(svc().cfg.library_dir).gallery(rel)
    except LibraryError as e:
        raise ApiError(str(e), 404) from e


def _end_shares(rel: str) -> int:
    s = svc()
    n = 0
    for sh in s.shares.all():
        if sh.gallery == rel and sh.active():
            sh.revoked = now_utc().isoformat()
            s.shares.save(sh)
            n += 1
    return n


@bp.get('/outbox')
def outbox():
    s = svc()
    try:
        sts = s.lifecycle()
        gals = {g.rel: g for g in Library(s.cfg.library_dir).galleries()}
    except LibraryError as e:
        raise ApiError(f'The library has a problem: {e}', 409) from e
    def row(st):
        g = gals.get(st.rel)
        cover = g.cover if g else None
        return dict(st.to_json(), photos=len(g.photos) if g else 0, bytes=sum(p.size for p in g.photos) if g else 0,
                    visibility=g.settings.visibility if g else '',
                    cover=_photo('library', cover.path, cover.name, cover.size) if cover else None)
    due = [row(st) for st in sts if st.state == 'due' and s.waits_in_outbox(st)]
    archiving = [row(st) for st in sts if st.state == 'due' and st.action == 'archive' and s.cfg.archive_dir]
    upcoming = sorted((row(st) for st in sts if st.state in ('waiting', 'scheduled')), key=lambda r: r['due_at'])
    from ..lifecycle import list_archives
    return jsonify(due=due, archiving=archiving, upcoming=upcoming, archives=list_archives(s.cfg.archive_dir),
                   archive_dir=bool(s.cfg.archive_dir), format=s.settings.get('lifecycle.format'),
                   grace_days=s.settings.get('lifecycle.grace_days'), action=s.settings.get('lifecycle.action'))


@bp.post('/outbox/archive')
def outbox_archive():
    data = body()
    s = svc()
    if not s.cfg.archive_dir:
        raise ApiError('Archiving needs ARCHIVE_DIR: mount a folder for archives into the container and set it.', 409)
    gal = _gallery_or_404(str(data.get('rel') or ''))
    fmt = data.get('format') or s.settings.get('lifecycle.format')
    if fmt not in ('folder', 'zip', 'tar'):
        raise ApiError('format must be folder, zip or tar')
    if s.archiving(gal.rel):
        raise ApiError('That gallery is already being archived.', 409)
    return jsonify(job=s.submit_archive(gal.rel, fmt, gal.title).to_dict())


@bp.post('/outbox/keep')
def outbox_keep():
    data = body()
    s = svc()
    gal = _gallery_or_404(str(data.get('rel') or ''))
    grace = gal.settings.grace_days if gal.settings.grace_days is not None else s.settings.get('lifecycle.grace_days')
    until = (now_utc().date() + timedelta(days=max(1, grace))).isoformat()  # UTC, like every due date
    st = s.ws.update_gallery(gal.rel, {'hold_until': until})
    s._outbox_cache = None
    return jsonify(settings=_settings_json(st), hold_until=until)


@bp.post('/outbox/inbox')
def outbox_inbox():
    data = body()
    s = svc()
    gal = _gallery_or_404(str(data.get('rel') or ''))
    ended = _end_shares(gal.rel)
    result = s.ws.delete_gallery(gal.rel, s.shares)
    s.state.touch()
    s._outbox_cache = None
    return jsonify({**result, 'ended_shares': ended,
                    'job': _republish_shares('gallery returned to the Inbox') if ended else None})


@bp.post('/outbox/delete')
def outbox_delete():
    """Delete a gallery and its photos for good. The caller must repeat the gallery's path."""
    data = body()
    s = svc()
    gal = _gallery_or_404(str(data.get('rel') or ''))
    if str(data.get('confirm') or '').strip().strip('/') != gal.rel:
        raise ApiError(f'Type the gallery\'s path ({gal.rel}) to confirm.')
    folder = gal.path
    for dirpath, _dirs, files in os.walk(folder):
        if dirpath != folder and any(is_photo_name(f) for f in files) and '@eaDir' not in dirpath:
            raise ApiError('This gallery has galleries inside it; move or delete those first.', 409)
    ended = _end_shares(gal.rel)
    shutil.rmtree(folder)
    s.state.touch()
    s._outbox_cache = None
    return jsonify(deleted=gal.rel, photos=len(gal.photos), ended_shares=ended,
                   job=_republish_shares('gallery deleted') if ended else None)


@bp.post('/archive/restore')
def archive_restore():
    data = body()
    s = svc()
    if not s.cfg.archive_dir:
        raise ApiError('ARCHIVE_DIR is not set.', 409)
    archive_id = str(data.get('id') or '')
    from ..lifecycle import list_archives
    match = [m for m in list_archives(s.cfg.archive_dir) if m['id'] == archive_id]
    if not match:
        raise ApiError('No such archive.', 404)
    job = s.jobs.submit('restore', f'Restore "{match[0].get("title") or match[0]["rel"]}"', ['restore', archive_id])
    return jsonify(job=job.to_dict())


@bp.get('/gallery/zip')
def gallery_zip():
    """All of a gallery's original files as one .zip, streamed (nothing is written to disk)."""
    from ..lifecycle import zip_stream
    gal = _gallery_or_404(_rel_arg())
    files = [(p.name, p.path) for p in gal.photos]
    name = (slugify(gal.title) or 'gallery') + '.zip'
    resp = Response(stream_with_context(zip_stream(files)), mimetype='application/zip')
    resp.headers['Content-Disposition'] = f'attachment; filename="{name}"'
    resp.headers['Cache-Control'] = 'no-store'
    return resp


# ----- quick share: a selection of Inbox photos -> a private gallery + a share, in one step --------------------

def _free_rel(base: str) -> str:
    """`base`, or base-2, base-3… A folder that only holds other galleries (no gallery.yaml, no photos of
    its own) is free: it becomes a gallery around them."""
    lib = svc().cfg.library_dir

    def taken(rel):
        path = os.path.join(lib, *rel.split('/'))
        if not os.path.exists(path):
            return False
        if not os.path.isdir(path) or os.path.exists(os.path.join(path, 'gallery.yaml')):
            return True
        return any(is_photo_name(n) for n in os.listdir(path))
    rel, n = base, 2
    while taken(rel):
        rel = f'{base}-{n}'
        n += 1
    return rel


@bp.post('/quickshare')
def quickshare():
    data = body()
    s = svc()
    site = _site()
    refs = _refs(data)
    if not refs:
        raise ApiError('Select some photos first.')
    if any(area != 'inbox' for area, _ in refs):
        raise ApiError('Quick share takes photos from the Inbox; to share a gallery, use its Share button.')
    title = str(data.get('gallery_title') or '').strip()
    if not title:
        raise ApiError('Give the new gallery a name.')
    # Everything that can be refused is checked before anything moves.
    downloads = data.get('downloads', 'default')
    if downloads not in ('default', 'yes', 'no'):
        raise ApiError('downloads must be default, yes or no')
    expires = parse_expiry(data.get('expires') or None, site.shares.expires_days)
    password = _share_password(data)
    rel = str(data.get('rel') or '').strip().strip('/') or _free_rel('shared/' + slugify(title))
    rel = s.ws.create_gallery(rel, title, 'private')
    moved = s.ws.move_to_gallery(refs, rel)
    sh = s.shares.create(rel, expires, downloads, password, str(data.get('title') or ''), str(data.get('note') or ''),
                         preview=data.get('preview') is True)
    s.state.touch()
    s._outbox_cache = None
    return jsonify(gallery=rel, moved=moved, share=_share_json(sh), job=_republish_shares('new share'))


# ----- email ------------------------------------------------------------------------------------------------

@bp.post('/email/test')
def email_test():
    data = body()
    s = svc()
    from ..mail import MailError, parse_recipients
    try:
        to = parse_recipients(data.get('to'))
        site = _site()
        s.mailer.send(to, f'Test email from {site.title}',
                      f'This is a test from the I-Mage admin of {site.title}. Email works.')
    except MailError as e:
        raise ApiError(str(e)) from e
    return jsonify(sent=to)


@bp.post('/shares/<share_id>/email')
def shares_email(share_id: str):
    data = body()
    s = svc()
    from ..mail import MailError, parse_recipients, share_message
    sh = s.shares.get(share_id)
    if not sh.active():
        raise ApiError('This share has ended; make a new one to send.')
    site = _site()
    if not site.base_url:
        raise ApiError('Set the site address (Site → Address, or S3_PUBLIC_URL) first: emails need the full https:// link.')
    message = str(data.get('message') or '')
    if len(message) > 4000:
        raise ApiError('That message is too long.')
    try:
        to = parse_recipients(data.get('to'))
        title = sh.title
        if not title:
            try:
                title = Library(s.cfg.library_dir).gallery(sh.gallery).title
            except LibraryError:
                title = ''
        subject, text, html_body = share_message(site.title, title, sh.url(site.base_url), sh.expires, bool(sh.password),
                                                 message)
        s.mailer.send(to, subject, text, html_body)
    except MailError as e:
        raise ApiError(str(e)) from e
    log.info('Emailed share %s to %d recipient(s)', sh.id, len(to))
    return jsonify(sent=to)


# ----- your own tags ------------------------------------------------------------------------------------------

@bp.get('/tags')
def tags_list():
    return jsonify(tags=sorted(({'tag': t, 'photos': n} for t, n in svc().tags.all_tags().items()),
                               key=lambda x: x['tag'].lower()))


@bp.post('/photos/tags')
def photos_tags():
    """Add and/or remove your own tags on some photos: {photos: [...], add: [...], remove: [...]}."""
    data = body()
    s = svc()
    refs = _refs(data)
    add, remove = data.get('add') or [], data.get('remove') or []
    if not isinstance(add, list) or not isinstance(remove, list) or len(add) + len(remove) > 50:
        raise ApiError('add and remove must be lists of tags')
    keys = []
    for area, rel in refs:
        try:
            path = s.ws.resolve(area, rel)
        except CurateError as e:
            raise ApiError(str(e)) from e
        keys.append(s.previews.key_for(path))
    try:
        s.tags.change(keys, add, remove)
    except ValueError as e:
        raise ApiError(str(e)) from e
    return jsonify(photos=[{'area': a, 'rel': r, 'tags': s.tags.get(k)} for (a, r), k in zip(refs, keys)])
