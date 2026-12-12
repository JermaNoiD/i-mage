/* I-Mage gallery: loading screen, responsive image sizes, and the photo viewer with deep zoom.
   Every photo pixel is drawn by an <img> (never a canvas), because browsers only render HDR gain maps in
   images. Zoomed views overlay Deep Zoom tiles, which are gain-map JPEGs too.
   Image URLs come from a loader, so encrypted shares (share.js) can hand in decrypted blob: URLs. */
(function () {
  'use strict';
  var doc = document.documentElement;

  /* ----- loading screen: fade out after the hold time AND once `ready` settles (max 5 s) ----- */
  function intro(ready) {
    var el = document.getElementById('intro');
    if (!el || doc.classList.contains('no-intro') || doc.classList.contains('intro-out')) return;
    var hold = Math.max(0, parseFloat(el.getAttribute('data-hold')) || 0) * 1000;
    var start = performance.now();
    if (!ready) {
      var imgs = Array.prototype.slice.call(document.querySelectorAll('.tile img, .gallery-cover img'), 0, 6);
      ready = Promise.all(imgs.map(imageReady));
    }
    var cap = new Promise(function (res) { setTimeout(res, 5000); });
    Promise.race([Promise.resolve(ready).catch(function () {}), cap]).then(function () {
      setTimeout(introDone, Math.max(0, hold - (performance.now() - start)));
    });
  }
  function introDone() {
    var el = document.getElementById('intro');
    doc.classList.add('intro-out');
    try { sessionStorage.setItem('i-mage-intro', '1'); } catch (e) { /* ignore */ }
    if (el) setTimeout(function () { el.remove(); }, 1500);
  }
  function imageReady(img) {
    if (img.complete && img.getAttribute('src')) return Promise.resolve();
    return new Promise(function (res) { img.addEventListener('load', res, { once: true }); img.addEventListener('error', res, { once: true }); });
  }

  /* ----- grid: tell the browser each tile's real width so srcset picks a sharp size ----- */
  function sizes() {
    if (!('ResizeObserver' in window)) return;
    var ro = new ResizeObserver(function (entries) {
      entries.forEach(function (e) {
        var w = Math.ceil(e.contentRect.width);
        var img = e.target.querySelector('img[srcset]');
        if (img && w > 0 && img.getAttribute('sizes') !== w + 'px') img.setAttribute('sizes', w + 'px');
      });
    });
    document.querySelectorAll('.tile, .gallery-cover').forEach(function (t) { ro.observe(t); });
  }

  /* Smallest rendition with at least `need` pixels across (else the largest). */
  function pickWidth(p, need) {
    for (var i = 0; i < p.ws.length; i++) if (p.ws[i] >= need) return p.ws[i];
    return p.ws[p.ws.length - 1];
  }

  /* ----- viewer -----
     opts.loader.fit(photo, neededPixels) -> url | Promise<url>    the whole photo
     opts.loader.tile(photo, level, col, row) -> url | Promise<url>
     opts.loader.release(url)          optional: a tile left the screen
     opts.loader.preload(photo, need)  optional
     opts.hash.get() -> photo id | ''      opts.hash.make(id or '') -> '#…'
     opts.download(photo, progress) -> Promise   optional: shows the download button */
  function Viewer(photos, opts) {
    var root = document.getElementById('viewer');
    var stage = root.querySelector('.v-stage');
    var layer = root.querySelector('.v-layer');
    var ph = root.querySelector('.v-ph');
    var img = root.querySelector('.v-img');
    var tilesEl = root.querySelector('.v-tiles');
    var panel = root.querySelector('.v-panel');
    var zoomLabel = root.querySelector('.v-zoomlevel');
    var dlBtn = root.querySelector('.v-download');
    var loader = opts.loader, hash = opts.hash;

    var idx = -1, p = null, fit = 1, s = 1, x = 0, y = 0, vw = 0, vh = 0, token = 0;
    var pushed = false, lastFocus = null, tiles = {}, raf = 0, labelTimer = 0, busy = false;

    function dpr() { return window.devicePixelRatio || 1; }
    function maxScale() { return Math.max(1, 1 / fit); }  // up to 1 image pixel per CSS pixel

    function measure() {
      vw = stage.clientWidth; vh = stage.clientHeight;
      fit = Math.min(vw / p.w, vh / p.h);
    }
    function clamp() {
      var w = p.w * fit * s, h = p.h * fit * s;
      x = w <= vw ? (vw - w) / 2 : Math.min(0, Math.max(vw - w, x));
      y = h <= vh ? (vh - h) / 2 : Math.min(0, Math.max(vh - h, y));
    }
    function apply() {
      clamp();
      layer.style.width = (p.w * fit * s) + 'px';
      layer.style.height = (p.h * fit * s) + 'px';
      layer.style.transform = 'translate3d(' + x + 'px,' + y + 'px,0)';
      root.classList.toggle('zoomed', s > 1.001);
      schedule();
    }
    function schedule() {
      if (!raf) raf = requestAnimationFrame(function () { raf = 0; updateTiles(); });
    }
    function flash(text, ms) {
      zoomLabel.textContent = text;
      zoomLabel.classList.add('show');
      clearTimeout(labelTimer);
      labelTimer = setTimeout(function () { zoomLabel.classList.remove('show'); }, ms || 900);
    }
    function showZoom() { flash(Math.round(fit * s * 100) + '%'); }
    function zoomTo(ns, px, py) {
      ns = Math.max(1, Math.min(maxScale(), ns));
      if (px === undefined) { px = vw / 2; py = vh / 2; }
      var ux = (px - x) / s, uy = (py - y) / s;  // the point under the cursor stays put
      x = px - ux * ns; y = py - uy * ns; s = ns;
      apply(); showZoom();
    }

    /* Deep zoom: the smallest tile level with enough pixels for the screen; draw only the visible tiles. */
    function updateTiles() {
      if (!p || !p.tl) return;
      var need = p.w * fit * s * dpr();
      var shown = img.naturalWidth || 0;
      var lv = null;
      for (var i = 0; i < p.tl.lv.length; i++) { lv = p.tl.lv[i]; if (lv[1] >= need) break; }
      if (!lv || lv[1] <= shown * 1.05 || s <= 1.001) { clearTiles(); return; }
      var level = lv[0], lw = lv[1], lh = lv[2], cols = lv[3], rows = lv[4], T = p.tl.s;
      var W = p.w * fit * s, H = p.h * fit * s;
      var c0 = Math.max(0, Math.floor((-x / W) * lw / T)), c1 = Math.min(cols - 1, Math.floor(((vw - x) / W) * lw / T));
      var r0 = Math.max(0, Math.floor((-y / H) * lh / T)), r1 = Math.min(rows - 1, Math.floor(((vh - y) / H) * lh / T));
      var want = {}, pending = 0;
      for (var r = r0; r <= r1; r++) {
        for (var c = c0; c <= c1; c++) {
          var key = level + '/' + c + '_' + r;
          want[key] = 1;
          var t = tiles[key];
          if (!t) t = tiles[key] = makeTile(level, c, r, lw, lh, cols, rows, T);
          if (!t.complete || !t.getAttribute('src')) pending++;
        }
      }
      // Drop tiles that left the screen; drop other levels once this level has fully arrived.
      Object.keys(tiles).forEach(function (k) {
        if (want[k]) return;
        if (+tiles[k].dataset.level === level || pending === 0 || Object.keys(tiles).length > 400) dropTile(k);
      });
    }
    function makeTile(level, c, r, lw, lh, cols, rows, T) {
      var t = document.createElement('img');
      t.alt = ''; t.decoding = 'async'; t.draggable = false;
      var tw = Math.min(T, lw - c * T), th = Math.min(T, lh - r * T);
      t.style.left = (c * T / lw * 100) + '%';
      t.style.top = (r * T / lh * 100) + '%';
      // a hair of overlap hides seams between neighbouring tiles
      t.style.width = 'calc(' + (tw / lw * 100) + '% + ' + (c < cols - 1 ? 1 : 0) + 'px)';
      t.style.height = 'calc(' + (th / lh * 100) + '% + ' + (r < rows - 1 ? 1 : 0) + 'px)';
      t.style.zIndex = level;
      t.dataset.level = level;
      t.onload = schedule;
      var photo = p;
      Promise.resolve(loader.tile(photo, level, c, r)).then(function (u) {
        if (t.isConnected && photo === p) t.src = u; else if (loader.release) loader.release(u);
      }, function () { /* missing tile: the base image stays visible */ });
      tilesEl.appendChild(t);
      return t;
    }
    function dropTile(k) {
      var t = tiles[k];
      delete tiles[k];
      t.remove();
      if (loader.release && t.getAttribute('src')) loader.release(t.src);
    }
    function clearTiles() { Object.keys(tiles).forEach(dropTile); }

    function render(i) {
      idx = (i + photos.length) % photos.length;
      p = photos[idx];
      var mine = ++token;
      clearTiles();
      measure();
      s = 1; x = 0; y = 0;
      var grid = document.querySelector('#t-' + CSS.escape(p.id) + ' img');
      if (grid && grid.getAttribute('src')) ph.src = grid.currentSrc || grid.src; else ph.removeAttribute('src');
      img.removeAttribute('src');
      img.alt = p.t || p.c || '';
      img.onload = schedule;
      Promise.resolve(loader.fit(p, p.w * fit * dpr())).then(function (u) { if (mine === token) img.src = u; }, function () {
        if (mine === token) flash('This photo could not be loaded', 3000);
      });
      apply();
      root.querySelector('.v-count').textContent = (idx + 1) + ' / ' + photos.length;
      root.querySelector('.v-title').textContent = p.t || '';
      root.querySelector('.v-prev').disabled = root.querySelector('.v-next').disabled = photos.length < 2;
      if (dlBtn) dlBtn.hidden = !(opts.download && p.o);
      fillPanel();
      preload(idx + 1); preload(idx - 1);
    }
    function preload(i) {
      var q = photos[(i + photos.length) % photos.length];
      if (!q || q === p || !loader.preload) return;
      loader.preload(q, q.w * Math.min(vw / q.w, vh / q.h) * dpr());
    }
    function fillPanel() {
      panel.textContent = '';
      if (p.t) { var h = document.createElement('h2'); h.textContent = p.t; panel.appendChild(h); }
      if (p.c) { var c = document.createElement('p'); c.textContent = p.c; panel.appendChild(c); }
      if (p.x && p.x.length) {
        var dl = document.createElement('dl');
        p.x.forEach(function (row) {
          var dt = document.createElement('dt'), dd = document.createElement('dd');
          dt.textContent = row[0]; dd.textContent = row[1];
          dl.appendChild(dt); dl.appendChild(dd);
        });
        panel.appendChild(dl);
      }
      var dims = document.createElement('p');
      dims.style.margin = '.7rem 0 0';
      dims.textContent = p.w + ' × ' + p.h + ' · ' + (p.w * p.h / 1e6).toFixed(0) + ' MP' +
        (p.o ? ' · ' + (p.o.s / 1e6).toFixed(1) + ' MB original' : '');
      panel.appendChild(dims);
      if (p.hdr) { var b = document.createElement('span'); b.className = 'hdr'; b.textContent = 'HDR'; panel.appendChild(b); }
    }

    function open(i, push) {
      var wasOpen = !root.hidden;
      if (!wasOpen) {
        lastFocus = document.activeElement;
        root.hidden = false;
        doc.classList.add('viewing');
      }
      render(i);
      var h = hash.make(p.id);
      if (push && !wasOpen) { history.pushState({ iMage: 1 }, '', h); pushed = true; }
      else if (location.hash !== h) history.replaceState(history.state, '', h);
      if (!wasOpen) root.querySelector('.v-close').focus({ preventScroll: true });
    }
    function close(fromHistory) {
      if (root.hidden) return;
      root.hidden = true;
      doc.classList.remove('viewing');
      token++;
      clearTiles();
      img.removeAttribute('src'); ph.removeAttribute('src');
      var tile = p && document.getElementById('t-' + p.id);
      if (!fromHistory) {
        if (pushed) history.back();
        else history.replaceState(null, '', location.pathname + location.search + hash.make(''));
      }
      pushed = false;
      if (tile) { tile.focus({ preventScroll: true }); tile.scrollIntoView({ block: 'nearest' }); }
      else if (lastFocus) lastFocus.focus({ preventScroll: true });
    }
    function step(d) { if (photos.length > 1) open(idx + d, false); }
    function toggleZoom(px, py) {
      if (s > 1.001) { s = 1; apply(); showZoom(); } else zoomTo(maxScale(), px, py);
    }
    function togglePanel() {
      panel.hidden = !panel.hidden;
      root.querySelector('.v-info').setAttribute('aria-pressed', String(!panel.hidden));
    }
    function download() {
      if (busy || !opts.download || !p.o) return;
      busy = true;
      dlBtn.disabled = true;
      flash('Downloading…', 60000);
      opts.download(p, function (frac) { flash('Downloading ' + Math.round(frac * 100) + '%', 60000); }).then(function () {
        flash('Downloaded', 1500);
      }, function () {
        flash('Download failed', 3000);
      }).then(function () { busy = false; dlBtn.disabled = false; });
    }

    /* ----- input ----- */
    // Mouse and pen use pointer events. Touch uses touch events: their list of fingers (e.touches) is what is
    // really on the screen, so a finger whose "up" never arrived can't linger and turn the next one-finger
    // drag into a pinch (which is what made swiping zoom on iPhones).
    var pointers = {}, gesture = null, lastTap = 0, lastTapX = 0, lastTapY = 0, lastClick = 0, touching = false;
    function pts() { return Object.keys(pointers).map(function (k) { return pointers[k]; }); }
    function startPan(cx, cy, moved) { gesture = { type: 'pan', sx: cx, sy: cy, x0: x, y0: y, moved: !!moved }; }
    function startPinch(a, b) {
      gesture = { type: 'pinch', d0: Math.hypot(a.x - b.x, a.y - b.y) || 1, s0: s, moved: true,
                  mx: (a.x + b.x) / 2, my: (a.y + b.y) / 2, x0: x, y0: y };
    }
    function moveGesture(list) {
      var rect = stage.getBoundingClientRect();
      if (gesture.type === 'pan') {
        var dx = list[0].x - gesture.sx, dy = list[0].y - gesture.sy;
        if (Math.abs(dx) + Math.abs(dy) > 6) gesture.moved = true;
        if (s > 1.001 && gesture.moved) {  // zoomed in: drag in any direction pans
          root.classList.add('dragging');
          x = gesture.x0 + dx; y = gesture.y0 + dy; apply();
        } else if (gesture.moved && s <= 1.001) {
          layer.style.transform = 'translate3d(' + (x + dx) + 'px,' + y + 'px,0)';  // swipe preview
        }
      } else if (gesture.type === 'pinch' && list.length >= 2) {
        var a = list[0], b = list[1];
        var d = Math.hypot(a.x - b.x, a.y - b.y);
        var mx = (a.x + b.x) / 2 - rect.left, my = (a.y + b.y) / 2 - rect.top;
        var ns = Math.max(1, Math.min(maxScale(), gesture.s0 * d / gesture.d0));
        var ux = (gesture.mx - rect.left - gesture.x0) / gesture.s0, uy = (gesture.my - rect.top - gesture.y0) / gesture.s0;
        s = ns; x = mx - ux * ns; y = my - uy * ns; apply(); showZoom();
      }
    }
    // The last finger or button is up: a swipe, a pan that ends, a tap or a click.
    function finish(g, cx, cy, kind, cancelled) {
      root.classList.remove('dragging');
      if (!g || g.type !== 'pan') return;
      var rect = stage.getBoundingClientRect();
      var dx = cx - g.sx, dy = cy - g.sy;
      if (s <= 1.001 && g.moved) {
        if (!cancelled && Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy)) step(dx < 0 ? 1 : -1);
        else if (!cancelled && dy > 110 && Math.abs(dy) > Math.abs(dx) && kind !== 'mouse') close(false);
        else apply();
        return;
      }
      if (g.moved || cancelled) return;
      var now = performance.now(), px = cx - rect.left, py = cy - rect.top;
      if (kind === 'mouse') {
        // Mouse: one click zooms in at that point (the cursor says so), the next zooms back out. A double
        // click counts once, so it never zooms in and straight back out.
        if (now - lastClick > 350) toggleZoom(px, py);
        lastClick = now;
      } else if (now - lastTap < 320 && Math.abs(px - lastTapX) < 30 && Math.abs(py - lastTapY) < 30) {
        lastTap = 0; toggleZoom(px, py);  // double tap
      } else {
        lastTap = now; lastTapX = px; lastTapY = py;
        // single tap: show/hide the controls
        setTimeout(function () { if (lastTap === now) root.classList.toggle('chrome-off'); }, 330);
      }
    }

    stage.addEventListener('pointerdown', function (e) {
      if (e.pointerType === 'touch' || e.button !== 0) return;
      stage.setPointerCapture(e.pointerId);
      pointers[e.pointerId] = { x: e.clientX, y: e.clientY };
      var list = pts();
      if (list.length === 1) startPan(e.clientX, e.clientY);
      else if (list.length === 2) startPinch(list[0], list[1]);
    });
    stage.addEventListener('pointermove', function (e) {
      if (!pointers[e.pointerId] || !gesture) return;
      pointers[e.pointerId] = { x: e.clientX, y: e.clientY };
      moveGesture(gesture.type === 'pan' ? [pointers[e.pointerId]] : pts());
    });
    function end(e) {
      if (!pointers[e.pointerId]) return;
      delete pointers[e.pointerId];
      var left = pts();
      if (left.length === 1 && gesture && gesture.type === 'pinch') { startPan(left[0].x, left[0].y, true); return; }
      if (left.length) return;
      var g = gesture;
      gesture = null;
      finish(g, e.clientX, e.clientY, e.pointerType, e.type !== 'pointerup');
    }
    stage.addEventListener('pointerup', end);
    stage.addEventListener('pointercancel', end);

    function fingers(list) { return Array.prototype.map.call(list, function (t) { return { x: t.clientX, y: t.clientY }; }); }
    function touchChange(e) {
      var list = fingers(e.touches);
      touching = list.length > 0;
      if (list.length >= 2) startPinch(list[0], list[1]);
      else if (list.length === 1) {
        if (e.type === 'touchstart') startPan(list[0].x, list[0].y);
        else startPan(list[0].x, list[0].y, true);  // a pinch went down to one finger: carry on panning
      } else {
        var g = gesture, t = e.changedTouches[0];
        gesture = null;
        finish(g, t.clientX, t.clientY, 'touch', e.type === 'touchcancel');
      }
    }
    stage.addEventListener('touchstart', function (e) { e.preventDefault(); touchChange(e); }, { passive: false });
    stage.addEventListener('touchmove', function (e) {
      e.preventDefault();
      if (gesture) moveGesture(fingers(e.touches));
    }, { passive: false });
    stage.addEventListener('touchend', function (e) { e.preventDefault(); touchChange(e); }, { passive: false });
    stage.addEventListener('touchcancel', touchChange);
    // Wheel events: a trackpad pinch (ctrlKey) or a mouse wheel zooms; a two-finger trackpad scroll pans,
    // like a map. Browsers don't say which device sent a scroll, so tell them apart by their shape: a
    // trackpad scrolls in small, often fractional steps and sideways too; a wheel clicks in big, even
    // notches (or whole lines). A run of events counts as one gesture, so one scroll never flips mode.
    var wheelMode = '', wheelAt = 0;
    function wheelKind(e) {
      if (e.ctrlKey) return 'zoom';
      if (e.deltaMode !== 0) return 'mouse';  // lines/pages: a wheel (Firefox)
      if (e.deltaX !== 0) return 'pad';  // sideways: a trackpad (or a tilt wheel, which should pan too)
      var dy = Math.abs(e.deltaY);
      if (e.wheelDeltaY && Math.abs(e.wheelDeltaY) === dy * 3) return 'pad';  // Chrome/Safari on a trackpad
      if (e.wheelDeltaY && Math.abs(e.wheelDeltaY) % 120 === 0) return 'mouse';  // whole notches
      if (dy % 1 !== 0 || dy < 16) return 'pad';
      return 'mouse';
    }
    stage.addEventListener('wheel', function (e) {
      e.preventDefault();
      var now = performance.now(), kind = wheelKind(e);
      if (kind === 'zoom' || wheelMode === 'zoom' || now - wheelAt > 200 || !wheelMode) wheelMode = kind;  // ctrlKey is exact per event
      else if (wheelMode === 'mouse' && kind === 'pad' && e.deltaX !== 0) wheelMode = 'pad';
      wheelAt = now;
      var rect = stage.getBoundingClientRect();
      if (wheelMode === 'pad') {
        if (s <= 1.001) return;  // nothing to pan at fit; pinch or click to zoom
        x -= e.deltaX; y -= e.deltaY; apply();
        return;
      }
      var k = wheelMode === 'zoom' ? 0.01 : 0.0025;
      var delta = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
      zoomTo(s * Math.exp(-delta * k), e.clientX - rect.left, e.clientY - rect.top);
    }, { passive: false });
    var gs0 = 1;  // Safari trackpad pinch
    // iOS also sends these for a two-finger pinch on the screen: the touch code above has that, so skip them.
    stage.addEventListener('gesturestart', function (e) { e.preventDefault(); gs0 = s; });
    stage.addEventListener('gesturechange', function (e) {
      e.preventDefault();
      if (touching) return;
      var rect = stage.getBoundingClientRect();
      zoomTo(gs0 * e.scale, e.clientX - rect.left, e.clientY - rect.top);
    });

    root.querySelector('.v-close').addEventListener('click', function () { close(false); });
    root.querySelector('.v-prev').addEventListener('click', function () { step(-1); });
    root.querySelector('.v-next').addEventListener('click', function () { step(1); });
    root.querySelector('.v-info').addEventListener('click', togglePanel);
    if (dlBtn) dlBtn.addEventListener('click', download);
    document.addEventListener('keydown', function (e) {
      if (root.hidden || e.metaKey || e.ctrlKey || e.altKey) return;
      var pan = 80;
      switch (e.key) {
        case 'Escape': if (!panel.hidden) togglePanel(); else close(false); break;
        case 'ArrowLeft': if (s > 1.001) { x += pan; apply(); } else step(-1); break;
        case 'ArrowRight': if (s > 1.001) { x -= pan; apply(); } else step(1); break;
        case 'ArrowUp': if (s > 1.001) { y += pan; apply(); } else return; break;
        case 'ArrowDown': if (s > 1.001) { y -= pan; apply(); } else return; break;
        case '+': case '=': zoomTo(s * 1.5); break;
        case '-': case '_': zoomTo(s / 1.5); break;
        case '0': s = 1; apply(); showZoom(); break;
        case '1': zoomTo(maxScale()); break;
        case 'i': togglePanel(); break;
        case 'd': download(); break;
        case 'Tab': {  // keep focus inside the dialog
          var f = Array.prototype.filter.call(root.querySelectorAll('button'), function (b) { return !b.disabled && b.offsetParent; });
          if (!f.length) return;
          var at = f.indexOf(document.activeElement);
          e.preventDefault();
          f[(at + (e.shiftKey ? -1 : 1) + f.length) % f.length].focus();
          return;
        }
        default: return;
      }
      e.preventDefault();
    });
    window.addEventListener('resize', function () {
      if (root.hidden) return;
      var cx = (vw / 2 - x) / (p.w * fit * s), cy = (vh / 2 - y) / (p.h * fit * s);  // keep the centre
      measure();
      x = vw / 2 - cx * p.w * fit * s; y = vh / 2 - cy * p.h * fit * s;
      apply();
    });

    document.querySelectorAll('.tile').forEach(function (t) {
      t.addEventListener('click', function (e) {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
        e.preventDefault();
        open(+t.getAttribute('data-index'), true);
      });
    });
    function fromHash() {
      var id = hash.get(), i = -1;
      for (var k = 0; k < photos.length; k++) if (photos[k].id === id) { i = k; break; }
      if (i >= 0) open(i, false); else close(true);
    }
    window.addEventListener('popstate', function () { pushed = false; fromHash(); });
    if (hash.get()) fromHash();
  }

  /* ----- public gallery pages: plain URLs ----- */
  function publicGallery() {
    var el = document.getElementById('photo-data');
    if (!el || !document.getElementById('viewer')) return;
    var photos = JSON.parse(el.textContent).photos;
    var base = el.getAttribute('data-root') || '';
    function fitUrl(p, need) { return base + p.p + 'w' + pickWidth(p, need) + '.jpg'; }
    Viewer(photos, {
      loader: {
        fit: fitUrl,
        tile: function (p, l, c, r) { return base + p.p + 'tiles/' + l + '/' + c + '_' + r + '.jpg'; },
        preload: function (p, need) { (new Image()).src = fitUrl(p, need); },
      },
      hash: {
        get: function () { return decodeURIComponent(location.hash.slice(1)); },
        make: function (id) { return id ? '#' + id : ''; },
      },
    });
  }

  window.IMage = { intro: intro, introDone: introDone, Viewer: Viewer, pickWidth: pickWidth, imageReady: imageReady };

  function start() {
    if (document.body.classList.contains('share-page')) return;  // share.js drives that page
    intro();
    sizes();
    publicGallery();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
