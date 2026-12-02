/* I-Mage share decryption, format v1 (must match app/i_mage/sharecrypto.py). Browser and Node (tests).
   Everything runs locally with WebCrypto; the key comes from the URL fragment and never leaves the device. */
(function (root) {
  'use strict';
  var subtle = (root.crypto || globalThis.crypto).subtle;
  var te = new TextEncoder();
  var EMPTY = new Uint8Array(0);

  function unb64u(s) {
    s = s.replace(/-/g, '+').replace(/_/g, '/');
    while (s.length % 4) s += '=';
    var bin = atob(s), out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }
  function concat(a, b) { var out = new Uint8Array(a.length + b.length); out.set(a, 0); out.set(b, a.length); return out; }
  function hex(buf) {
    var b = new Uint8Array(buf), s = '';
    for (var i = 0; i < b.length; i++) s += (b[i] < 16 ? '0' : '') + b[i].toString(16);
    return s;
  }
  async function hkdf(ikm, salt, info) {
    var key = await subtle.importKey('raw', ikm, 'HKDF', false, ['deriveBits']);
    return new Uint8Array(await subtle.deriveBits({ name: 'HKDF', hash: 'SHA-256', salt: salt, info: te.encode(info) }, key, 256));
  }
  async function aesDecrypt(rawKey, blob, aad) {
    var key = rawKey instanceof Uint8Array ? await subtle.importKey('raw', rawKey, 'AES-GCM', false, ['decrypt']) : rawKey;
    blob = new Uint8Array(blob);
    return subtle.decrypt({ name: 'AES-GCM', iv: blob.slice(0, 12), additionalData: te.encode(aad) }, key, blob.slice(12));
  }

  async function kek(meta, link, password) {
    var salt = unb64u(meta.salt);
    if (meta.kdf === 'pbkdf2') {
      var h = new Uint8Array(await subtle.digest('SHA-256', link));
      var pw = await subtle.importKey('raw', te.encode(String(password).normalize('NFC')), 'PBKDF2', false, ['deriveBits']);
      return new Uint8Array(await subtle.deriveBits({ name: 'PBKDF2', hash: 'SHA-256', salt: concat(salt, h), iterations: meta.iter }, pw, 256));
    }
    if (meta.kdf === 'hkdf') return hkdf(link, salt, 'i-mage share v1 kek');
    throw new Error('unknown key format ' + meta.kdf);
  }

  /* meta.json + link (+ password) -> object keys. Throws on a wrong link or password. */
  async function unlock(meta, shareId, linkB64, password) {
    if (meta.v !== 1) throw new Error('unsupported share version ' + meta.v);
    var link = unb64u(linkB64);
    var content = new Uint8Array(await aesDecrypt(await kek(meta, link, password), unb64u(meta.wrap), 'i-mage wrap v1|' + shareId));
    var enc = await subtle.importKey('raw', await hkdf(content, EMPTY, 'i-mage enc v1'), 'AES-GCM', false, ['decrypt']);
    var name = await subtle.importKey('raw', await hkdf(content, EMPTY, 'i-mage name v1'), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
    return { enc: enc, name: name };
  }
  async function objectName(keys, logical) {
    return hex(await subtle.sign('HMAC', keys.name, te.encode(logical))).slice(0, 32);
  }
  function decrypt(keys, logical, blob) { return aesDecrypt(keys.enc, blob, logical); }

  root.IMageCrypto = { unlock: unlock, objectName: objectName, decrypt: decrypt, unb64u: unb64u };
})(typeof window !== 'undefined' ? window : globalThis);
