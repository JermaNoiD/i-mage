/* I-Mage gallery: loading screen, responsive image sizes, and the photo viewer with deep zoom.
   Every photo pixel is drawn by an <img> (never a canvas), because browsers only render HDR gain maps in
   images. Zoomed views overlay Deep Zoom tiles, which are gain-map JPEGs too. */
(function () {
  'use strict';
  var doc = document.documentElement;

  /* ----- loading screen ----- */
  function intro() {
    var el = document.getElementById('intro');
    if (!el || doc.classList.contains('no-intro')) return;
    var hold = Math.max(0, parseFloat(el.getAttribute('data-hold')) || 0) * 1000;
    var start = performance.now();
    var imgs = Array.prototype.slice.call(document.querySelectorAll('.tile img, .gallery-cover img'), 0, 6);
    var ready = Promise.all(imgs.map(function (img) {
      if (img.complete) return Promise.resolve();
      return new Promise(function (res) { img.addEventListener('load', res, { once: true }); img.addEventListener('error', res, { once: true }); });
    }));
    var cap = new Promise(function (res) { setTimeout(res, 5000); });
    Promise.race([ready, cap]).then(function () {
      var wait = Math.max(0, hold - (performance.now() - start));
      setTimeout(function () {
        doc.classList.add('intro-out');
        try { sessionStorage.setItem('i-mage-intro', '1'); } catch (e) { /* ignore */ }
        setTimeout(function () { el.remove(); }, 1500);
      }, wait);
    });
  }

  /* ----- grid: tell the browser each tile's real width so srcset picks a sharp size ----- */
  function sizes() {
    if (!('ResizeObserver' in window)) return;
    var ro = new ResizeObserver(function (entries) {
      entries.forEach(function (e) {
        var w = Math.ceil(e.contentRect.width);
        var img = e.target.querySelector('img');
        if (img && w > 0 && img.getAttribute('sizes') !== w + 'px') img.setAttribute('sizes', w + 'px');
      });
    });
    document.querySelectorAll('.tile, .gallery-cover').forEach(function (t) { ro.observe(t); });
  }

  /* ----- viewer ----- */
  function Viewer(data) {
    var root = document.getElementById('viewer');
    var stage = root.querySelector('.v-stage');
    var layer = root.querySelector('.v-layer');
    var ph = root.querySelector('.v-ph');
    var img = root.querySelector('.v-img');
    var tilesEl = root.querySelector('.v-tiles');
    var panel = root.querySelector('.v-panel');
    var zoomLabel = root.querySelector('.v-zoomlevel');
    var photos = data.photos;
    var base = data.root || '';  // site root, relative to this page

    var idx = -1, p = null, fit = 1, s = 1, x = 0, y = 0, vw = 0, vh = 0;
    var pushed = false, lastFocus = null, tiles = {}, tileLevel = -1, raf = 0, labelTimer = 0;

    function url(path) { return base + p.p + path; }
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
      var w = p.w * fit * s, h = p.h * fit * s;
      layer.style.width = w + 'px';
      layer.style.height = h + 'px';
      layer.style.transform = 'translate3d(' + x + 'px,' + y + 'px,0)';
      root.classList.toggle('zoomed', s > 1.001);
      schedule();
    }
    function schedule() {
      if (!raf) raf = requestAnimationFrame(function () { raf = 0; updateTiles(); });
    }
    function showZoom() {
      var pct = Math.round(fit * s * 100);
      zoomLabel.textContent = pct + '%';
      zoomLabel.classList.add('show');
      clearTimeout(labelTimer);
      labelTimer = setTimeout(function () { zoomLabel.classList.remove('show'); }, 900);
    }
    function zoomTo(ns, px, py) {
      ns = Math.max(1, Math.min(maxScale(), ns));
      if (px === undefined) { px = vw / 2; py = vh / 2; }
      var ux = (px - x) / s, uy = (py - y) / s;  // the point under the cursor stays put
      x = px - ux * ns; y = py - uy * ns; s = ns;
      apply(); showZoom();
    }

    /* Deep zoom: pick the smallest tile level that has enough pixels for the screen, draw the visible tiles. */
    function updateTiles() {
      if (!p || !p.tl) return;
      var dpr = window.devicePixelRatio || 1;
      var need = p.w * fit * s * dpr;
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
          if (!t) {
            t = document.createElement('img');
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
            t.src = url('tiles/' + level + '/' + c + '_' + r + '.jpg');
            tiles[key] = t;
            tilesEl.appendChild(t);
          }
          if (!t.complete) pending++;
        }
      }
      tileLevel = level;
      // Drop tiles that left the screen; drop other levels once this level has fully arrived.
      Object.keys(tiles).forEach(function (k) {
        var el = tiles[k], lvOf = +el.dataset.level;
        if (want[k]) return;
        if (lvOf === level || pending === 0 || Object.keys(tiles).length > 400) {
          el.remove(); delete tiles[k];
        }
      });
    }
    function clearTiles() {
      Object.keys(tiles).forEach(function (k) { tiles[k].remove(); });
      tiles = {}; tileLevel = -1;
    }

    function render(i) {
      idx = (i + photos.length) % photos.length;
      p = photos[idx];
      clearTiles();
      measure();
      s = 1; x = 0; y = 0;
      var grid = document.querySelector('#t-' + CSS.escape(p.id) + ' img');
      ph.src = grid && grid.currentSrc ? grid.currentSrc : url('w' + p.ws[0] + '.jpg');
      img.removeAttribute('srcset');
      img.sizes = Math.ceil(p.w * fit) + 'px';
      img.srcset = p.ws.map(function (w) { return url('w' + w + '.jpg') + ' ' + w + 'w'; }).join(', ');
      img.src = url('w' + p.ws[p.ws.length - 1] + '.jpg');
      img.alt = p.t || p.c || '';
      img.onload = schedule;
      apply();
      root.querySelector('.v-count').textContent = (idx + 1) + ' / ' + photos.length;
      root.querySelector('.v-title').textContent = p.t || '';
      root.querySelector('.v-prev').disabled = root.querySelector('.v-next').disabled = photos.length < 2;
      fillPanel();
      preload(idx + 1); preload(idx - 1);
    }
    function preload(i) {
      var q = photos[(i + photos.length) % photos.length];
      if (!q || q === p) return;
      var f = Math.min(vw / q.w, vh / q.h), dpr = window.devicePixelRatio || 1, need = q.w * f * dpr;
      var w = q.ws.filter(function (v) { return v >= need; })[0] || q.ws[q.ws.length - 1];
      (new Image()).src = base + q.p + 'w' + w + '.jpg';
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
      dims.textContent = p.w + ' × ' + p.h + ' · ' + (p.w * p.h / 1e6).toFixed(0) + ' MP';
      panel.appendChild(dims);
      if (p.hdr) { var b = document.createElement('span'); b.className = 'hdr'; b.textContent = 'HDR'; panel.appendChild(b); }
      root.querySelector('.v-info').disabled = false;
    }

    function open(i, push) {
      var wasOpen = !root.hidden;
      if (!wasOpen) {
        lastFocus = document.activeElement;
        root.hidden = false;
        doc.classList.add('viewing');
      }
      render(i);
      var hash = '#' + p.id;
      if (push && !wasOpen) { history.pushState({ iMage: 1 }, '', hash); pushed = true; }
      else if (location.hash !== hash) history.replaceState(history.state, '', hash);
      if (!wasOpen) root.querySelector('.v-close').focus({ preventScroll: true });
    }
    function close(fromHistory) {
      if (root.hidden) return;
      root.hidden = true;
      doc.classList.remove('viewing');
      clearTiles();
      img.removeAttribute('srcset'); img.removeAttribute('src'); ph.removeAttribute('src');
      var tile = p && document.getElementById('t-' + p.id);
      if (!fromHistory) {
        if (pushed) history.back();
        else history.replaceState(null, '', location.pathname + location.search);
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

    /* ----- input ----- */
    var pointers = {}, gesture = null, lastTap = 0, lastTapX = 0, lastTapY = 0;
    function pts() { return Object.keys(pointers).map(function (k) { return pointers[k]; }); }
    stage.addEventListener('pointerdown', function (e) {
      if (e.button !== 0) return;
      stage.setPointerCapture(e.pointerId);
      pointers[e.pointerId] = { x: e.clientX, y: e.clientY };
      var list = pts();
      if (list.length === 1) {
        gesture = { type: 'pan', sx: e.clientX, sy: e.clientY, x0: x, y0: y, moved: false, t: performance.now() };
      } else if (list.length === 2) {
        var a = list[0], b = list[1];
        gesture = { type: 'pinch', d0: Math.hypot(a.x - b.x, a.y - b.y) || 1, s0: s, moved: true,
                    mx: (a.x + b.x) / 2, my: (a.y + b.y) / 2, x0: x, y0: y };
      }
    });
    stage.addEventListener('pointermove', function (e) {
      if (!pointers[e.pointerId] || !gesture) return;
      pointers[e.pointerId] = { x: e.clientX, y: e.clientY };
      var rect = stage.getBoundingClientRect();
      if (gesture.type === 'pan') {
        var dx = e.clientX - gesture.sx, dy = e.clientY - gesture.sy;
        if (Math.abs(dx) + Math.abs(dy) > 6) gesture.moved = true;
        if (s > 1.001 && gesture.moved) {
          root.classList.add('dragging');
          x = gesture.x0 + dx; y = gesture.y0 + dy; apply();
        } else if (gesture.moved && s <= 1.001) {
          layer.style.transform = 'translate3d(' + (x + dx) + 'px,' + y + 'px,0)';  // swipe preview
        }
      } else if (gesture.type === 'pinch') {
        var list = pts(); if (list.length < 2) return;
        var a = list[0], b = list[1];
        var d = Math.hypot(a.x - b.x, a.y - b.y);
        var mx = (a.x + b.x) / 2 - rect.left, my = (a.y + b.y) / 2 - rect.top;
        var ns = Math.max(1, Math.min(maxScale(), gesture.s0 * d / gesture.d0));
        var ux = (gesture.mx - rect.left - gesture.x0) / gesture.s0, uy = (gesture.my - rect.top - gesture.y0) / gesture.s0;
        s = ns; x = mx - ux * ns; y = my - uy * ns; apply(); showZoom();
      }
    });
    function end(e) {
      if (!pointers[e.pointerId]) return;
      delete pointers[e.pointerId];
      root.classList.remove('dragging');
      if (!gesture) return;
      var g = gesture, rect = stage.getBoundingClientRect();
      if (pts().length === 1 && g.type === 'pinch') {  // one finger left: continue as a pan
        var q = pts()[0];
        gesture = { type: 'pan', sx: q.x, sy: q.y, x0: x, y0: y, moved: true, t: performance.now() };
        return;
      }
      if (pts().length) return;
      gesture = null;
      if (g.type !== 'pan') return;
      var dx = e.clientX - g.sx, dy = e.clientY - g.sy;
      if (s <= 1.001 && g.moved) {
        if (Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy)) step(dx < 0 ? 1 : -1);
        else if (dy > 110 && Math.abs(dy) > Math.abs(dx) && e.pointerType !== 'mouse') close(false);
        else apply();
        return;
      }
      if (!g.moved && e.type === 'pointerup') {
        var now = performance.now(), px = e.clientX - rect.left, py = e.clientY - rect.top;
        if (now - lastTap < 320 && Math.abs(px - lastTapX) < 30 && Math.abs(py - lastTapY) < 30) {
          lastTap = 0; toggleZoom(px, py);
        } else {
          lastTap = now; lastTapX = px; lastTapY = py;
          if (e.pointerType !== 'mouse') {  // single tap on touch: show/hide the controls
            setTimeout(function () { if (lastTap === now) root.classList.toggle('chrome-off'); }, 330);
          }
        }
      }
    }
    stage.addEventListener('pointerup', end);
    stage.addEventListener('pointercancel', end);
    stage.addEventListener('wheel', function (e) {
      e.preventDefault();
      var rect = stage.getBoundingClientRect();
      var k = e.ctrlKey ? 0.01 : 0.0025;  // ctrlKey = trackpad pinch
      var delta = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
      zoomTo(s * Math.exp(-delta * k), e.clientX - rect.left, e.clientY - rect.top);
    }, { passive: false });
    // Safari trackpad pinch
    var gs0 = 1;
    stage.addEventListener('gesturestart', function (e) { e.preventDefault(); gs0 = s; });
    stage.addEventListener('gesturechange', function (e) {
      e.preventDefault();
      var rect = stage.getBoundingClientRect();
      zoomTo(gs0 * e.scale, e.clientX - rect.left, e.clientY - rect.top);
    });

    root.querySelector('.v-close').addEventListener('click', function () { close(false); });
    root.querySelector('.v-prev').addEventListener('click', function () { step(-1); });
    root.querySelector('.v-next').addEventListener('click', function () { step(1); });
    root.querySelector('.v-zoom').addEventListener('click', function () { toggleZoom(); });
    root.querySelector('.v-info').addEventListener('click', togglePanel);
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
      img.sizes = Math.ceil(p.w * fit) + 'px';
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
    function fromHash(push) {
      var id = decodeURIComponent(location.hash.slice(1));
      var i = -1;
      for (var k = 0; k < photos.length; k++) if (photos[k].id === id) { i = k; break; }
      if (i >= 0) open(i, push); else close(true);
    }
    window.addEventListener('popstate', function () { pushed = false; fromHash(false); });
    if (location.hash.length > 1) fromHash(false);
  }

  function start() {
    intro();
    sizes();
    var el = document.getElementById('photo-data');
    if (el && document.getElementById('viewer')) {
      var data = JSON.parse(el.textContent);
      data.root = el.getAttribute('data-root') || '';
      Viewer(data);
    }
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
