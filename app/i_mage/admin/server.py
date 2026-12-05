"""Run the admin under gunicorn: ONE worker process (the background services live in it) with threads."""
from __future__ import annotations

import logging
import os
import sys

from ..config import Config

log = logging.getLogger('i_mage.admin')


def run(cfg: Config) -> int:
    from gunicorn.app.base import BaseApplication

    for path, what in ((cfg.library_dir, 'LIBRARY_DIR'), (cfg.data_dir, 'DATA_DIR')):
        if not os.path.isdir(path):
            print(f'error: {what} {path} does not exist', file=sys.stderr)
            return 2
    if not os.access(cfg.library_dir, os.W_OK):
        print(f'error: the admin moves photos and writes gallery.yaml files, so {cfg.library_dir} must be mounted '
              f'read-write (it is read-only or not writable by uid {os.getuid()})', file=sys.stderr)
        return 2

    class AdminApp(BaseApplication):
        def load_config(self):
            for key, value in {
                'bind': f'{cfg.admin_bind}:{cfg.admin_port}',
                'workers': 1,  # REQUIRED: jobs, previews and the ingest watcher live in this one process
                'worker_class': 'gthread',
                'threads': cfg.admin_threads,
                'timeout': 120,
                'graceful_timeout': 20,
                'keepalive': 5,
                'accesslog': '-' if os.getenv('ADMIN_ACCESS_LOG') else None,
                'errorlog': '-',
                'loglevel': 'info',
                'forwarded_allow_ips': '*' if cfg.admin_trust_proxy else '127.0.0.1',
                'proc_name': 'i-mage-admin',
            }.items():
                self.cfg.set(key, value)

        def load(self):
            from .app import create_app
            return create_app(cfg)

    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s', force=True)
    log.info('I-Mage admin on http://%s:%d (%s)', cfg.admin_bind, cfg.admin_port, cfg.describe())
    AdminApp().run()
    return 0
