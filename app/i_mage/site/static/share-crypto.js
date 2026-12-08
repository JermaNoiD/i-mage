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

/* Streaming zip writer for "Download as zip" (stored entries: photos don't compress). Each piece is handed to
   `write(Uint8Array) -> Promise` as soon as it exists, so a share of any size goes straight to disk without
   being held in memory. Sizes come after the data (data descriptors); ZIP64 is used only past 4 GB / 65535
   files, so small zips stay readable by every unzip tool. */
(function (root) {
  'use strict';
  var TABLE = (function () {
    var t = new Uint32Array(256);
    for (var n = 0; n < 256; n++) {
      var c = n;
      for (var k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1;
      t[n] = c >>> 0;
    }
    return t;
  })();
  function crc32(crc, u8) {
    crc = ~crc >>> 0;
    for (var i = 0; i < u8.length; i++) crc = TABLE[(crc ^ u8[i]) & 0xFF] ^ (crc >>> 8);
    return ~crc >>> 0;
  }
  var MAX32 = 0xFFFFFFFF, te = new TextEncoder();
  function u64(dv, at, n) { dv.setUint32(at, n % 0x100000000, true); dv.setUint32(at + 4, Math.floor(n / 0x100000000), true); }
  function dosTime(d) {
    return { time: (d.getHours() << 11) | (d.getMinutes() << 5) | (d.getSeconds() >> 1),
             date: ((Math.max(1980, d.getFullYear()) - 1980) << 9) | ((d.getMonth() + 1) << 5) | d.getDate() };
  }

  function Writer(write) {
    this.write = write; this.offset = 0; this.entries = []; this.cur = null; this.when = dosTime(new Date());
  }
  Writer.prototype._out = function (u8) { this.offset += u8.length; return this.write(u8); };
  Writer.prototype.begin = function (name) {
    var nb = te.encode(name), h = new Uint8Array(30 + nb.length), dv = new DataView(h.buffer);
    dv.setUint32(0, 0x04034b50, true); dv.setUint16(4, 20, true); dv.setUint16(6, 0x0808, true);  // descriptor + UTF-8
    dv.setUint16(8, 0, true); dv.setUint16(10, this.when.time, true); dv.setUint16(12, this.when.date, true);
    dv.setUint16(26, nb.length, true); h.set(nb, 30);  // crc and sizes follow in the data descriptor
    this.cur = { name: nb, offset: this.offset, crc: 0, size: 0 };
    return this._out(h);
  };
  Writer.prototype.data = function (u8) {
    this.cur.crc = crc32(this.cur.crc, u8);
    this.cur.size += u8.length;
    return this._out(u8);
  };
  Writer.prototype.end = function () {
    var e = this.cur;
    if (e.size >= MAX32) throw new Error('a single file over 4 GB is not supported');
    var d = new Uint8Array(16), dv = new DataView(d.buffer);
    dv.setUint32(0, 0x08074b50, true); dv.setUint32(4, e.crc, true); dv.setUint32(8, e.size, true); dv.setUint32(12, e.size, true);
    this.entries.push(e); this.cur = null;
    return this._out(d);
  };
  Writer.prototype.finish = async function () {
    var start = this.offset, self = this;
    for (var i = 0; i < this.entries.length; i++) {
      var e = this.entries[i], big = e.offset >= MAX32;
      var c = new Uint8Array(46 + e.name.length + (big ? 12 : 0)), dv = new DataView(c.buffer);
      dv.setUint32(0, 0x02014b50, true); dv.setUint16(4, 45, true); dv.setUint16(6, big ? 45 : 20, true);
      dv.setUint16(8, 0x0808, true); dv.setUint16(10, 0, true);
      dv.setUint16(12, this.when.time, true); dv.setUint16(14, this.when.date, true);
      dv.setUint32(16, e.crc, true); dv.setUint32(20, e.size, true); dv.setUint32(24, e.size, true);
      dv.setUint16(28, e.name.length, true); dv.setUint16(30, big ? 12 : 0, true);
      dv.setUint32(42, big ? MAX32 : e.offset, true);
      c.set(e.name, 46);
      if (big) { dv.setUint16(46 + e.name.length, 1, true); dv.setUint16(48 + e.name.length, 8, true); u64(dv, 50 + e.name.length, e.offset); }
      await this._out(c);
    }
    var size = this.offset - start, n = this.entries.length;
    if (start >= MAX32 || size >= MAX32 || n >= 0xFFFF) {  // ZIP64 end records
      var z = new Uint8Array(56 + 20), zv = new DataView(z.buffer), zat = this.offset;
      zv.setUint32(0, 0x06064b50, true); u64(zv, 4, 44); zv.setUint16(12, 45, true); zv.setUint16(14, 45, true);
      u64(zv, 24, n); u64(zv, 32, n); u64(zv, 40, size); u64(zv, 48, start);
      zv.setUint32(56, 0x07064b50, true); u64(zv, 64, zat); zv.setUint32(72, 1, true);
      await this._out(z);
    }
    var t = new Uint8Array(22), tv = new DataView(t.buffer);
    tv.setUint32(0, 0x06054b50, true);
    tv.setUint16(8, Math.min(n, 0xFFFF), true); tv.setUint16(10, Math.min(n, 0xFFFF), true);
    tv.setUint32(12, Math.min(size, MAX32), true); tv.setUint32(16, Math.min(start, MAX32), true);
    return self._out(t);
  };
  root.IMageZip = { Writer: Writer, crc32: crc32 };
})(typeof window !== 'undefined' ? window : globalThis);
