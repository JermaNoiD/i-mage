/* I-Mage encrypted share page. Runs after gallery.js and share-crypto.js.
   The link's #k=… is the key: it never leaves this browser. Every image is fetched as ciphertext,
   decrypted here, and shown from a blob: URL in a plain <img>, so HDR gain maps still render. */
(function () {
  'use strict';
  var C = window.IMageCrypto, IM = window.IMage;
  var doc = document.documentElement;
  var statusEl = document.querySelector('.share-status');
  var grid = document.querySelector('.grid');
  var shareId = location.pathname.replace(/\/index\.html$/, '').split('/').filter(Boolean).pop();

  function frag() { return new URLSearchParams(location.hash.slice(1)); }
  function status(text) { statusEl.textContent = text; statusEl.hidden = !text; }
  function fail(text) { IM.introDone(); status(text); }
  function dpr() { return window.devicePixelRatio || 1; }

  async function fetchBuffer(path, opts) {
    var r = await fetch(path, opts || {});
    if (!r.ok) { var e = new Error('HTTP ' + r.status); e.status = r.status; throw e; }
    return r.arrayBuffer();
  }

  async function main() {
    var link = frag().get('k');
    if (!link) return fail('This link is incomplete. Please use the full link you were sent, including everything after the “#”.');
    var meta;
    try {
      meta = JSON.parse(new TextDecoder().decode(await fetchBuffer('meta.json', { cache: 'no-store' })));
    } catch (e) {
      return fail(e.status === 404 || e.status === 403 ? 'This gallery has expired or was removed.' : 'This gallery could not be loaded. Please try again later.');
    }
    if (meta.exp && Date.parse(meta.exp) <= Date.now()) return fail('This gallery has expired.');
    var keys;
    if (meta.kdf === 'pbkdf2') {
      IM.introDone();
      keys = await askPassword(meta, link);
    } else {
      try { keys = await C.unlock(meta, shareId, link); } catch (e) {
        return fail('This link doesn’t open this gallery. Please check you copied all of it.');
      }
    }
    var index;
    try {
      index = JSON.parse(new TextDecoder().decode(await C.decrypt(keys, 'index', await fetchBuffer('index.bin', { cache: 'no-store' }))));
    } catch (e) {
      return fail('This gallery could not be opened (it may have just been updated). Please reload.');
    }
    show(index, keys);
  }

  function askPassword(meta, link) {
    var form = document.querySelector('.share-lock'), input = form.querySelector('input'), err = form.querySelector('.share-lock-error');
    var button = form.querySelector('button');
    form.hidden = false;
    status('');
    input.focus();
    return new Promise(function (resolve) {
      form.addEventListener('submit', async function (e) {
        e.preventDefault();
        button.disabled = true; err.hidden = true;
        button.textContent = 'Opening…';
        try {
          var keys = await C.unlock(meta, shareId, link, input.value);
          form.hidden = true;
          resolve(keys);
        } catch (x) {
          err.textContent = 'That password didn’t open this gallery.';
          err.hidden = false;
          input.select();
        }
        button.disabled = false; button.textContent = 'Open';
      });
    });
  }

  function show(index, keys) {
    var photos = index.photos;
    document.title = index.title + ' · ' + index.site;
    var head = document.querySelector('.share-head');
    head.querySelector('.gallery-title').textContent = index.title;
    var desc = head.querySelector('.share-desc');
    if (index.description) { desc.textContent = index.description; desc.hidden = false; }
    var bits = [photos.length + ' photo' + (photos.length === 1 ? '' : 's')];
    if (index.expires) bits.push('available until ' + new Date(index.expires).toLocaleDateString(undefined, { day: 'numeric', month: 'long', year: 'numeric' }));
    if (index.downloads) bits.push('originals can be downloaded from the photo viewer');
    head.querySelector('.share-meta').textContent = bits.join(' · ');
    head.hidden = false;
    status(photos.length ? '' : 'This gallery is empty.');

    /* decrypting loader: one in-flight request per object, blob: URLs revoked when no longer shown */
    var inflight = {};
    function objectUrl(logical) {
      if (!inflight[logical]) {
        inflight[logical] = C.objectName(keys, logical).then(function (name) {
          return fetchBuffer('o/' + name + '.bin');
        }).then(function (buf) {
          return C.decrypt(keys, logical, buf);
        }).then(function (plain) {
          return URL.createObjectURL(new Blob([plain], { type: 'image/jpeg' }));
        }).finally(function () { delete inflight[logical]; });
      }
      return inflight[logical];
    }
    var fitCache = [];  // [{logical, url}], most recent last
    var viewerImg = document.querySelector('.v-img');
    function fit(p, need) {
      var logical = 'w/' + p.ck + '/' + IM.pickWidth(p, need);
      for (var i = 0; i < fitCache.length; i++) if (fitCache[i].logical === logical) return Promise.resolve(fitCache[i].url);
      return objectUrl(logical).then(function (url) {
        fitCache.push({ logical: logical, url: url });
        while (fitCache.length > 6) {  // keep current + neighbours
          var old = fitCache.shift();
          if (old.url === viewerImg.src) { fitCache.push(old); if (fitCache.length > 12) break; continue; }
          URL.revokeObjectURL(old.url);
        }
        return url;
      });
    }

    /* grid: same markup as public galleries; images decrypted when they come near the screen */
    var frag0 = document.createDocumentFragment();
    photos.forEach(function (p, i) {
      var a = document.createElement('a');
      a.className = 'tile'; a.id = 't-' + p.id; a.href = '#'; a.dataset.index = i;
      a.style.setProperty('--ar', (p.w / p.h).toFixed(4));
      var img = document.createElement('img');
      img.width = p.w; img.height = p.h; img.alt = p.t || p.c || ''; img.decoding = 'async';
      a.appendChild(img);
      frag0.appendChild(a);
    });
    grid.appendChild(frag0);
    var tiles = grid.querySelectorAll('.tile');
    var loadedWidth = new Map();
    function loadTile(tile) {
      var p = photos[+tile.dataset.index];
      var need = Math.ceil(tile.getBoundingClientRect().width * dpr());
      var w = IM.pickWidth(p, need);
      if ((loadedWidth.get(tile) || 0) >= w) return Promise.resolve();
      loadedWidth.set(tile, w);
      return objectUrl('w/' + p.ck + '/' + w).then(function (url) {
        var img = tile.querySelector('img'), old = img.getAttribute('src');
        img.src = url;
        if (old) img.addEventListener('load', function () { URL.revokeObjectURL(old); }, { once: true });
        return IM.imageReady(img);
      }, function () { loadedWidth.delete(tile); });
    }
    var visible = new Set();
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (e.isIntersecting) { visible.add(e.target); loadTile(e.target); } else visible.delete(e.target);
      });
    }, { rootMargin: '600px 0px' });
    tiles.forEach(function (t) { io.observe(t); });
    if ('ResizeObserver' in window) {
      new ResizeObserver(function () { visible.forEach(loadTile); }).observe(grid);
    }
    var first = Array.prototype.slice.call(tiles, 0, 6).map(loadTile);
    IM.intro(Promise.all(first));

    IM.Viewer(photos, {
      loader: {
        fit: fit,
        preload: function (p, need) { fit(p, need).catch(function () {}); },
        tile: function (p, l, c, r) { return objectUrl('t/' + p.ck + '/' + l + '/' + c + '_' + r); },
        release: function (url) { if (url.indexOf('blob:') === 0) URL.revokeObjectURL(url); },
      },
      hash: {
        get: function () { return frag().get('p') || ''; },
        make: function (id) {
          var f = frag();
          if (id) f.set('p', id); else f.delete('p');
          return '#' + f.toString();
        },
      },
      download: index.downloads ? function (p, progress) { return downloadOriginal(p, keys, progress); } : null,
    });
  }

  async function downloadOriginal(p, keys, progress) {
    var parts = [];
    for (var i = 0; i < p.o.c; i++) {
      var logical = 'o/' + p.o.k + '/' + i;
      var buf = await fetchBuffer('o/' + await C.objectName(keys, logical) + '.bin');
      parts.push(await C.decrypt(keys, logical, buf));
      progress((i + 1) / p.o.c);
    }
    var blob = new Blob(parts, { type: p.o.m || 'application/octet-stream' });
    if (blob.size !== p.o.s) throw new Error('size mismatch');
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url; a.download = p.o.n; a.rel = 'noopener';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 60000);
  }

  if (!window.crypto || !window.crypto.subtle) {
    fail('This private gallery needs a secure (https) connection to decrypt.');
    return;
  }
  doc.classList.remove('viewing');
  status('Opening…');
  main().catch(function () { fail('Something went wrong opening this gallery. Please reload.'); });
})();
