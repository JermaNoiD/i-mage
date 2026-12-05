"""Small persistent admin state: when the library last changed vs. when the site was last published."""
from __future__ import annotations

import json
import os
import threading
import time


class AdminState:
    def __init__(self, data_dir: str):
        self.path = os.path.join(data_dir, 'admin', 'state.json')
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)

    def _load(self) -> dict:
        try:
            with open(self.path) as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, data: dict) -> None:
        tmp = self.path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(data, f)
        os.replace(tmp, self.path)

    def touch(self) -> None:
        """Something that affects the published site or shares changed."""
        with self._lock:
            data = self._load()
            data['changed_at'] = time.time()
            self._save(data)

    def published(self, started: float) -> None:
        with self._lock:
            data = self._load()
            data['published_at'] = started
            self._save(data)

    def get(self) -> dict:
        with self._lock:
            data = self._load()
        changed, published = data.get('changed_at', 0.0), data.get('published_at', 0.0)
        return {'changed_at': changed, 'published_at': published, 'unpublished': changed > published}
