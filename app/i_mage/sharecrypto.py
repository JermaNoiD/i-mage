"""Share encryption, format v1. The browser side (site/static/share-crypto.js) must match this exactly.

Secrets
  L  link secret, 32 random bytes, base64url in the URL fragment (#k=…). Browsers never send fragments
     to the server, so the bucket, proxy and logs never see it.
  K  content key, 32 random bytes. Never leaves the admin except wrapped.

Unlocking (meta.json, public)
  kdf=hkdf:    KEK = HKDF-SHA256(ikm=L, salt=salt, info="i-mage share v1 kek")
  kdf=pbkdf2:  KEK = PBKDF2-SHA256(password (NFC, UTF-8), salt = salt || SHA256(L), iterations)
               (password AND link are both needed; the link alone can't be brute-forced into the
               password and vice versa)
  wrap = IV(12) || AES-256-GCM(KEK, IV, K, aad="i-mage wrap v1|<share id>")

Objects
  Kenc  = HKDF-SHA256(K, salt="", info="i-mage enc v1")    AES-256-GCM key
  Kname = HKDF-SHA256(K, salt="", info="i-mage name v1")   HMAC-SHA256 key
  object name = hex(HMAC(Kname, logical))[:32]   (opaque: names reveal nothing about content)
  object      = IV(12) || AES-256-GCM(Kenc, IV, plaintext, aad=logical)
                The AAD binds each ciphertext to its logical name, so objects can't be swapped.
  logical names: "index" (stored as index.bin), "w/<ck>/<width>", "t/<ck>/<level>/<col>_<row>",
                 "o/<content key>/<chunk>"
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import unicodedata

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

VERSION = 1
PBKDF2_ITERATIONS = 600_000  # OWASP 2023 guidance for PBKDF2-SHA256
OVERHEAD = 12 + 16  # IV + GCM tag


class ShareCryptoError(ValueError):
    pass


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def _hkdf(ikm: bytes, salt: bytes, info: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info.encode()).derive(ikm)


def kek_from_link(link: bytes, salt: bytes) -> bytes:
    return _hkdf(link, salt, 'i-mage share v1 kek')


def kek_from_password(link: bytes, password: str, salt: bytes, iterations: int) -> bytes:
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt + hashlib.sha256(link).digest(),
                     iterations=iterations)
    return kdf.derive(unicodedata.normalize('NFC', password).encode('utf-8'))


def _wrap_aad(share_id: str) -> bytes:
    return f'i-mage wrap v1|{share_id}'.encode()


def make_meta(share_id: str, link: bytes, content: bytes, password: str | None = None,
              iterations: int = PBKDF2_ITERATIONS, expires: str | None = None) -> dict:
    """The public meta.json: how to turn the link (and password) into the content key."""
    salt = os.urandom(16)
    if password:
        kdf, kek = 'pbkdf2', kek_from_password(link, password, salt, iterations)
    else:
        kdf, kek = 'hkdf', kek_from_link(link, salt)
    iv = os.urandom(12)
    wrap = iv + AESGCM(kek).encrypt(iv, content, _wrap_aad(share_id))
    meta = {'v': VERSION, 'kdf': kdf, 'salt': b64u(salt), 'wrap': b64u(wrap), 'exp': expires}
    if password:
        meta['iter'] = iterations
    return meta


def unwrap(meta: dict, share_id: str, link: bytes, password: str | None = None) -> bytes:
    salt = unb64u(meta['salt'])
    if meta['kdf'] == 'pbkdf2':
        if not password:
            raise ShareCryptoError('password required')
        kek = kek_from_password(link, password, salt, int(meta['iter']))
    else:
        kek = kek_from_link(link, salt)
    blob = unb64u(meta['wrap'])
    try:
        return AESGCM(kek).decrypt(blob[:12], blob[12:], _wrap_aad(share_id))
    except InvalidTag as e:
        raise ShareCryptoError('wrong link or password') from e


class ShareKeys:
    def __init__(self, content: bytes):
        if len(content) != 32:
            raise ShareCryptoError('content key must be 32 bytes')
        self._aead = AESGCM(_hkdf(content, b'', 'i-mage enc v1'))
        self._name_key = _hkdf(content, b'', 'i-mage name v1')
        self._iv_key = _hkdf(content, b'', 'i-mage iv v1')

    def name(self, logical: str) -> str:
        return hmac.new(self._name_key, logical.encode(), hashlib.sha256).hexdigest()[:32]

    def encrypt(self, logical: str, data: bytes) -> bytes:
        # Synthetic IV: derived from the object's name AND its content, so the same content always encrypts
        # to the same bytes (publish skips it: nothing changed) while different content - or the same
        # content under another name - never shares a nonce. Readers just take the IV from the blob.
        iv = hmac.new(self._iv_key, logical.encode() + b'\0' + hashlib.sha256(data).digest(), hashlib.sha256).digest()[:12]
        return iv + self._aead.encrypt(iv, data, logical.encode())

    def decrypt(self, logical: str, blob: bytes) -> bytes:
        try:
            return self._aead.decrypt(blob[:12], blob[12:], logical.encode())
        except InvalidTag as e:
            raise ShareCryptoError(f'object {logical!r} is damaged or belongs elsewhere') from e
