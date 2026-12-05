"""Settings edited in the admin, described by a registry so the Settings page renders and validates them
generically.

Each Section has a *source*:
  - 'admin'      values in <DATA_DIR>/admin/settings.json, edited on the Settings page
  - 'site.yaml'  shown read-only for now; making it editable means giving SiteConfig a writer and switching
                 the section's source, with no change to the page or the API.

Adding an option = adding a Field here and reading it with `settings.get(key)` where it applies.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field


class SettingsError(ValueError):
    pass


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str  # bool | choice | int | text
    default: object
    help: str = ''
    choices: tuple[tuple[str, str], ...] = ()  # (value, label)
    min: int = 0
    max: int = 0

    def clean(self, value):
        if self.kind == 'bool':
            if isinstance(value, bool):
                return value
            raise SettingsError(f'{self.label}: expected on or off')
        if self.kind == 'choice':
            if value in [c[0] for c in self.choices]:
                return value
            raise SettingsError(f'{self.label}: choose one of {", ".join(c[1] for c in self.choices)}')
        if self.kind == 'int':
            if isinstance(value, bool):
                raise SettingsError(f'{self.label}: expected a whole number')
            try:
                value = int(value)
            except (TypeError, ValueError) as e:
                raise SettingsError(f'{self.label}: expected a whole number') from e
            if not self.min <= value <= self.max:
                raise SettingsError(f'{self.label}: must be between {self.min} and {self.max}')
            return value
        if self.kind == 'text':
            value = str(value or '').strip()
            if len(value) > 500:
                raise SettingsError(f'{self.label}: too long')
            return value
        raise SettingsError(f'unknown field kind {self.kind}')

    def to_json(self) -> dict:
        return {'key': self.key, 'label': self.label, 'kind': self.kind, 'default': self.default, 'help': self.help,
                'choices': [list(c) for c in self.choices], 'min': self.min, 'max': self.max}


@dataclass(frozen=True)
class Section:
    id: str
    title: str
    source: str  # 'admin' | 'site.yaml'
    fields: tuple[Field, ...] = field(default_factory=tuple)
    help: str = ''


INBOX = Section('inbox', 'Inbox and ingest', 'admin', (
    Field('ingest.enabled', 'Watch the ingest folder', 'bool', True,
          'New photos dropped into the ingest folder are brought into the Inbox. Needs INGEST_DIR to be set.'),
    Field('ingest.mode', 'When bringing files in', 'choice', 'move',
          'Move empties the ingest folder. Copy leaves the files where they are and remembers what it has '
          'already imported.',
          choices=(('move', 'Move them into the Inbox'), ('copy', 'Copy them, leave the originals'))),
    Field('ingest.interval', 'Check every (seconds)', 'int', 30, min=5, max=3600),
    Field('ingest.settle', 'Wait until a file is unchanged for (seconds)', 'int', 10,
          'So a file still being copied in is never picked up half-written.', min=2, max=600),
    Field('inbox.grouping', 'Group the Inbox', 'choice', 'import',
          choices=(('import', 'By import (each upload or ingest run)'), ('date', 'By the day the photo was taken'))),
    Field('inbox.duplicates', 'Photos already in the library', 'choice', 'skip',
          'Compared by content, not by name.',
          choices=(('skip', 'Skip them'), ('keep', 'Import them anyway'))),
))

SECTIONS: tuple[Section, ...] = (INBOX,)
FIELDS: dict[str, Field] = {f.key: f for s in SECTIONS for f in s.fields}


class AppSettings:
    def __init__(self, data_dir: str):
        self.path = os.path.join(data_dir, 'admin', 'settings.json')
        self._lock = threading.Lock()
        self._cache: dict | None = None
        self._mtime: float | None = None

    def _load(self) -> dict:
        try:
            mtime = os.path.getmtime(self.path)
        except FileNotFoundError:
            return {}
        if self._cache is None or mtime != self._mtime:
            try:
                with open(self.path) as f:
                    raw = json.load(f)
            except ValueError:
                raw = {}
            self._cache, self._mtime = raw if isinstance(raw, dict) else {}, mtime
        return self._cache

    def get(self, key: str):
        f = FIELDS[key]
        with self._lock:
            value = self._load().get(key, f.default)
        try:
            return f.clean(value)
        except SettingsError:
            return f.default  # a hand-edited bad value falls back rather than breaking the admin

    def values(self) -> dict:
        return {k: self.get(k) for k in FIELDS}

    def update(self, changes: dict) -> dict:
        unknown = sorted(set(changes) - set(FIELDS))
        if unknown:
            raise SettingsError(f'unknown setting(s): {", ".join(unknown)}')
        for key in changes:
            if [s for s in SECTIONS if FIELDS[key] in s.fields][0].source != 'admin':
                raise SettingsError(f'{key} is not editable here')
        cleaned = {k: FIELDS[k].clean(v) for k, v in changes.items()}
        with self._lock:
            data = dict(self._load())
            data.update(cleaned)
            os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
            tmp = self.path + '.tmp'
            with open(tmp, 'w') as f:
                json.dump(data, f, indent=1, sort_keys=True)
            os.replace(tmp, self.path)
            self._cache = None
        return self.values()

    @staticmethod
    def schema() -> list[dict]:
        return [{'id': s.id, 'title': s.title, 'source': s.source, 'help': s.help,
                 'fields': [f.to_json() for f in s.fields]} for s in SECTIONS]
