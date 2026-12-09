"""The web admin: a Flask app run by gunicorn as ONE worker process with threads (see server.py).

Security model
  - Every page and API needs a signed-in account; the only open pages are /login and, until the first
    account exists, /setup (which also needs the setup code from the log).
  - Session cookie: signed (secret in <DATA>/admin/secret.key), HttpOnly, SameSite=Lax, Secure when
    ADMIN_COOKIE_SECURE is set. It carries the account's epoch, so a password change signs out every other
    session.
  - CSRF: every state-changing request must carry the session's token (form field or X-CSRF-Token header).
  - Strict CSP (scripts and styles from this origin only), no framing, no referrer.
"""
from __future__ import annotations

import logging
import os
import secrets
import threading
import time
from datetime import timedelta

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template, request, send_from_directory,
                   session, url_for)
from werkzeug.exceptions import NotFound

from .. import __version__
from ..app_settings import AppSettings
from ..auth import AuthError, Throttle, UserStore, check_password_rules
from ..config import Config
from ..formats import LABELS, PHOTO_EXTENSIONS, is_photo_name
from ..library import LibraryError, is_clutter_dir, set_skip_patterns
from ..curate import Workspace
from ..services import Ingester, Jobs, Previews
from ..shares import ShareStore
from ..site_settings import SiteSettings
from .state import AdminState

log = logging.getLogger('i_mage.admin')
HERE = os.path.dirname(__file__)
OPEN_ENDPOINTS = {'login', 'setup', 'static', 'healthz', 'brand_logo'}


class Services:
    """Everything the views need, made once per process."""

    def __init__(self, cfg: Config, start: bool = True, job_env: dict | None = None):
        self.cfg = cfg
        os.makedirs(cfg.inbox_dir, exist_ok=True)
        self.users = UserStore(cfg.data_dir)
        self.settings = AppSettings(cfg.data_dir, defaults={'publish.workers': cfg.publish_workers})
        self.state = AdminState(cfg.data_dir)
        self.previews = Previews(cfg.data_dir)
        self.ws = Workspace(cfg, self.settings, self.previews)
        self.shares = ShareStore(cfg.data_dir)
        from ..tags import TagStore
        self.tags = TagStore(cfg.data_dir)
        self.site = SiteSettings(cfg.config_dir)
        self.preview_dir = os.path.join(cfg.data_dir, 'preview')
        self.ingester = Ingester(self.ws, self.settings, on_change=self.state.touch)
        self.jobs = Jobs(cfg.data_dir, env=job_env)
        self.jobs.on_finish = self._job_finished
        # Jobs run the command line in a subprocess: hand it the admin's own settings.
        self.jobs.env_hook = lambda: {'PUBLISH_WORKERS': str(self.settings.get('publish.workers')),
                                      'SKIP_NAMES': self.settings.get('ingest.skip')}
        set_skip_patterns(self.settings.get('ingest.skip'))
        self.throttle = Throttle()
        from ..mail import Mailer
        self.mailer = Mailer(self.settings, cfg.smtp_password)
        if start:
            self.previews.start()
            self.ingester.start()
            threading.Thread(target=self._maintenance, name='maintenance', daemon=True).start()
            threading.Thread(target=self._lifecycle_loop, name='lifecycle', daemon=True).start()

    def all_photo_paths(self) -> list[str]:
        """Every photo the admin shows: galleries, Inbox and Trash."""
        paths = []
        for area in ('library', 'inbox', 'trash'):
            root = self.ws.roots[area]
            for dirpath, dirnames, files in os.walk(root):
                if area == 'library':  # the inbox/trash are walked as their own areas
                    dirnames[:] = [d for d in dirnames if not d.startswith('_') and not is_clutter_dir(d)]
                else:
                    dirnames[:] = [d for d in dirnames if not is_clutter_dir(d)]
                paths += [os.path.join(dirpath, f) for f in files if is_photo_name(f)]
        return paths

    def _maintenance(self) -> None:
        """Index every photo (previews, and content keys for duplicate detection) at start, then every 6 hours;
        drop previews of photos that are gone."""
        while True:
            try:
                paths = self.all_photo_paths()
                self.previews.request(paths)
                removed = self.previews.prune(set(paths))
                if removed:
                    log.info('Removed %d unused preview(s)', removed)
            except Exception:
                log.exception('Maintenance pass failed')
            time.sleep(6 * 3600)

    def _job_finished(self, job) -> None:
        if job.state == 'done' and job.kind == 'publish':
            self.state.published(job.started)
        if job.kind in ('archive', 'restore'):
            self._outbox_cache = None
            if job.state == 'done' and job.kind == 'archive' and self.cfg.s3_enabled and '--no-publish' not in job.args:
                self.state.published(job.finished)  # the archive job published the change itself
            else:
                self.state.touch()

    # ----- gallery lifecycle (lifecycle.py) -----

    _outbox_cache = None

    def lifecycle(self, now=None) -> list:
        from ..lifecycle import statuses
        from ..shares import now_utc
        return statuses(self.cfg.library_dir, self.shares.all(), self.settings.get('lifecycle.action'),
                        self.settings.get('lifecycle.grace_days'), now or now_utc())

    def outbox_count(self) -> int:
        """Galleries waiting for a decision (cached for a minute: the nav asks often)."""
        cached = self._outbox_cache
        if cached and time.time() - cached[0] < 60:
            return cached[1]
        try:
            n = sum(1 for st in self.lifecycle() if st.state == 'due' and self.waits_in_outbox(st))
        except Exception:
            n = 0
        self._outbox_cache = (time.time(), n)
        return n

    def waits_in_outbox(self, st) -> bool:
        return st.action == 'outbox' or (st.action == 'archive' and not self.cfg.archive_dir)

    def archiving(self, rel: str) -> bool:
        return any(j.kind == 'archive' and j.args[1:2] == [rel] for j in self.jobs.active())

    def submit_archive(self, rel: str, fmt: str, title: str):
        args = ['archive', rel, '--format', fmt] + ([] if self.cfg.s3_enabled else ['--no-publish'])
        return self.jobs.submit('archive', f'Archive "{title}" ({fmt})', args)

    def lifecycle_sweep(self) -> list:
        """Archive galleries that are due and set to archive automatically. Returns the jobs started."""
        started = []
        if not self.cfg.archive_dir:
            return started
        for st in self.lifecycle():
            if st.state == 'due' and st.action == 'archive' and not self.archiving(st.rel):
                log.info('Archiving %s automatically (%s)', st.rel, st.reason)
                started.append(self.submit_archive(st.rel, self.settings.get('lifecycle.format'), st.title))
        self._outbox_cache = None
        return started

    def _lifecycle_loop(self) -> None:
        time.sleep(120)  # let the admin settle after a start
        while True:
            try:
                self.lifecycle_sweep()
            except Exception:
                log.exception('Lifecycle check failed')
            time.sleep(3600)


