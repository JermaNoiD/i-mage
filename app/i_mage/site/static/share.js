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
    if (index.downloads) bits.push('originals can be downloaded');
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
    if (index.downloads && photos.length) downloads(index, photos, keys, tiles);
  }

  /* ----- downloads: everything or a selection, as one zip written straight to disk ----- */

  function fmtSize(n) {
    var u = ['B', 'KB', 'MB', 'GB', 'TB'], i = Math.min(u.length - 1, Math.floor(Math.log(Math.max(n, 1)) / Math.log(1000)));
    return (n / Math.pow(1000, i)).toFixed(i >= 2 ? 1 : 0) + ' ' + u[i];
  }
  function total(list) { return list.reduce(function (n, p) { return n + p.o.s; }, 0); }
  function zipName(title) {
    var s = String(title || 'photos').normalize('NFKD').replace(/[\u0300-\u036f]/g, '').replace(/[^\w\- ]+/g, '').replace(/\s+/g, ' ').trim();
    return (s || 'photos') + '.zip';
  }

  function downloads(index, photos, keys, tiles) {
    var tools = document.querySelector('.share-tools'), bar = document.querySelector('.share-selbar');
    var prog = document.querySelector('.share-progress'), progText = prog.querySelector('.share-progress-text');
    var progBar = prog.querySelector('progress'), all = tools.querySelector('[data-zip-all]');
    var picked = new Set(), busy = null;
    var allLabel = 'Download all (' + fmtSize(total(photos)) + ')';
    all.querySelector('.share-btn-label').textContent = allLabel;
    all.title = allLabel; all.setAttribute('aria-label', allLabel);
    tools.hidden = false;

    function selecting(on) {
      grid.classList.toggle('selecting', on);
      bar.hidden = !on;
      tools.hidden = on || !!busy;
      if (!on) { picked.clear(); tiles.forEach(function (t) { t.classList.remove('picked'); }); }
      update();
    }
    function update() {
      var list = chosen();
      bar.querySelector('.share-selcount').textContent = list.length
        ? list.length + ' selected · ' + fmtSize(total(list)) : 'Tap photos to select them';
      bar.querySelector('[data-sel-zip]').disabled = !list.length || !!busy;
      bar.querySelector('[data-sel-all]').textContent = picked.size === photos.length ? 'Select none' : 'Select all';
    }
    function chosen() { return photos.filter(function (p, i) { return picked.has(i); }); }
    // While selecting, a tap picks a photo instead of opening the viewer (capture: runs before the viewer's).
    grid.addEventListener('click', function (e) {
      if (!grid.classList.contains('selecting')) return;
      var t = e.target.closest('.tile');
      if (!t) return;
      e.preventDefault(); e.stopPropagation();
      var i = +t.dataset.index;
      if (picked.has(i)) picked.delete(i); else picked.add(i);
      t.classList.toggle('picked', picked.has(i));
      update();
    }, true);
    tools.querySelector('[data-select]').addEventListener('click', function () { selecting(true); });
    bar.querySelector('[data-sel-done]').addEventListener('click', function () { selecting(false); });
    bar.querySelector('[data-sel-all]').addEventListener('click', function () {
      var none = picked.size === photos.length;
      tiles.forEach(function (t, i) { if (none) picked.delete(i); else picked.add(i); t.classList.toggle('picked', !none); });
      update();
    });
    bar.querySelector('[data-sel-zip]').addEventListener('click', function () { run(chosen()); });
    all.addEventListener('click', function () { run(photos); });
    prog.querySelector('[data-zip-cancel]').addEventListener('click', function () { if (busy) busy.cancelled = true; });

    async function run(list) {
      if (busy || !list.length) return;
      var job = busy = { cancelled: false };
      tools.hidden = true; update();
      try {
        if (PHONE_SHARE) await shareInBatches(list, job);
        else if (window.showSaveFilePicker) await zipToDisk(list, job);
        else await zipToBlob(list, job);
      } catch (e) {
        if (e && e.name === 'AbortError') { progText.textContent = ''; }
        else progText.textContent = job.cancelled ? 'Download cancelled.' : 'The download stopped: ' + (e && e.message || 'please try again') + '.';
        if (progText.textContent) { prog.hidden = false; progBar.hidden = true; }
      } finally {
        busy = null;
        prog.querySelector('[data-zip-cancel]').hidden = true;
        tools.hidden = grid.classList.contains('selecting');
        update();
        setTimeout(function () { if (!busy) prog.hidden = true; }, 8000);
      }
    }
    function showProgress(text, frac) {
      prog.hidden = false; progBar.hidden = false;
      prog.querySelector('[data-zip-cancel]').hidden = false;
      progText.textContent = text; progBar.value = frac;
    }

    // Writes every photo of `list` into a zip through `write(Uint8Array) -> Promise`, decrypting chunk by chunk.
    async function writeZip(list, job, write) {
      var zip = new window.IMageZip.Writer(write);
      var size = total(list), done = 0, used = {};
      for (var i = 0; i < list.length; i++) {
        var p = list[i], name = p.o.n, n = 2;
        while (used[name.toLowerCase()]) name = p.o.n.replace(/(\.[^.]*)?$/, ' (' + (n++) + ')$1');
        used[name.toLowerCase()] = 1;
        await zip.begin(name);
        for (var c = 0; c < p.o.c; c++) {
          if (job.cancelled) throw new Error('cancelled');
          var logical = 'o/' + p.o.k + '/' + c;
          var plain = await C.decrypt(keys, logical, await fetchBuffer('o/' + await C.objectName(keys, logical) + '.bin'));
          await zip.data(new Uint8Array(plain));
          done += plain.byteLength;
          showProgress('Downloading ' + (i + 1) + ' of ' + list.length + ' · ' + fmtSize(done) + ' of ' + fmtSize(size), done / size);
        }
        if (zip.cur.size !== p.o.s) throw new Error(p.o.n + ' came out the wrong size');
        await zip.end();
      }
      await zip.finish();
      return size;
    }
    function saved(list, size) {
      showProgress('Saved ' + list.length + ' photo' + (list.length === 1 ? '' : 's') + ' (' + fmtSize(size) + ') as one zip.', 1);
    }

    // Chrome and Edge: pick where to save, then stream the zip into that file (no size limit, little memory).
    async function zipToDisk(list, job) {
      var handle = await window.showSaveFilePicker({ suggestedName: zipName(index.title),
        types: [{ description: 'Zip archive', accept: { 'application/zip': ['.zip'] } }] });
      var out = await handle.createWritable();
      try {
        saved(list, await writeZip(list, job, function (u8) { return out.write(u8); }));
        await out.close();
      } catch (e) {
        await out.abort().catch(function () {});
        throw e;
      }
    }

    // Brave, Safari, Firefox, phones (no save-file picker): build the zip as a Blob, then download it as one
    // file. Pieces are folded into Blobs every 64 MB so the browser can move them out of page memory
    // (Chromium-based browsers keep big blobs on disk).
    async function zipToBlob(list, job) {
      var blobs = [], pending = [], pendingSize = 0;
      var size = await writeZip(list, job, function (u8) {
        pending.push(u8); pendingSize += u8.length;
        if (pendingSize >= 64 * 1024 * 1024) { blobs.push(new Blob(pending)); pending = []; pendingSize = 0; }
        return Promise.resolve();
      });
      blobs.push(new Blob(pending));
      var url = URL.createObjectURL(new Blob(blobs, { type: 'application/zip' }));
      var a = document.createElement('a');
      a.href = url; a.download = zipName(index.title); a.rel = 'noopener';
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 10 * 60 * 1000);  // big zips take a while to save
      saved(list, size);
    }

    // Phones: hand the photos themselves to the share sheet (Save Images to Photos, Save to Files, AirDrop…),
    // a batch at a time so a phone never holds more than ~300 MB of decrypted photos.
    async function shareInBatches(list, job) {
      var batches = [], cur = [], curSize = 0;
      list.forEach(function (p) {
        if (cur.length && (cur.length >= 20 || curSize + p.o.s > 300e6)) { batches.push(cur); cur = []; curSize = 0; }
        cur.push(p); curSize += p.o.s;
      });
      if (cur.length) batches.push(cur);
      var done = 0;
      for (var b = 0; b < batches.length; b++) {
        var files = [];
        for (var i = 0; i < batches[b].length; i++) {
          if (job.cancelled) throw new Error('cancelled');
          var p = batches[b][i];
          showProgress('Preparing ' + (done + i + 1) + ' of ' + list.length, (done + i) / list.length);
          files.push(await originalFile(p, keys, function () {}));
        }
        done += files.length;
        prog.hidden = true;
        var what = files.length + ' photo' + (files.length === 1 ? '' : 's');
        await shareFiles(files, batches.length > 1
          ? what + ' ready (' + (b + 1) + ' of ' + batches.length + '). Save them, then the next ones follow.'
          : what + ' ready to save.');
      }
      showProgress('Done: ' + list.length + ' photo' + (list.length === 1 ? '' : 's') + '.', 1);
    }
  }

  /* ----- phones: the share sheet instead of a plain download ----- */

  var PHONE_SHARE = (function () {
    try {
      return !!(navigator.share && navigator.canShare && window.matchMedia('(pointer: coarse)').matches &&
        navigator.canShare({ files: [new File([new Uint8Array(1)], 'x.jpg', { type: 'image/jpeg' })] }));
    } catch (e) { return false; }
  })();

  // Opens the share sheet for `files`. iOS only allows that right after a tap; when decrypting took longer
  // than that, a "ready" card with a Save button supplies a fresh tap. Resolves when shared or cancelled.
  async function shareFiles(files, text) {
    try { await navigator.share({ files: files }); return; } catch (e) {
      if (e.name === 'AbortError') return;  // they closed the share sheet
      if (e.name !== 'NotAllowedError') throw e;
    }
    var sheet = document.querySelector('.share-save');
    sheet.querySelector('.share-save-text').textContent = text;
    sheet.hidden = false;
    return new Promise(function (resolve, reject) {
      var go = sheet.querySelector('[data-save-go]'), cancel = sheet.querySelector('[data-save-cancel]');
      function finish() { sheet.hidden = true; go.onclick = cancel.onclick = null; }
      go.onclick = function () {
        navigator.share({ files: files }).then(function () { finish(); resolve(); }, function (e) {
          if (e.name === 'AbortError') { finish(); resolve(); } else { finish(); reject(e); }
        });
      };
      cancel.onclick = function () { finish(); resolve(); };
    });
  }

  async function originalFile(p, keys, progress) {
    var parts = [];
    for (var i = 0; i < p.o.c; i++) {
      var logical = 'o/' + p.o.k + '/' + i;
      var buf = await fetchBuffer('o/' + await C.objectName(keys, logical) + '.bin');
      parts.push(await C.decrypt(keys, logical, buf));
      progress((i + 1) / p.o.c);
    }
    var file = new File(parts, p.o.n, { type: p.o.m || 'image/jpeg' });
    if (file.size !== p.o.s) throw new Error('size mismatch');
    return file;
  }

  async function downloadOriginal(p, keys, progress) {
    var blob = await originalFile(p, keys, progress);
    if (PHONE_SHARE) return shareFiles([blob], 'Your photo is ready to save.');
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
