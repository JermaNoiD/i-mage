"""Admin accounts: first-run setup, password hashing, login throttling.

State lives in <DATA_DIR>/admin/ (folder 0700, files 0600):

  users.json       accounts: name, scrypt hash, role, session epoch
  secret.key       signs the session cookies (random, made on first start)
  setup-code       one-time code for the first-run setup page (deleted once an account exists)

First run: with no accounts, every page leads to /setup, which asks for the setup code. The code is printed in
the container log (and kept in setup-code), so only someone who can read the server's log can claim the admin;
another device on the network that happens to open the page first can't. `python -m i_mage user reset NAME`
resets a forgotten password from the host.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from dataclasses import asdict, dataclass

from werkzeug.security import check_password_hash, generate_password_hash

MIN_PASSWORD = 10
# scrypt (memory-hard) wherever OpenSSL provides it, as in the container; PBKDF2 only on Pythons built without
# it (macOS's LibreSSL). check_password_hash reads the method from each stored hash, so both keep working.
HASH_METHOD = 'scrypt' if hasattr(hashlib, 'scrypt') else 'pbkdf2:sha256:600000'
ROLES = ('admin',)  # step 5 adds a culling-only role for a second editor
_NAME = re.compile(r'^[a-z0-9][a-z0-9._-]{0,31}$')
_dummy_hash = ''


def _dummy() -> str:
    """Checked when the user doesn't exist, so a wrong name costs as long as a wrong password."""
    global _dummy_hash
    if not _dummy_hash:
        _dummy_hash = generate_password_hash(secrets.token_hex(8), method=HASH_METHOD)
    return _dummy_hash


class AuthError(ValueError):
    pass


def _write_private(path: str, data: bytes) -> None:
    tmp = path + '.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(data)
    os.replace(tmp, path)


def check_password_rules(password: str, name: str = '') -> None:
    if len(password) < MIN_PASSWORD:
        raise AuthError(f'Use at least {MIN_PASSWORD} characters.')
    if len(password) > 1024:
        raise AuthError('That password is too long.')
    if name and password.lower() == name.lower():
        raise AuthError("The password can't be the user name.")


def normalize_name(name: str) -> str:
    name = (name or '').strip().lower()
    if not _NAME.match(name):
        raise AuthError('User names are 1-32 characters: lowercase letters, digits, dot, dash or underscore.')
    return name


@dataclass
class User:
    name: str
    hash: str
    role: str = 'admin'
    created: float = 0.0
    epoch: int = 0  # bumped on password change: signs out every other session


class UserStore:
    def __init__(self, data_dir: str):
        self.dir = os.path.join(data_dir, 'admin')
        self.path = os.path.join(self.dir, 'users.json')
        self._lock = threading.Lock()
        os.makedirs(self.dir, mode=0o700, exist_ok=True)

    # ----- accounts --------------------------------------------------------------------------------

    def _load(self) -> dict[str, User]:
        try:
            with open(self.path) as f:
                raw = json.load(f)
        except FileNotFoundError:
            return {}
        return {u['name']: User(**u) for u in raw.get('users', [])}

    def _save(self, users: dict[str, User]) -> None:
        data = {'users': [asdict(u) for u in sorted(users.values(), key=lambda u: u.created)]}
        _write_private(self.path, json.dumps(data, indent=1).encode())

    def all(self) -> list[User]:
        with self._lock:
            return sorted(self._load().values(), key=lambda u: u.created)

    def get(self, name: str) -> User | None:
        with self._lock:
            return self._load().get(name)

    def has_users(self) -> bool:
        return bool(self.all())

    def add(self, name: str, password: str, role: str = 'admin') -> User:
        name = normalize_name(name)
        check_password_rules(password, name)
        if role not in ROLES:
            raise AuthError(f'role must be one of {", ".join(ROLES)}')
        with self._lock:
            users = self._load()
            if name in users:
                raise AuthError(f'There is already a user called {name}.')
            user = User(name, generate_password_hash(password, method=HASH_METHOD), role, time.time())
            users[name] = user
            self._save(users)
            return user

    def verify(self, name: str, password: str) -> User | None:
        user = self.get((name or '').strip().lower())
        if user is None:
            check_password_hash(_dummy(), password or '')
            return None
        return user if check_password_hash(user.hash, password or '') else None

    def set_password(self, name: str, password: str) -> User:
        check_password_rules(password, name)
        with self._lock:
            users = self._load()
            if name not in users:
                raise AuthError(f'No user {name}.')
            user = users[name]
            user.hash = generate_password_hash(password, method=HASH_METHOD)
            user.epoch += 1
            self._save(users)
            return user

    def remove(self, name: str) -> None:
        with self._lock:
            users = self._load()
            if name not in users:
                raise AuthError(f'No user {name}.')
            if len(users) == 1:
                raise AuthError("You can't remove the last account.")
            del users[name]
            self._save(users)

    # ----- secrets ---------------------------------------------------------------------------------

    def secret_key(self) -> bytes:
        path = os.path.join(self.dir, 'secret.key')
        with self._lock:
            try:
                with open(path, 'rb') as f:
                    key = f.read()
                if len(key) >= 32:
                    return key
            except FileNotFoundError:
                pass
            key = secrets.token_bytes(48)
            _write_private(path, key)
            return key

    def setup_code(self) -> str | None:
        """The first-run code (made on demand), or None once an account exists."""
        path = os.path.join(self.dir, 'setup-code')
        if self.has_users():
            if os.path.exists(path):
                os.remove(path)
            return None
        with self._lock:
            try:
                with open(path) as f:
                    code = f.read().strip()
                if code:
                    return code
            except FileNotFoundError:
                pass
            raw = secrets.token_hex(6).upper()
            code = '-'.join(raw[i:i + 4] for i in range(0, 12, 4))
            _write_private(path, code.encode())
            return code

    def check_setup_code(self, given: str) -> bool:
        code = self.setup_code()
        given = re.sub(r'[\s-]', '', (given or '').upper())
        return bool(code) and hmac.compare_digest(given.encode(), code.replace('-', '').encode())

    def first_user(self, name: str, password: str) -> User:
        """Create the first account. Refused once any account exists (setup can't be replayed)."""
        with self._lock:
            if self._load():
                raise AuthError('Setup is already done.')
        user = self.add(name, password, 'admin')
        self.setup_code()  # deletes the code file
        return user


class Throttle:
    """Slows down password guessing: after 5 failures from one address (or on one account), each further try
    waits longer (30 s doubling to 15 min). In memory: a restart clears it, which is fine for a LAN admin."""

    FREE = 5

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._fails: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()

    def wait_seconds(self, *keys: str) -> int:
        now = self._clock()
        with self._lock:
            waits = [until - now for n, until in (self._fails.get(k, (0, 0.0)) for k in keys) if n >= self.FREE]
        return max([0] + [int(w) + 1 for w in waits if w > 0])

    def failed(self, *keys: str) -> None:
        now = self._clock()
        with self._lock:
            for k in keys:
                n = self._fails.get(k, (0, 0.0))[0] + 1
                delay = min(900, 30 * 2 ** (n - self.FREE)) if n >= self.FREE else 0
                self._fails[k] = (n, now + delay)
            if len(self._fails) > 10000:  # don't grow forever under a scan
                self._fails.clear()

    def succeeded(self, *keys: str) -> None:
        with self._lock:
            for k in keys:
                self._fails.pop(k, None)