def create_app(cfg: Config | None = None, services: Services | None = None, start: bool = True) -> Flask:
    cfg = cfg or Config.from_env()
    svc = services or Services(cfg, start=start)
    app = Flask(__name__, template_folder=os.path.join(HERE, 'templates'), static_folder=os.path.join(HERE, 'static'))
    app.secret_key = svc.users.secret_key()
    app.config.update(
        SESSION_COOKIE_NAME='i_mage_admin',
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',  # plus the CSRF token on every change
        SESSION_COOKIE_SECURE=cfg.admin_cookie_secure,
        PERMANENT_SESSION_LIFETIME=timedelta(days=30),
        MAX_CONTENT_LENGTH=None,  # uploads stream (PUT); JSON bodies are capped in api.py
        JSON_SORT_KEYS=False,
        TEMPLATES_AUTO_RELOAD=False,
    )
    if cfg.admin_trust_proxy:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[method-assign]
    app.extensions['i_mage'] = svc

    code = svc.users.setup_code()
    if code:
        bar = '=' * 64
        log.warning('\n%s\n I-Mage first-time setup: open the admin and enter this code:\n\n     %s\n\n'
                    ' (It is also in %s.)\n%s', bar, code, os.path.join(svc.users.dir, 'setup-code'), bar)

    @app.context_processor
    def _globals():
        return {'version': __version__, 'user': g.get('user'), 'csrf': session.get('csrf', ''),
                'brand_name': svc.settings.get('branding.name') or 'I-Mage', 'brand_logo': _brand_logo_path(),
                'email_on': svc.mailer.enabled,
                'cfg': cfg, 'asset': _asset_url, 'photo_accept': ','.join(PHOTO_EXTENSIONS),
                'photo_labels': LABELS.replace('JPEG, ', '')}

    def _asset_url(name: str) -> str:
        path = os.path.join(app.static_folder or '', name)
        try:
            v = int(os.path.getmtime(path))
        except OSError:
            v = 0
        return url_for('static', filename=name, v=v)

    @app.before_request
    def _auth():
        g.svc = svc
        g.user = None
        if request.endpoint in OPEN_ENDPOINTS:
            return None
        if not svc.users.has_users():
            return _deny('Setup needed', url_for('setup'))
        name = session.get('user')
        user = svc.users.get(name) if name else None
        if user is None or session.get('epoch') != user.epoch:
            session.clear()
            return _deny('Signed out', url_for('login', next=request.full_path if request.method == 'GET' else None))
        g.user = user
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            token = request.headers.get('X-CSRF-Token') or request.form.get('csrf', '')
            if not token or not secrets.compare_digest(token, session.get('csrf', '')):
                if _is_api():
                    return jsonify(error='This page is out of date. Reload it and try again.'), 403
                abort(403)
        return None

    @app.after_request
    def _headers(resp):
        resp.headers.setdefault('Content-Security-Policy',
            "default-src 'self'; img-src 'self' blob: data:; style-src 'self'; script-src 'self'; "
            "connect-src 'self'; font-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'; "
            "object-src 'none'")
        resp.headers['X-Frame-Options'] = 'DENY'
        resp.headers['X-Content-Type-Options'] = 'nosniff'
        resp.headers['Referrer-Policy'] = 'no-referrer'
        resp.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'
        if request.endpoint != 'static' and not request.path.startswith('/media/'):
            resp.headers['Cache-Control'] = 'no-store'
        if request.endpoint == 'preview':
            resp.headers['X-Frame-Options'] = 'SAMEORIGIN'  # the Site page may show it in a frame
        return resp

    def _is_api() -> bool:
        return request.path.startswith('/api/')

    def _deny(msg: str, where: str):
        if _is_api():
            return jsonify(error=msg + '. Reload the page.'), 401
        return redirect(where)

    def _client() -> str:
        return request.remote_addr or '?'

    def _start_session(user) -> None:
        session.clear()
        session.permanent = True
        session['user'] = user.name
        session['epoch'] = user.epoch
        session['csrf'] = secrets.token_urlsafe(32)
        session['since'] = int(time.time())

    def _safe_next(target: str | None) -> str:
        if target and target.startswith('/') and not target.startswith('//') and '\\' not in target:
            return target
        return url_for('inbox')

    # ----- open pages ------------------------------------------------------------------------------

    @app.get('/healthz')
    def healthz():
        return jsonify(ok=True, version=__version__)

    @app.route('/setup', methods=['GET', 'POST'])
    def setup():
        if svc.users.has_users():
            return redirect(url_for('login'))
        code_file = os.path.join(svc.users.dir, 'setup-code')
        if not os.path.exists(code_file):  # accounts removed while running: make (and log) a new code
            log.warning('I-Mage first-time setup code: %s (also in %s)', svc.users.setup_code(), code_file)
        error = ''
        if request.method == 'POST':
            wait = svc.throttle.wait_seconds('setup', 'ip:' + _client())
            name = request.form.get('name', '')
            try:
                if wait:
                    raise AuthError(f'Too many tries. Wait {wait} seconds.')
                if not svc.users.check_setup_code(request.form.get('code', '')):
                    svc.throttle.failed('setup', 'ip:' + _client())
                    raise AuthError("That setup code isn't right. It's in the admin's log.")
                if request.form.get('password') != request.form.get('confirm'):
                    raise AuthError("The two passwords don't match.")
                user = svc.users.first_user(name, request.form.get('password', ''))
            except AuthError as e:
                error = str(e)
            else:
                svc.throttle.succeeded('setup', 'ip:' + _client())
                log.info('Setup done: account %s created from %s', user.name, _client())
                _start_session(user)
                return redirect(url_for('inbox'))
        return render_template('setup.html', error=error, form=request.form, code_file=os.path.join(svc.users.dir, 'setup-code'))

    @app.route('/login', methods=['GET', 'POST'])
    def login():
        if not svc.users.has_users():
            return redirect(url_for('setup'))
        error = ''
        if request.method == 'POST':
            name = (request.form.get('name') or '').strip().lower()
            keys = ('ip:' + _client(), 'user:' + name)
            wait = svc.throttle.wait_seconds(*keys)
            if wait:
                error = f'Too many failed sign-ins. Try again in {wait} seconds.'
            else:
                user = svc.users.verify(name, request.form.get('password', ''))
                if user is None:
                    svc.throttle.failed(*keys)
                    log.warning('Failed sign-in for %r from %s', name[:40], _client())
                    error = 'Wrong user name or password.'
                else:
                    svc.throttle.succeeded(*keys)
                    _start_session(user)
                    return redirect(_safe_next(request.args.get('next')))
        return render_template('login.html', error=error, name=request.form.get('name', ''))

    @app.post('/logout')
    def logout():
        session.clear()
        return redirect(url_for('login'))

    # ----- pages (data comes from the API) ---------------------------------------------------------

    @app.get('/')
    def home():
        return redirect(url_for('inbox'))

    @app.get('/inbox')
    def inbox():
        return render_template('inbox.html', page='inbox')

    @app.get('/galleries')
    def galleries():
        return render_template('galleries.html', page='galleries')

    @app.get('/gallery')
    def gallery():
        return render_template('gallery.html', page='gallery', rel=request.args.get('rel', ''))

    @app.get('/shares')
    def shares():
        return render_template('shares.html', page='shares')

    @app.get('/publish')
    def publish():
        return render_template('publish.html', page='publish')

    @app.get('/outbox')
    def outbox():
        return render_template('outbox.html', page='outbox')

    @app.get('/settings')
    def settings():
        return render_template('settings.html', page='settings')

    @app.get('/site')
    def site():
        return render_template('site.html', page='site')

    # ----- site preview: the public site as `build` writes it, signed-in only --------------------

    PREVIEW_CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
                   "font-src 'self'; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")

    @app.get('/preview/')
    @app.get('/preview/<path:rel>')
    def preview(rel: str = ''):
        root = svc.preview_dir
        if not os.path.isfile(os.path.join(root, 'index.html')):
            return redirect(url_for('site') + '#preview')
        if rel == '' or rel.endswith('/'):
            rel += 'index.html'
        elif os.path.isdir(os.path.join(root, rel)):
            return redirect(request.path + '/')
        status = 200
        try:
            resp = send_from_directory(root, rel, max_age=0)
        except NotFound:
            resp, status = send_from_directory(root, '404.html', max_age=0), 404
        resp.status_code = status
        resp.headers['X-I-Mage-Preview'] = '1'
        resp.headers['Content-Security-Policy'] = PREVIEW_CSP  # the site's own policy (inline styles allowed)
        return resp

    def _brand_logo_path():
        """The uploaded image chosen as the admin's logo, or None (then the hood is shown)."""
        rel = svc.settings.get('branding.logo')
        if not rel:
            return None
        try:
            return svc.site.asset_path(rel)
        except LibraryError:
            return None  # deleted since: fall back to the hood

    @app.template_filter('brand_version')
    def _brand_version(path):
        try:
            return int(os.path.getmtime(path))
        except OSError:
            return 0

    @app.get('/brand-logo')
    def brand_logo():
        # open to signed-out visitors (sign-in page), but only ever the one image chosen in Branding
        path = _brand_logo_path()
        if not path:
            abort(404)
        resp = send_from_directory(os.path.dirname(path), os.path.basename(path), max_age=300)
        resp.headers['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"  # SVG: no scripts
        return resp

    @app.get('/site-assets/<path:rel>')
    def site_asset(rel: str):
        try:
            path = svc.site.asset_path(rel)
        except LibraryError:
            abort(404)
        resp = send_from_directory(os.path.dirname(path), os.path.basename(path), max_age=0)
        resp.headers['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"  # SVG: no scripts
        return resp

    @app.post('/account/password')
    def account_password():
        user = g.user
        current = request.form.get('current', '')
        new = request.form.get('password', '')
        try:
            if svc.users.verify(user.name, current) is None:
                raise AuthError('Your current password is wrong.')
            if new != request.form.get('confirm'):
                raise AuthError("The two new passwords don't match.")
            check_password_rules(new, user.name)
            user = svc.users.set_password(user.name, new)
        except AuthError as e:
            flash(str(e), 'error')
        else:
            _start_session(user)
            flash('Password changed. Other devices have been signed out.', 'ok')
        return redirect(url_for('settings') + '#account')

    # ----- previews (signed in only: inbox photos are private) -------------------------------------

    @app.get('/media/p/<key>/<name>')
    def preview_file(key: str, name: str):
        if not (len(key) == 24 and all(c in '0123456789abcdef' for c in key)):
            abort(404)
        if not (name.startswith('w') and name.endswith('.jpg') and name[1:-4].isdigit()):
            abort(404)
        resp = send_from_directory(svc.previews.store.folder(key), name, mimetype='image/jpeg', max_age=86400 * 30)
        resp.headers['Cache-Control'] = 'private, max-age=2592000, immutable'
        return resp

    from .api import bp as api_bp
    app.register_blueprint(api_bp)
    return app
