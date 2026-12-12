/* I-Mage admin: plain JS, no build step. Every page's data comes from /api; text from the server is only ever
   inserted with textContent (never innerHTML). */
'use strict';

const CSRF = document.querySelector('meta[name="csrf"]')?.content || '';
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

/* replaceChildren that skips null/false (optional parts), like el() does. */
function fill(node, ...children) {
  node.replaceChildren(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') node.className = v;
    else if (k === 'text') node.textContent = v;
    else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (k === 'dataset') Object.assign(node.dataset, v);
    else node.setAttribute(k, v === true ? '' : String(v));
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

async function api(method, url, data) {
  const opts = { method, headers: { 'X-CSRF-Token': CSRF, Accept: 'application/json' }, credentials: 'same-origin' };
  if (data !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(data);
  }
  let res;
  try {
    res = await fetch(url, opts);
  } catch (e) {
    throw new Error("Can't reach the admin. Is it running?");
  }
  let payload = {};
  try { payload = await res.json(); } catch (e) { /* not JSON */ }
  if (res.status === 401) { location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search); }
  if (!res.ok) throw new Error(payload.error || `${res.status} ${res.statusText}`);
  return payload;
}

function toast(msg, kind = '') {
  const box = $('.toasts');
  if (!box) return;
  const t = el('div', { class: 'toast ' + kind, role: kind === 'error' ? 'alert' : 'status', text: msg });
  box.append(t);
  setTimeout(() => t.remove(), kind === 'error' ? 9000 : 4500);
}

const fail = (e) => toast(e.message || String(e), 'error');

function fmtBytes(n) {
  if (!n) return '0 B';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.min(u.length - 1, Math.floor(Math.log(n) / Math.log(1000)));
  return (n / 1000 ** i).toFixed(i >= 2 ? 1 : 0) + ' ' + u[i];
}

function fmtAgo(ts) {
  if (!ts) return 'never';
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 50) return 'just now';
  if (s < 3600) return Math.round(s / 60) + ' min ago';
  if (s < 86400) return Math.round(s / 3600) + ' h ago';
  return new Date(ts * 1000).toLocaleDateString();
}

// Day-level lifecycle dates (archive dates, due dates) are whole days: show them without a time-zone shift.
function fmtDay(iso) {
  if (!iso) return 'never';
  return new Date(iso).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC' });
}

function fmtDate(iso) {
  if (!iso) return 'never';
  const d = new Date(iso);
  return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}

function progressFill(pct) {
  const i = el('i');
  i.style.width = pct + '%';  // CSSOM, not a style attribute: the CSP allows no inline styles
  return i;
}

// One line about where a gallery stands in its lifecycle (gallery page, Outbox).
function lifecycleText(st, archiveDir = true) {
  if (!st) return '';
  const then = st.action === 'archive' ? (archiveDir ? 'archived' : 'moved to the Outbox (ARCHIVE_DIR is not set)')
    : 'moved to the Outbox';
  if (st.action === 'off') return 'Expiry: off for this gallery.';
  if (st.state === 'ok') return 'Not expiring: it has active shares or none yet, and no archive date.';
  if (st.state === 'scheduled') return `Expires on ${fmtDay(st.expired_at)}; ${then} on ${fmtDay(st.due_at)}.`;
  if (st.state === 'waiting') return `${st.reason} (${fmtDay(st.expired_at)}); ${then} on ${fmtDay(st.due_at)}.`;
  return `${st.reason}: due since ${fmtDay(st.due_at)}` + (st.action === 'archive' && archiveDir ? ', archiving soon.' : '; see the Outbox.');
}

// A confirmation that needs a word typed (for things that can't be undone).
function typedConfirm(message, expected, okLabel) {
  return new Promise((resolve) => {
    const input = el('input', { spellcheck: 'false', autocomplete: 'off', 'aria-label': 'Type to confirm' });
    const ok = el('button', { class: 'btn danger', value: 'ok', disabled: true }, okLabel);
    input.addEventListener('input', () => { ok.disabled = input.value.trim() !== expected; });
    const d = el('dialog', { class: 'modal' },
      el('form', { method: 'dialog', class: 'stack' },
        el('p', { text: message }), el('label', {}, `Type ${expected} to confirm`, input),
        el('div', { class: 'row end' }, el('button', { class: 'btn ghost', value: 'cancel' }, 'Cancel'), ok)));
    document.body.append(d);
    d.addEventListener('close', () => { resolve(d.returnValue === 'ok'); d.remove(); });
    d.showModal();
  });
}

function slugify(text) {
  return String(text).normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '') || 'gallery';
}

function plural(n, one, many) { return `${n} ${n === 1 ? one : (many || one + 's')}`; }

async function copyText(text, input) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (e) { /* fall through */ }
  // Plain-http LAN admin: the async clipboard API is off, so copy through a selected field.
  const field = input || el('textarea', { class: 'offscreen' }, text);
  if (!input) document.body.append(field);
  field.focus();
  field.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
  if (!input) field.remove();
  return ok;
}

function confirmDialog(message, okLabel = 'OK', danger = false) {
  return new Promise((resolve) => {
    const d = el('dialog', { class: 'modal' },
      el('form', { method: 'dialog', class: 'stack' },
        el('p', { text: message }),
        el('div', { class: 'row end' },
          el('button', { class: 'btn ghost', value: 'cancel' }, 'Cancel'),
          el('button', { class: 'btn ' + (danger ? 'danger' : 'primary'), value: 'ok' }, okLabel))));
    document.body.append(d);
    d.addEventListener('close', () => { resolve(d.returnValue === 'ok'); d.remove(); });
    d.showModal();
  });
}

/* Wire a <dialog><form method=dialog> so Save runs `onSave(formData)` and stays open on errors. */
function dialogForm(dialog, onSave) {
  const form = $('form', dialog);
  const err = $('[data-error]', dialog);
  form.addEventListener('submit', async (e) => {
    if (e.submitter && e.submitter.value === 'cancel') return;
    e.preventDefault();
    if (!form.reportValidity()) return;
    if (err) err.hidden = true;
    const btn = e.submitter;
    if (btn) btn.disabled = true;
    try {
      const keep = await onSave(new FormData(form));
      if (!keep) dialog.close('ok');
    } catch (ex) {
      if (err) { err.textContent = ex.message; err.hidden = false; } else fail(ex);
    } finally {
      if (btn) btn.disabled = false;
    }
  });
}

/* ----- dropdowns -------------------------------------------------------------------------------------- */
// Every <select> gets a styled button and list instead of the browser's own menu. The real <select> stays
// in the page (hidden) and holds the value, so forms, `.value`, `onchange` and option edits keep working:
// picking an item sets select.value and fires 'change'; any change to the select redraws the button.

const Dropdown = {
  open: null,  // { sel, btn, list }

  enhance(sel) {
    if (sel.dataset.dd || sel.multiple || sel.size > 1) return;
    sel.dataset.dd = '1';
    const label = el('span', { class: 'dd-label' });
    const btn = el('button', { type: 'button', class: 'dd-btn', 'aria-haspopup': 'listbox', 'aria-expanded': 'false' },
      label, el('span', { class: 'dd-caret', 'aria-hidden': 'true' }));
    const wrap = el('span', { class: 'dd' + (sel.className ? ' ' + sel.className : '') });
    sel.replaceWith(wrap);
    wrap.append(sel, btn);
    sel.classList.add('dd-native');
    sel.tabIndex = -1;
    sel.setAttribute('aria-hidden', 'true');
    const name = sel.getAttribute('aria-label');
    if (name) btn.setAttribute('aria-label', name);
    else if (sel.closest('label')) btn.setAttribute('aria-label', sel.closest('label').firstChild?.textContent?.trim() || '');
    const sync = () => {
      const o = sel.options[sel.selectedIndex];
      label.textContent = o ? o.textContent : '';
      btn.disabled = sel.disabled;
      btn.title = o && label.scrollWidth > label.clientWidth ? o.textContent : '';
    };
    sel._ddSync = sync;
    // `select.value = x` changes no attribute, so watch the setters as well as the DOM.
    for (const prop of ['value', 'selectedIndex']) {
      const d = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, prop);
      Object.defineProperty(sel, prop, { configurable: true, get() { return d.get.call(this); }, set(v) { d.set.call(this, v); sync(); } });
    }
    new MutationObserver(sync).observe(sel, { childList: true, subtree: true, characterData: true, attributes: true });
    sel.addEventListener('change', sync);
    sel.addEventListener('focus', () => btn.focus());  // a click on the <label> text
    btn.addEventListener('click', () => (Dropdown.open && Dropdown.open.sel === sel ? Dropdown.close() : Dropdown.show(sel, btn)));
    btn.addEventListener('keydown', (e) => {
      if (['ArrowDown', 'ArrowUp', 'Enter', ' '].includes(e.key) && !(Dropdown.open && Dropdown.open.sel === sel)) {
        e.preventDefault();
        Dropdown.show(sel, btn);
      }
    });
    sync();
  },

  show(sel, btn) {
    this.close();
    const list = el('div', { class: 'dd-list', role: 'listbox', tabindex: '-1' });
    const items = Array.from(sel.options).map((o, i) => {
      const item = el('div', { class: 'dd-item' + (o.disabled ? ' disabled' : ''), role: 'option',
        'aria-selected': String(i === sel.selectedIndex), text: o.textContent });
      item.addEventListener('pointerdown', (e) => e.preventDefault());  // keep focus on the list
      item.addEventListener('click', () => { if (!o.disabled) this.pick(i); });
      item.addEventListener('pointermove', () => this.hi(i));
      list.append(item);
      return item;
    });
    // Inside a modal <dialog> the list must live in the dialog (the top layer), else it draws underneath.
    (btn.closest('dialog[open]') || document.body).append(list);
    this.open = { sel, btn, list, items, at: -1, typed: '', typedAt: 0 };
    btn.setAttribute('aria-expanded', 'true');
    btn.closest('.dd').classList.add('open');
    this.place();
    this.hi(Math.max(0, sel.selectedIndex), true);
    list.addEventListener('keydown', (e) => this.key(e));
    list.addEventListener('focusout', (e) => { if (!list.contains(e.relatedTarget) && e.relatedTarget !== btn) this.close(); });
    list.focus({ preventScroll: true });
  },

  place() {
    const { btn, list } = this.open;
    const r = btn.getBoundingClientRect();
    const below = innerHeight - r.bottom - 8, above = r.top - 8;
    const up = below < 180 && above > below;
    list.style.minWidth = r.width + 'px';  // CSSOM, not a style attribute: the CSP allows no inline styles
    list.style.maxHeight = Math.min(352, (up ? above : below) - 6) + 'px';
    list.style.left = Math.max(8, Math.min(r.left, innerWidth - list.offsetWidth - 8)) + 'px';
    if (up) { list.style.top = ''; list.style.bottom = (innerHeight - r.top + 4) + 'px'; } else { list.style.bottom = ''; list.style.top = (r.bottom + 4) + 'px'; }
    list.classList.toggle('up', up);
  },

  hi(i, scroll) {
    const o = this.open;
    if (!o || i < 0 || i >= o.items.length) return;
    if (o.items[o.at]) o.items[o.at].classList.remove('hi');
    o.at = i;
    o.items[i].classList.add('hi');
    if (scroll) o.items[i].scrollIntoView({ block: 'nearest' });
  },

  step(from, d) {
    const o = this.open;
    for (let i = from + d; i >= 0 && i < o.items.length; i += d) if (!o.sel.options[i].disabled) return i;
    return from;
  },

  key(e) {
    const o = this.open;
    if (!o) return;
    const n = o.items.length;
    if (e.key === 'ArrowDown') { e.preventDefault(); this.hi(this.step(o.at, 1), true); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); this.hi(this.step(o.at, -1), true); }
    else if (e.key === 'Home') { e.preventDefault(); this.hi(this.step(-1, 1), true); }
    else if (e.key === 'End') { e.preventDefault(); this.hi(this.step(n, -1), true); }
    else if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); if (o.at >= 0 && !o.sel.options[o.at].disabled) this.pick(o.at); }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); this.close(true); }  // not the dialog
    else if (e.key === 'Tab') { this.close(true); }
    else if (e.key.length === 1 && !e.ctrlKey && !e.metaKey) {  // type to jump
      const now = performance.now();
      o.typed = (now - o.typedAt < 700 ? o.typed : '') + e.key.toLowerCase();
      o.typedAt = now;
      const hit = Array.from(o.sel.options).findIndex((opt) => !opt.disabled && opt.textContent.trim().toLowerCase().startsWith(o.typed));
      if (hit >= 0) this.hi(hit, true);
    }
  },

  pick(i) {
    const { sel } = this.open;
    this.close(true);
    if (sel.selectedIndex === i) return;
    sel.selectedIndex = i;
    sel.dispatchEvent(new Event('input', { bubbles: true }));
    sel.dispatchEvent(new Event('change', { bubbles: true }));
  },

  close(refocus) {
    const o = this.open;
    if (!o) return;
    this.open = null;
    o.list.remove();
    o.btn.setAttribute('aria-expanded', 'false');
    o.btn.closest('.dd')?.classList.remove('open');
    if (refocus) o.btn.focus({ preventScroll: true });
  },

  start() {
    $$('select').forEach((s) => this.enhance(s));
    new MutationObserver((records) => {
      for (const r of records) for (const n of r.addedNodes) {
        if (n.nodeType !== 1) continue;
        if (n.tagName === 'SELECT') this.enhance(n);
        else n.querySelectorAll?.('select').forEach((s) => this.enhance(s));
      }
    }).observe(document.body, { childList: true, subtree: true });
    document.addEventListener('pointerdown', (e) => {
      const o = this.open;
      if (o && !o.list.contains(e.target) && !o.btn.contains(e.target)) this.close();
    }, true);
    addEventListener('resize', () => this.close());
    addEventListener('scroll', (e) => { if (this.open && !this.open.list.contains(e.target)) this.place(); }, true);
  },
};

/* ----- status in the top bar ----------------------------------------------------------------------- */

const Status = {
  listeners: [],
  async poll() {
    try {
      const s = await api('GET', '/api/status');
      const count = $('[data-count="inbox"]');
      if (count) { count.textContent = s.inbox; count.hidden = !s.inbox; }
      const ob = $('[data-count="outbox"]');
      if (ob) { ob.textContent = s.outbox; ob.hidden = !s.outbox; }
      const dot = $('[data-unpublished]');
      if (dot) dot.hidden = !s.state.unpublished;
      const act = $('[data-activity]');
      if (act) {
        const bits = [];
        for (const j of s.jobs) bits.push(j.state === 'running' ? `${j.title}: ${j.phase}${j.total ? ` ${j.done}/${j.total}` : ''}` : `${j.title} (waiting)`);
        if (s.previews) bits.push(`Preparing ${plural(s.previews, 'preview')}`);
        act.textContent = bits.join(' · ');
        act.hidden = !bits.length;
      }
      this.listeners.forEach((f) => f(s));
    } catch (e) { /* the next poll will tell */ }
    setTimeout(() => this.poll(), document.hidden ? 15000 : 4000);
  },
};

/* ----- photo grid with selection and lightbox ---------------------------------------------------------- */

const PREVIEW_WIDTHS = [400, 1200, 2400];

function previewSrc(p, w) { return `/media/p/${p.key}/w${w}.jpg`; }

function previewWidths(p) {
  const ws = PREVIEW_WIDTHS.filter((w) => w < p.w);
  if (p.w <= 2400) ws.push(p.w);
  return ws.length ? ws : [p.w];
}

class PhotoGrid {
  constructor({ onChange, draggable = false, onReorder = null } = {}) {
    this.photos = [];
    this.selected = new Set();
    this.anchor = null;
    this.onChange = onChange || (() => {});
    this.draggable = draggable;
    this.onReorder = onReorder;
    this.tiles = new Map();
    this.cover = '';
    this.shown = [];  // the photos on screen, in screen order (after tag filters and sorting)
    this.tagbar = null;
    this.reorderable = true;
  }

  view(photos) { return this.tagbar ? this.tagbar.view(photos) : photos; }

  // Drop photos the filters hide from the selection, so actions never touch photos you can't see.
  prune() {
    const ids = new Set(this.shown.map((p) => this.id(p)));
    for (const s of [...this.selected]) if (!ids.has(s)) this.selected.delete(s);
  }

  id(p) { return p.area + ':' + p.rel; }

  set(photos) {
    this.photos = photos;
    const ids = new Set(photos.map((p) => this.id(p)));
    for (const s of [...this.selected]) if (!ids.has(s)) this.selected.delete(s);
  }

  tile(p) {
    const id = this.id(p);
    let t = this.tiles.get(id);
    const sig = [p.key, p.ready, p.error, this.cover === p.name].join('|');
    if (t && t.dataset.sig === sig) {
      t.photo = p;  // a reload brings fresh photo objects: the handlers below always use the current one
      t.classList.toggle('selected', this.selected.has(id));
      return t;
    }
    const sizes = '(max-width: 640px) 33vw, 220px';
    const img = p.ready
      ? el('img', { alt: p.name, loading: 'lazy', decoding: 'async', src: previewSrc(p, 400),
        srcset: previewWidths(p).map((w) => `${previewSrc(p, w)} ${w}w`).join(', '), sizes, draggable: 'false' })
      : el('div', { class: 'placeholder', text: p.error ? `Can't read this photo: ${p.error}` : 'Preparing preview…' });
    const marks = el('div', { class: 'marks' }, p.ready && p.hdr ? el('span', { class: 'badge hdr', text: 'HDR' }) : null);
    t = el('div', { class: 'tile' + (this.selected.has(id) ? ' selected' : '') + (this.cover === p.name ? ' cover' : ''),
      tabindex: '0', role: 'checkbox', 'aria-checked': String(this.selected.has(id)), 'aria-label': p.name,
      dataset: { id, sig } }, img, marks, el('span', { class: 'tick', 'aria-hidden': 'true' }), el('span', { class: 'name', text: p.name }));
    t.addEventListener('click', (e) => {
      if (t.dataset.longpress) { delete t.dataset.longpress; return; }
      this.click(e, t.photo);
    });
    t.addEventListener('dblclick', (e) => { e.preventDefault(); Lightbox.open(this.shown, t.photo); });
    // Touch: press and hold a photo to select it (then plain taps add to the selection).
    let hold = null;
    const cancel = () => { clearTimeout(hold); hold = null; };
    t.addEventListener('pointerdown', (e) => {
      if (e.pointerType !== 'touch') return;
      const x = e.clientX, y = e.clientY;
      cancel();
      hold = setTimeout(() => {
        hold = null;
        t.dataset.longpress = '1';
        this.toggle(t.photo, false);
        if (navigator.vibrate) navigator.vibrate(10);
      }, 450);
      t.addEventListener('pointermove', function move(m) {
        if (Math.abs(m.clientX - x) > 10 || Math.abs(m.clientY - y) > 10) { cancel(); t.removeEventListener('pointermove', move); }
      });
    });
    ['pointerup', 'pointercancel', 'pointerleave'].forEach((ev) => t.addEventListener(ev, cancel));
    t.addEventListener('contextmenu', (e) => { if (t.dataset.longpress || hold) e.preventDefault(); });
    t.addEventListener('keydown', (e) => {
      if (e.key === ' ') { e.preventDefault(); this.toggle(t.photo, e.shiftKey); }
      if (e.key === 'Enter') { e.preventDefault(); Lightbox.open(this.shown, t.photo); }
    });
    t.photo = p;
    if (this.draggable) this.enableDrag(t);
    this.tiles.set(id, t);
    return t;
  }

  click(e, p) {
    const onTick = !!e.target.closest('.tick');
    if (!onTick && !this.selected.size && !e.shiftKey && !e.metaKey && !e.ctrlKey) {
      Lightbox.open(this.shown, p);
      return;
    }
    this.toggle(p, e.shiftKey);
  }

  toggle(p, range) {
    const id = this.id(p);
    if (range && this.anchor) {
      const ids = this.shown.map((x) => this.id(x));
      const a = ids.indexOf(this.anchor);
      const b = ids.indexOf(id);
      if (a >= 0 && b >= 0) {
        const [lo, hi] = a < b ? [a, b] : [b, a];
        for (let i = lo; i <= hi; i++) this.selected.add(ids[i]);
      }
    } else if (this.selected.has(id)) {
      this.selected.delete(id);
    } else {
      this.selected.add(id);
    }
    this.anchor = id;
    this.refreshSelection();
  }

  selectAll(photos) {
    const all = photos.every((p) => this.selected.has(this.id(p)));
    for (const p of photos) all ? this.selected.delete(this.id(p)) : this.selected.add(this.id(p));
    this.refreshSelection();
  }

  clear() { this.selected.clear(); this.refreshSelection(); }

  refreshSelection() {
    for (const [id, t] of this.tiles) {
      const on = this.selected.has(id);
      t.classList.toggle('selected', on);
      t.setAttribute('aria-checked', String(on));
    }
    this.onChange(this.selectedPhotos());
  }

  selectedPhotos() { return this.photos.filter((p) => this.selected.has(this.id(p))); }

  enableDrag(t) {
    t.draggable = true;
    t.addEventListener('dragstart', (e) => {
      if (!this.reorderable) { e.preventDefault(); return; }
      this.dragging = t.photo;
      t.classList.add('dragging');
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', t.photo.name);
    });
    t.addEventListener('dragend', () => { t.classList.remove('dragging'); this.dragging = null; this.clearDrop(); });
    t.addEventListener('dragover', (e) => {
      if (!this.dragging || this.id(this.dragging) === this.id(t.photo)) return;
      e.preventDefault();
      const r = t.getBoundingClientRect();
      const after = e.clientX > r.left + r.width / 2;
      this.clearDrop();
      t.classList.add(after ? 'drop-after' : 'drop-before');
    });
    t.addEventListener('dragleave', () => t.classList.remove('drop-before', 'drop-after'));
    t.addEventListener('drop', (e) => {
      e.preventDefault();
      const after = t.classList.contains('drop-after');
      this.clearDrop();
      const moving = this.selected.has(this.id(this.dragging)) ? this.selectedPhotos() : [this.dragging];
      const movingIds = new Set(moving.map((x) => this.id(x)));
      const fresh = moving.map((m) => this.photos.find((x) => this.id(x) === this.id(m)) || m);
      const rest = this.photos.filter((x) => !movingIds.has(this.id(x)));
      let idx = rest.findIndex((x) => this.id(x) === this.id(t.photo));
      if (idx < 0) return;
      if (after) idx += 1;
      rest.splice(idx, 0, ...fresh);
      this.photos = rest;
      if (this.onReorder) this.onReorder(rest);
    });
  }

  clearDrop() { for (const t of this.tiles.values()) t.classList.remove('drop-before', 'drop-after'); }

  renderInto(container, photos) {
    fill(container, ...photos.map((p) => this.tile(p)));
  }
}

/* ----- tags: filter and sort photos by automatic tags (camera, lens, date, ...) ---------------------------- */

const TAG_KINDS = [['tag', 'Tag'], ['camera', 'Camera'], ['lens', 'Lens'], ['year', 'Year'], ['month', 'Month'],
  ['orientation', 'Shape'], ['range', 'Range'], ['format', 'Format']];
const DATED_KINDS = new Set(['year', 'month']);

function tagValue(p, kind) {
  const t = (p.tags || []).find(([k]) => k === kind);
  return t ? t[1] : '';
}

// Fuzzy match: every query word must appear in order (letters may be skipped). Higher = better: matches at
// word starts and runs of consecutive letters score more, so "x2d" finds "Hasselblad X2D II 100C" first.
function fuzzyScore(query, text) {
  const t = text.toLowerCase();
  let total = 0;
  for (const word of query.toLowerCase().split(/\s+/).filter(Boolean)) {
    let i = 0, score = 0, run = 0, last = -2;
    for (const ch of word) {
      const at = t.indexOf(ch, i);
      if (at < 0) return 0;
      run = at === last + 1 ? run + 1 : 0;
      score += 1 + run * 2 + (at === 0 || /[\s\-_/·(]/.test(t[at - 1]) ? 3 : 0);
      last = at; i = at + 1;
    }
    total += score;
  }
  return total || 1;
}

class TagBar {
  /* Filters are AND across kinds and OR within one kind (Camera A or B, and Year 2026).
     Add them by searching (fuzzy); applied ones sit in a row of highlighted chips. */
  constructor(box, { defaultSort = 'Folder order', onChange }) {
    this.box = box;
    this.onChange = onChange;
    this.active = new Map();
    this.sort = 'default';
    this.photos = [];
    this.options = [];  // [{kind, value, label, count}] for every tag the photos have
    this.hi = 0;        // highlighted suggestion
    const sorts = [['default', defaultSort], ['taken-desc', 'Newest first'], ['taken-asc', 'Oldest first'],
      ['name', 'Name'], ['camera', 'Camera'], ['lens', 'Lens'], ['focal', 'Focal length'], ['size', 'Largest file']];
    this.select = el('select', { class: 'tag-sort', 'aria-label': 'Sort photos', onchange: () => { this.sort = this.select.value; this.onChange(); } },
      sorts.map(([v, label]) => el('option', { value: v }, label)));
    this.input = el('input', { type: 'search', class: 'tag-search', placeholder: 'Filter by camera, lens, year, shape…',
      autocomplete: 'off', spellcheck: 'false', role: 'combobox', 'aria-expanded': 'false', 'aria-controls': 'tag-suggest',
      'aria-label': 'Add a filter' });
    this.list = el('ul', { class: 'tag-suggest', id: 'tag-suggest', role: 'listbox', hidden: true });
    this.applied = el('div', { class: 'tag-applied', hidden: true });
    this.input.addEventListener('input', () => { this.hi = 0; this.suggest(); });
    this.input.addEventListener('focus', () => this.suggest());
    this.input.addEventListener('blur', () => setTimeout(() => this.close(), 150));
    this.input.addEventListener('keydown', (e) => this.key(e));
    fill(box, el('div', { class: 'tag-toolbar' },
      el('div', { class: 'tag-search-wrap' }, this.input, this.list),
      el('label', { class: 'tag-sort-label' }, el('span', { text: 'Sort' }), this.select)), this.applied);
  }

  get filtering() { return [...this.active.values()].some((s) => s.size); }

  matches(p) {
    for (const [kind, values] of this.active) {
      if (values.size && !(p.tags || []).some(([k, v]) => k === kind && values.has(v))) return false;
    }
    return true;
  }

  compare(a, b) {
    const name = a.name.localeCompare(b.name, undefined, { numeric: true });
    const taken = (p) => String((p.exif || {}).taken || '');
    const last = (x, y) => (!x && y ? 1 : x && !y ? -1 : 0);  // photos without the value go last
    const by = (fa, fb, desc = false) => last(fa, fb) || (fa < fb ? -1 : fa > fb ? 1 : 0) * (desc ? -1 : 1) || name;
    switch (this.sort) {
      case 'taken-desc': return by(taken(a), taken(b), true);
      case 'taken-asc': return by(taken(a), taken(b));
      case 'name': return name;
      case 'camera': return by(tagValue(a, 'camera'), tagValue(b, 'camera'));
      case 'lens': return by(tagValue(a, 'lens'), tagValue(b, 'lens'));
      case 'focal': return by((a.exif || {}).focal_length || 0, (b.exif || {}).focal_length || 0);
      case 'size': return (b.size || 0) - (a.size || 0) || name;
      default: return 0;
    }
  }

  view(photos) {
    const v = photos.filter((p) => this.matches(p));
    return this.sort === 'default' ? v : v.slice().sort((a, b) => this.compare(a, b));
  }

  static label(kind, value) {
    return kind === 'month' ? value.slice(8) + ' ' + value.slice(0, 4) : value;
  }

  update(photos) {
    this.photos = photos;
    const counts = new Map();
    for (const p of photos) for (const [k, v] of p.tags || []) counts.set(k + '\u0000' + v, (counts.get(k + '\u0000' + v) || 0) + 1);
    const order = new Map(TAG_KINDS.map(([k], i) => [k, i]));
    this.options = [...counts].map(([key, count]) => {
      const [kind, value] = key.split('\u0000');
      return { kind, value, count, label: TagBar.label(kind, value), kindLabel: (TAG_KINDS.find(([k]) => k === kind) || [, kind])[1] };
    }).filter((o) => order.has(o.kind))
      .sort((a, b) => order.get(a.kind) - order.get(b.kind) ||
        (DATED_KINDS.has(a.kind) ? b.value.localeCompare(a.value) : b.count - a.count || a.value.localeCompare(b.value)));
    for (const [k, values] of this.active) {  // a value no photo has any more can't stay applied
      for (const v of [...values]) if (!counts.has(k + '\u0000' + v)) values.delete(v);
    }
    this.renderApplied();
    if (!this.list.hidden) this.suggest();
  }

  isOn(o) { return (this.active.get(o.kind) || new Set()).has(o.value); }

  candidates() {
    const q = this.input.value.trim();
    const free = this.options.filter((o) => !this.isOn(o));
    if (!q) return free;
    return free.map((o) => ({ o, s: fuzzyScore(q, o.label + ' · ' + o.kindLabel) }))
      .filter((x) => x.s > 0).sort((a, b) => b.s - a.s || b.o.count - a.o.count).map((x) => x.o);
  }

  suggest() {
    const items = this.candidates().slice(0, 40);
    this.hi = Math.min(this.hi, Math.max(0, items.length - 1));
    this.shown = items;
    if (!this.options.length) {
      fill(this.list, el('li', { class: 'tag-empty', text: 'Tags appear once previews are ready.' }));
    } else if (!items.length) {
      fill(this.list, el('li', { class: 'tag-empty', text: this.input.value ? 'No tag matches that.' : 'Every tag is already applied.' }));
    } else {
      fill(this.list, ...items.map((o, i) => el('li', {
        role: 'option', id: 'tag-opt-' + i, class: 'tag-option' + (i === this.hi ? ' hi' : ''), 'aria-selected': String(i === this.hi),
        onmousedown: (e) => { e.preventDefault(); this.add(o); },
        onmousemove: () => { if (this.hi !== i) { this.hi = i; this.paint(); } },
      }, el('span', { class: 'tag-kind', text: o.kindLabel }), el('span', { class: 'tag-value', text: o.label }),
        el('span', { class: 'chip-count', text: String(o.count) }))));
    }
    this.list.hidden = false;
    this.input.setAttribute('aria-expanded', 'true');
    this.paint();
  }

  paint() {
    [...this.list.children].forEach((li, i) => { li.classList.toggle('hi', i === this.hi); li.setAttribute('aria-selected', String(i === this.hi)); });
    const cur = this.list.children[this.hi];
    if (cur && cur.id) { this.input.setAttribute('aria-activedescendant', cur.id); cur.scrollIntoView({ block: 'nearest' }); }
  }

  close() { this.list.hidden = true; this.input.setAttribute('aria-expanded', 'false'); this.input.removeAttribute('aria-activedescendant'); }

  key(e) {
    const n = (this.shown || []).length;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (this.list.hidden) { this.suggest(); return; }
      if (n) { this.hi = (this.hi + (e.key === 'ArrowDown' ? 1 : -1) + n) % n; this.paint(); }
    } else if (e.key === 'Enter') {
      e.preventDefault();
      if (!this.list.hidden && n) this.add(this.shown[this.hi]);
    } else if (e.key === 'Escape') {
      if (!this.list.hidden) { e.preventDefault(); e.stopPropagation(); this.close(); }
    } else if (e.key === 'Backspace' && !this.input.value) {
      const all = this.appliedList();
      if (all.length) this.remove(all[all.length - 1]);
    }
  }

  appliedList() {
    const out = [];
    for (const [kind, values] of this.active) for (const value of values) out.push({ kind, value });
    return out;
  }

  add(o) {
    if (!this.active.has(o.kind)) this.active.set(o.kind, new Set());
    this.active.get(o.kind).add(o.value);
    this.input.value = '';
    this.hi = 0;
    this.renderApplied();
    this.suggest();
    this.onChange();
  }

  remove({ kind, value }) {
    const s = this.active.get(kind);
    if (s) { s.delete(value); if (!s.size) this.active.delete(kind); }
    this.renderApplied();
    if (!this.list.hidden) this.suggest();
    this.onChange();
  }

  renderApplied() {
    const all = this.appliedList();
    this.applied.hidden = !all.length;
    const kindLabel = (k) => (TAG_KINDS.find(([x]) => x === k) || [, k])[1];
    fill(this.applied, ...all.map((t) => el('span', { class: 'chip on' },
      el('span', { class: 'chip-kind', text: kindLabel(t.kind) }), TagBar.label(t.kind, t.value),
      el('button', { type: 'button', class: 'chip-x', 'aria-label': `Remove ${kindLabel(t.kind)} ${TagBar.label(t.kind, t.value)}`,
        onclick: () => this.remove(t) }, '×'))),
      all.length > 1 ? el('button', { type: 'button', class: 'btn ghost small', onclick: () => {
        this.active.clear(); this.renderApplied(); this.onChange();
      } }, 'Clear all') : null);
  }

  // kept for callers: re-render after outside changes
  render() { this.renderApplied(); }
}

/* ----- your own tags: add / remove on one or many photos ----------------------------------------------------- */

const TagEditor = {
  onChange: null,  // the page's reload, set by selectionBar()
  async open(photos) {
    if (!photos.length) return;
    let known = [];
    try { known = (await api('GET', '/api/tags')).tags; } catch (e) { /* suggestions are optional */ }
    const mine = (p) => (p.tags || []).filter(([k]) => k === 'tag').map(([, v]) => v);
    const current = el('div', { class: 'tag-applied tag-current' });
    const input = el('input', { type: 'text', class: 'tag-search', placeholder: 'Add a tag: type, then Enter',
      autocomplete: 'off', spellcheck: 'false', maxlength: '40', 'aria-label': 'Add a tag' });
    const list = el('ul', { class: 'tag-suggest', role: 'listbox', hidden: true });
    const err = el('div', { class: 'error', hidden: true });
    let hi = 0, shown = [], changed = false;
    const n = photos.length;
    const d = el('dialog', { class: 'modal tag-editor' },
      el('form', { method: 'dialog', class: 'stack' },
        el('h2', { text: n === 1 ? `Tags: ${photos[0].name}` : `Tags for ${plural(n, 'photo')}` }),
        current, el('div', { class: 'tag-search-wrap' }, input, list), err,
        el('p', { class: 'hint', text: 'Only you see these: they are not written into the photos or shown on the site. They follow a photo wherever you move it.' }),
        el('div', { class: 'row end' }, el('button', { class: 'btn primary', value: 'ok' }, 'Done'))));

    async function apply(add, remove) {
      err.hidden = true;
      try {
        const r = await api('POST', '/api/photos/tags', { photos: photos.map((p) => ({ area: p.area, rel: p.rel })), add, remove });
        r.photos.forEach((x, i) => { photos[i].tags = x.tags.map((t) => ['tag', t]).concat((photos[i].tags || []).filter(([k]) => k !== 'tag')); });
        for (const t of add) if (!known.some((k) => k.tag.toLowerCase() === t.toLowerCase())) known.push({ tag: t, photos: 1 });
        changed = true;
        try { known = (await api('GET', '/api/tags')).tags; } catch (e) { /* keep the old list */ }
        draw();
        suggest();
      } catch (ex) { err.textContent = ex.message; err.hidden = false; }
    }
    function draw() {
      const counts = new Map();
      for (const p of photos) for (const t of mine(p)) counts.set(t, (counts.get(t) || 0) + 1);
      const tags = [...counts].sort((a, b) => a[0].localeCompare(b[0]));
      fill(current, ...(tags.length ? tags.map(([t, c]) => el('span', { class: 'chip' + (c === n ? ' on' : ' partial'),
        title: c === n ? '' : `On ${c} of ${n}: click to add it to all` },
        c === n ? t : el('button', { type: 'button', class: 'chip-add', onclick: () => apply([t], []) }, t, el('span', { class: 'chip-count', text: ` ${c}/${n}` })),
        el('button', { type: 'button', class: 'chip-x', 'aria-label': `Remove ${t}`, onclick: () => apply([], [t]) }, '×')))
        : [el('span', { class: 'muted', text: n === 1 ? 'No tags yet.' : 'None of these photos has a tag yet.' })]));
    }
    function suggest() {
      const q = input.value.trim();
      const each = photos.map(mine);  // tags already on every photo aren't suggested again
      const have = new Set((each[0] || []).filter((t) => each.every((ts) => ts.includes(t))).map((t) => t.toLowerCase()));
      let opts = known.filter((k) => !have.has(k.tag.toLowerCase()));
      if (q) opts = opts.map((k) => ({ k, s: fuzzyScore(q, k.tag) })).filter((x) => x.s).sort((a, b) => b.s - a.s).map((x) => x.k);
      else opts = opts.sort((a, b) => b.photos - a.photos);
      shown = opts.slice(0, 12);
      const exact = q && known.some((k) => k.tag.toLowerCase() === q.toLowerCase());
      const items = shown.map((k) => ({ label: k.tag, count: k.photos, value: k.tag }));
      if (q && !exact) items.push({ label: `Add "${q}"`, value: q, fresh: true });  // after the existing matches
      shown = items;
      hi = Math.min(hi, Math.max(0, items.length - 1));
      list.hidden = !items.length;  // always shown in the editor: hiding it on blur moved the buttons mid-click
      fill(list, ...items.map((it, i) => el('li', { class: 'tag-option' + (i === hi ? ' hi' : ''), role: 'option',
        onmousedown: (e) => { e.preventDefault(); pick(it.value); } },
        el('span', { class: 'tag-value', text: it.label }), it.fresh ? el('span', { class: 'tag-kind', text: 'new tag' }) : el('span', { class: 'chip-count', text: String(it.count) }))));
    }
    function pick(value) {
      const t = String(value || '').trim();
      if (!t) return;
      input.value = ''; hi = 0;
      apply([t], []);
    }
    input.addEventListener('input', () => { hi = 0; suggest(); });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        if (shown.length) { hi = (hi + (e.key === 'ArrowDown' ? 1 : -1) + shown.length) % shown.length; suggest(); }
      } else if (e.key === 'Enter' || e.key === ',') {
        e.preventDefault();
        if (!list.hidden && shown[hi]) pick(shown[hi].value); else pick(input.value);
      }
    });
    document.body.append(d);
    d.addEventListener('close', () => { d.remove(); if (changed && TagEditor.onChange) TagEditor.onChange(); });
    draw();
    suggest();
    d.showModal();
    input.focus();
  },
};

const Lightbox = {
  open(photos, p) {
    this.photos = photos.filter((x) => x.ready);
    this.i = this.photos.findIndex((x) => x.area === p.area && x.rel === p.rel);
    if (this.i < 0) return;
    this.dialog = $('[data-lightbox]');
    if (!this.dialog) return;
    if (!this.wired) {
      this.wired = true;
      $('[data-lightbox-close]', this.dialog).addEventListener('click', () => this.dialog.close());
      $('[data-lightbox-prev]', this.dialog).addEventListener('click', () => this.step(-1));
      $('[data-lightbox-next]', this.dialog).addEventListener('click', () => this.step(1));
      this.dialog.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowRight') this.step(1);
        if (e.key === 'ArrowLeft') this.step(-1);
      });
      // The page behind stays still while the viewer is open (no scrolling, no swipe-through).
      this.dialog.addEventListener('close', () => document.documentElement.classList.remove('locked'));
      // Swipe left/right for the next/previous photo, down to close. A tap steps by side.
      let start = null;
      let swiped = false;
      this.dialog.addEventListener('pointerdown', (e) => { start = { x: e.clientX, y: e.clientY }; swiped = false; });
      this.dialog.addEventListener('pointerup', (e) => {
        if (!start) return;
        const dx = e.clientX - start.x, dy = e.clientY - start.y;
        start = null;
        if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy)) { swiped = true; this.step(dx < 0 ? 1 : -1); }
        else if (dy > 90 && dy > Math.abs(dx)) { swiped = true; this.dialog.close(); }
      });
      this.dialog.addEventListener('pointercancel', () => { start = null; });
      $('[data-lightbox-img]', this.dialog).addEventListener('click', (e) => {
        if (swiped) { swiped = false; return; }
        const r = e.currentTarget.getBoundingClientRect();
        this.step(e.clientX > r.left + r.width / 2 ? 1 : -1);
      });
    }
    this.show();
    document.documentElement.classList.add('locked');
    if (!this.dialog.open) this.dialog.showModal();
  },
  step(d) {
    if (!this.photos.length) return;
    this.i = (this.i + d + this.photos.length) % this.photos.length;
    this.show();
  },
  show() {
    const p = this.photos[this.i];
    const img = $('[data-lightbox-img]', this.dialog);
    const ws = previewWidths(p);
    img.src = previewSrc(p, ws[ws.length - 1]);
    img.srcset = ws.map((w) => `${previewSrc(p, w)} ${w}w`).join(', ');
    img.sizes = '100vw';
    img.alt = p.name;
    const x = p.exif || {};
    const exif = [x.model, x.lens, x.focal_length && Math.round(x.focal_length) + ' mm', x.aperture && 'f/' + x.aperture,
      x.shutter && (x.shutter < 1 ? '1/' + Math.round(1 / x.shutter) : x.shutter) + ' s', x.iso && 'ISO ' + x.iso].filter(Boolean).join(' · ');
    fill($('[data-lightbox-info]', this.dialog), 
      el('span', { text: p.name }), el('span', { text: `${p.w} × ${p.h}` }), el('span', { text: fmtBytes(p.size) }),
      p.hdr ? el('span', { class: 'badge hdr', text: 'HDR' }) : null, exif ? el('span', { text: exif }) : null,
      el('span', { text: `${this.i + 1} / ${this.photos.length}` }),
      el('span', { class: 'lightbox-tags' },
        ...(p.tags || []).filter(([k]) => k === 'tag').map(([, t]) => el('span', { class: 'chip on', text: t })),
        el('button', { class: 'btn ghost small', type: 'button', onclick: async () => {
          await TagEditor.open([p]);
          const d = document.querySelector('dialog.tag-editor');
          if (d) d.addEventListener('close', () => { if (this.dialog.open) this.show(); });
        } }, (p.tags || []).some(([k]) => k === 'tag') ? 'Edit tags' : 'Add tags')));
  },
};

/* ----- selection bar --------------------------------------------------------------------------------- */

async function galleryOptions(select, exclude = '') {
  const { galleries } = await api('GET', '/api/galleries');
  const first = select.options[0];
  fill(select, first);
  for (const g of galleries) {
    if (g.rel === exclude) continue;
    select.append(el('option', { value: g.rel }, `${g.title} (${g.rel})`));
  }
  select.append(el('option', { value: '__new__' }, 'New gallery…'));
  return galleries;
}

function selectionBar(grid, { onDone, galleryRel = '', onCover } = {}) {
  const bar = $('[data-selbar]');
  TagEditor.onChange = onDone;
  const count = $('[data-selcount]');
  const target = $('[data-move-target]');
  galleryOptions(target, galleryRel).catch(fail);
  grid.onChange = (sel) => {
    bar.hidden = !sel.length;
    count.textContent = plural(sel.length, 'photo') + ' selected';
    const cover = $('[data-act="cover"]', bar);
    if (cover) cover.hidden = sel.length !== 1;
    const links = $('[data-act="links"]', bar);  // only photos the site publishes have an address
    if (links) links.hidden = !sel.some((p) => p.link);
  };
  bar.addEventListener('click', async (e) => {
    const act = e.target.closest('[data-act]')?.dataset.act;
    if (!act) return;
    const sel = grid.selectedPhotos();
    const photos = sel.map((p) => ({ area: p.area, rel: p.rel }));
    try {
      if (act === 'clear') { grid.clear(); return; }
      if (act === 'share') { ShareDialog.open({ photos: sel }); return; }
      if (act === 'tags') { TagEditor.open(sel); return; }
      if (act === 'links') {
        const urls = sel.filter((p) => p.link).map((p) => p.link);
        toast((await copyText(urls.join('\n'))) ? `Copied ${plural(urls.length, 'link')}` : "Couldn't copy: your browser blocked it", 'ok');
        return;
      }
      if (act === 'move') {
        let dest = target.value;
        if (!dest) { toast('Choose a gallery first.'); target.focus(); return; }
        if (dest === '__new__') {
          dest = await NewGallery.open();
          if (!dest) return;
        }
        const r = await api('POST', '/api/photos/move', { photos, to: { gallery: dest } });
        toast(`Moved ${plural(r.moved.length, 'photo')}` + (r.duplicates.length ? `; ${r.duplicates.length} already there (moved to Trash)` : ''), 'ok');
      } else if (act === 'inbox') {
        const r = await api('POST', '/api/photos/move', { photos, to: { inbox: true, label: 'Returned' } });
        toast(`${plural(r.moved.length, 'photo')} back in the Inbox`, 'ok');
      } else if (act === 'trash') {
        if (!(await confirmDialog(`Move ${plural(sel.length, 'photo')} to the Trash? You can restore them from the Inbox page until the Trash is emptied.`, 'Delete', true))) return;
        await api('POST', '/api/photos/trash', { photos });
        toast(`${plural(sel.length, 'photo')} moved to the Trash`, 'ok');
      } else if (act === 'cover') {
        if (onCover) await onCover(sel[0]);
        return;
      }
      grid.clear();
      target.value = '';
      if (onDone) await onDone();
      galleryOptions(target, galleryRel).catch(() => {});
    } catch (ex) { fail(ex); }
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && grid.selected.size && !document.querySelector('dialog[open]')) grid.clear();
    if ((e.key === 'a' && (e.metaKey || e.ctrlKey)) && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '')) {
      e.preventDefault();
      grid.selectAll(grid.shown);
    }
  });
}

const NewGallery = {
  open(defaults = {}) {
    const d = $('[data-new-gallery-dialog]') || this.inject();
    this.wire(d);
    const form = $('form', d);
    form.reset();
    if (defaults.title) form.elements.title.value = defaults.title;
    $('[data-error]', d).hidden = true;
    return new Promise((resolve) => {
      this.resolve = resolve;
      d.addEventListener('close', () => { if (this.resolve) { this.resolve(null); this.resolve = null; } }, { once: true });
      d.showModal();
    });
  },
  inject() {
    // Pages without the dialog in their template (Inbox) get a copy built here.
    const d = el('dialog', { class: 'modal', 'data-new-gallery-dialog': '' },
      el('form', { method: 'dialog', class: 'stack', 'data-new-gallery-form': '' },
        el('h2', { text: 'New gallery' }),
        el('label', {}, 'Title', el('input', { name: 'title', required: true, maxlength: 120, placeholder: 'Smith Wedding' })),
        el('label', {}, 'Folder', el('input', { name: 'rel', required: true, maxlength: 200, placeholder: 'clients/Smith Wedding', spellcheck: 'false' }),
          el('span', { class: 'hint', text: 'Inside the library. Use / for sub-folders.' })),
        el('fieldset', { class: 'radios' }, el('legend', { text: 'Visibility' }),
          el('label', {}, el('input', { type: 'radio', name: 'visibility', value: 'private', checked: true }), 'Private: only through shares'),
          el('label', {}, el('input', { type: 'radio', name: 'visibility', value: 'unlisted' }), 'Unlisted: on the site, but only for people with the link'),
          el('label', {}, el('input', { type: 'radio', name: 'visibility', value: 'public' }), 'Public: on the site and its home page')),
        el('div', { class: 'error', 'data-error': '', hidden: true }),
        el('div', { class: 'row end' }, el('button', { class: 'btn ghost', value: 'cancel', formnovalidate: true }, 'Cancel'),
          el('button', { class: 'btn primary', value: 'ok' }, 'Create'))));
    document.body.append(d);
    this.wire(d);
    return d;
  },
  wire(d) {
    if (d.dataset.wired) return;
    d.dataset.wired = '1';
    const form = $('form', d);
    let touched = false;
    form.elements.rel.addEventListener('input', () => { touched = true; });
    form.elements.title.addEventListener('input', () => { if (!touched) form.elements.rel.value = form.elements.title.value.replace(/[\\/]/g, ' ').trim(); });
    dialogForm(d, async (fd) => {
      const r = await api('POST', '/api/galleries', { title: fd.get('title'), rel: fd.get('rel'), visibility: fd.get('visibility') });
      const resolve = this.resolve;
      this.resolve = null;
      if (resolve) resolve(r.rel);
      return false;
    });
  },
};

/* ----- share dialog (gallery page and shares page) ----------------------------------------------------- */

const ShareDialog = {
  init(onSaved) {
    this.dialog = $('[data-share-dialog]');
    this.linkDialog = $('[data-link-dialog]');
    if (!this.dialog) return;
    this.onSaved = onSaved;
    const form = $('form', this.dialog);
    form.elements.expires.addEventListener('change', () => { $('[data-expiry-date]', this.dialog).hidden = form.elements.expires.value !== 'date'; });
    dialogForm(this.dialog, async (fd) => {
      const data = { title: fd.get('title'), note: fd.get('note'), downloads: fd.get('downloads'), preview: form.elements.preview.checked };
      let exp = fd.get('expires');
      if (exp === 'date') {
        exp = fd.get('date');
        if (!exp) throw new Error('Pick a date.');
      }
      if (exp) data.expires = exp;
      if (fd.get('password')) data.password = fd.get('password');
      let r;
      if (this.quick) {
        const name = String(fd.get('gallery_title') || '').trim();
        if (!name) throw new Error('Give the new gallery a name.');
        r = await api('POST', '/api/quickshare', { ...data, gallery_title: name, rel: String(fd.get('rel') || '').trim(),
          photos: this.quick.map((p) => ({ area: p.area, rel: p.rel })) });
        toast(`${plural(r.moved.moved.length, 'photo')} moved to ${r.gallery}`, 'ok');
        this.showLink(r.share, true);
      } else if (this.editing) {
        if (fd.get('remove_password')) data.remove_password = true;
        r = await api('PATCH', `/api/shares/${encodeURIComponent(this.editing.id)}`, data);
        toast('Share updated', 'ok');
      } else {
        data.gallery = fd.get('gallery');
        r = await api('POST', '/api/shares', data);
        this.showLink(r.share, true);
      }
      if (r.job) toast('Uploading the share to the bucket…');
      else if (!this.s3) toast("Saved. S3 isn't set up, so nothing was uploaded yet.");
      if (this.onSaved) this.onSaved(r.share);
      return false;
    });
    if (this.linkDialog) {
      const mail = $('[data-email-link]', this.linkDialog);
      if (mail) mail.addEventListener('click', () => { this.linkDialog.close(); emailShare(this.linkShare); });
      $('[data-copy-link]', this.linkDialog).addEventListener('click', async () => {
        const input = $('[data-link-input]', this.linkDialog);
        toast((await copyText(input.value, input)) ? 'Link copied' : 'Select the link and copy it', 'ok');
      });
    }
  },
  async open({ share = null, gallery = '', photos = null } = {}) {
    const form = $('form', this.dialog);
    form.reset();
    $('[data-error]', this.dialog).hidden = true;
    $('[data-expiry-date]', this.dialog).hidden = true;
    this.editing = share;
    this.quick = photos;  // quick share: these Inbox photos become a new private gallery
    $('[data-share-heading]', this.dialog).textContent = share ? 'Edit share' : photos ? 'Share these photos' : 'Share with a client';
    $('[data-share-gallery-row]', this.dialog).hidden = !!share || !!gallery || !!photos;
    const quickRows = $('[data-quick-rows]', this.dialog);
    if (quickRows) {
      quickRows.hidden = !photos;
      if (photos) {
        $('[data-quick-count]', this.dialog).textContent = `${plural(photos.length, 'photo')} from the Inbox go into a new private gallery, and you get a share link for it.`;
        const rel = $('[data-quick-rel]', this.dialog);
        rel.placeholder = 'shared/…';
        form.elements.gallery_title.oninput = () => { rel.placeholder = 'shared/' + slugify(form.elements.gallery_title.value); };
        form.elements.title.placeholder = '(the gallery name)';
        form.elements.expires.options[0].textContent = 'Site default';
        this.dialog.showModal();
        form.elements.gallery_title.focus();
        return;
      }
      form.elements.title.placeholder = '(the gallery title)';
    }
    $('[data-remove-password]', this.dialog).hidden = !(share && share.password);
    form.elements.password.placeholder = share && share.password ? 'Leave empty to keep the current one' : 'Link alone opens it';
    const select = $('[data-share-gallery]', this.dialog);
    if (!share) {
      const { galleries } = await api('GET', '/api/galleries');
      fill(select, ...galleries.map((g) => el('option', { value: g.rel }, `${g.title} (${g.rel})`)));
      if (gallery) select.value = gallery;
      if (!galleries.length) { toast('Make a gallery first.', 'error'); return; }
    } else {
      form.elements.title.value = share.title;
      form.elements.note.value = share.note;
      form.elements.downloads.value = share.downloads;
      form.elements.preview.checked = !!share.preview;
      form.elements.expires.value = '';
      form.elements.expires.options[0].textContent = 'Keep: ' + (share.expires ? fmtDate(share.expires) : 'never');
    }
    if (!share) form.elements.expires.options[0].textContent = 'Site default';
    this.dialog.showModal();
  },
  showLink(share, fresh = false) {
    if (!this.linkDialog) return;
    this.linkShare = share;
    const mail = $('[data-email-link]', this.linkDialog);
    if (mail) mail.hidden = !EMAIL_ON || !share.full_url;
    $('[data-link-input]', this.linkDialog).value = share.url;
    $('[data-link-pw]', this.linkDialog).hidden = !share.password;
    $('[data-link-note]', this.linkDialog).textContent = (fresh ? 'Created. ' : '') +
      (share.full_url ? '' : 'Set base_url in site.yaml to get a full https:// link. ') +
      'You can show this link again from the Shares page.';
    this.linkDialog.showModal();
    $('[data-link-input]', this.linkDialog).select();
  },
};

/* ----- email a share's link ------------------------------------------------------------------------------ */

const EMAIL_ON = document.body.hasAttribute('data-email');

function emailShare(sh) {
  const to = el('input', { name: 'to', type: 'text', inputmode: 'email', autocomplete: 'email', required: true,
    placeholder: 'client@example.com, another@example.com' });
  const msg = el('textarea', { name: 'message', rows: '4', maxlength: '4000', placeholder: 'A note for them (optional)' });
  const err = el('div', { class: 'error', hidden: true });
  const send = el('button', { class: 'btn primary', value: 'ok' }, 'Send');
  const d = el('dialog', { class: 'modal' },
    el('form', { method: 'dialog', class: 'stack' },
      el('h2', { text: 'Email the link' }),
      el('p', { class: 'muted', text: `"${sh.title || sh.gallery}": each person gets their own email with the full link.` +
        (sh.password ? ' The password is not included: send it separately.' : '') }),
      el('label', {}, 'To', to), el('label', {}, 'Message', msg), err,
      el('div', { class: 'row end' }, el('button', { class: 'btn ghost', value: 'cancel', formnovalidate: true }, 'Cancel'), send)));
  document.body.append(d);
  d.addEventListener('close', () => d.remove());
  $('form', d).addEventListener('submit', async (e) => {
    if (e.submitter && e.submitter.value === 'cancel') return;
    e.preventDefault();
    send.disabled = true; err.hidden = true; send.textContent = 'Sending…';
    try {
      const r = await api('POST', `/api/shares/${encodeURIComponent(sh.id)}/email`, { to: to.value, message: msg.value });
      toast(`Sent to ${r.sent.join(', ')}`, 'ok');
      d.close();
    } catch (ex) {
      err.textContent = ex.message; err.hidden = false;
    } finally { send.disabled = false; send.textContent = 'Send'; }
  });
  d.showModal();
  to.focus();
}

// Settings → Email: send a test message with the saved settings.
function emailTest() {
  const to = el('input', { type: 'text', inputmode: 'email', placeholder: 'you@example.com', 'aria-label': 'Send a test to' });
  return el('div', { class: 'row wrap' }, to, el('button', { class: 'btn', type: 'button', onclick: async (e) => {
    e.target.disabled = true;
    try {
      const r = await api('POST', '/api/email/test', { to: to.value });
      toast(`Test sent to ${r.sent.join(', ')}`, 'ok');
    } catch (ex) { fail(ex); } finally { e.target.disabled = false; }
  } }, 'Send a test'));
}

function shareCard(sh, { onChange, showGallery = true } = {}) {
  const ended = sh.status !== 'active';
  const facts = [
    showGallery ? el('span', {}, 'Gallery: ', el('a', { href: '/gallery?rel=' + encodeURIComponent(sh.gallery), text: sh.gallery })) : null,
    el('span', { text: sh.status === 'revoked' ? `Revoked ${fmtDate(sh.revoked)}` : (sh.expires ? `${sh.status === 'expired' ? 'Expired' : 'Expires'} ${fmtDate(sh.expires)}` : 'Never expires') }),
    el('span', { text: sh.password ? 'Password' : 'Link only' }),
    el('span', { text: { default: 'Downloads: default', yes: 'Downloads allowed', no: 'No downloads' }[sh.downloads] }),
    sh.preview ? el('span', { text: 'Link preview: title + cover' }) : null,
    el('span', { text: 'Created ' + fmtDate(sh.created) }),
  ];
  const actions = ended ? [] : [
    el('button', { class: 'btn small', type: 'button', onclick: async (e) => {
      toast((await copyText(sh.url)) ? 'Link copied' : 'Use "Show link" to copy it', 'ok');
      e.target.blur();
    } }, 'Copy link'),
    el('button', { class: 'btn small ghost', type: 'button', onclick: () => ShareDialog.showLink(sh) }, 'Show link'),
    EMAIL_ON ? el('button', { class: 'btn small ghost', type: 'button', onclick: () => emailShare(sh) }, 'Email') : null,
    el('button', { class: 'btn small ghost', type: 'button', onclick: () => ShareDialog.open({ share: sh }) }, 'Edit'),
    el('button', { class: 'btn small danger', type: 'button', onclick: async () => {
      if (!(await confirmDialog(`Revoke "${sh.title || sh.gallery}"? Its files are deleted from the bucket and the link stops working. This can't be undone.`, 'Revoke', true))) return;
      try {
        const r = await api('POST', `/api/shares/${encodeURIComponent(sh.id)}/revoke`, {});
        toast(r.job ? 'Revoked. Removing its files from the bucket…' : 'Revoked. Publish to remove its files.', 'ok');
        if (onChange) onChange();
      } catch (ex) { fail(ex); }
    } }, 'Revoke'),
  ];
  return el('div', { class: 'card share' + (ended ? ' ended' : '') },
    el('div', { class: 'top' }, el('span', { class: 'title', text: sh.title || sh.gallery }),
      el('span', { class: 'badge ' + sh.status, text: sh.status })),
    sh.note ? el('div', { class: 'muted', text: sh.note }) : null,
    el('div', { class: 'facts' }, facts),
    actions.length ? el('div', { class: 'actions' }, actions) : null);
}

/* ----- pages ----------------------------------------------------------------------------------------------- */

const Pages = {};

Pages.inbox = () => {
  const grid = new PhotoGrid();
  const batchesBox = $('[data-batches]');
  let data = null;
  let pollTimer = null;

  async function load() {
    try {
      data = await api('GET', '/api/inbox');
    } catch (e) { fail(e); return; }
    renderIngest(data.ingest);
    renderTrash(data.trash);
    const all = data.batches.flatMap((b) => b.photos);
    grid.set(all);
    tagbar.update(all);
    tagBox.hidden = !all.length;
    render();
    clearTimeout(pollTimer);
    if (all.some((p) => !p.ready && !p.error)) pollTimer = setTimeout(load, 2500);
  }

  // Draws the batches through the tag filters and sort; called on every load and every filter change.
  function render() {
    if (!data) return;
    const shown = [];
    if (!data.batches.length) {
      fill(batchesBox, el('div', { class: 'empty' }, 'The Inbox is empty. Upload photos or drop them in the ingest folder.'));
    } else {
      const waiting = data.batches.filter((b) => b.folder);
      const bulk = waiting.length >= 2 ? allFoldersBar(waiting) : null;
      const sections = data.batches.map((b) => {
        const v = grid.view(b.photos);
        if (!v.length) return null;
        return b.folder ? folderSection(b, v, shown) : batchSection(b, v, shown);
      }).filter(Boolean);
      fill(batchesBox, ...(sections.length ? [bulk, ...sections].filter(Boolean) : [el('div', { class: 'empty' }, 'No photos match these tags.')]));
    }
    grid.shown = shown;
    selectEverything.hidden = !shown.length;
    selectEverything.title = tagbar.filtering ? 'Selects the photos the filters show' : '';
    grid.prune();
    grid.refreshSelection();
  }

  // ----- making galleries from Inbox photos -----
  // A folder from the ingest folder is one Inbox group that keeps its subfolders. "Make galleries…" opens
  // a dialog that says exactly which photos it will use (the selected ones, else all of them) and, when
  // they come from more than one folder, asks: one gallery per folder (names editable) or all in one.
  const openFolders = new Set();   // folder groups that are open
  // the name to suggest for a group: "2026-12-09 10.30 From Smith Wedding" -> "Smith Wedding"
  // (a second group in the same minute is "2026-12-09 10-2.30 …")
  const labelOf = (name) => name.replace(/^\d{4}-\d{2}-\d{2} \d{2}(-\d+)?\.\d{2} /, '').replace(/^From /, '')
    .replace(/^(Upload|Ingest|Returned)$/, '');

  // items: [{ p: photo, key: its folder, path: how to show that folder, name: suggested gallery name }]
  function galleryDialog(items, { scopeText, oneName }) {
    const sel = items.filter((it) => grid.selected.has(grid.id(it.p)));
    const use = sel.length ? sel : items;
    const groups = [];
    for (const it of use) {
      let g = groups.find((x) => x.key === it.key);
      if (!g) groups.push(g = { key: it.key, path: it.path, name: it.name, photos: [] });
      g.photos.push(it.p);
    }
    const many = groups.length > 1;
    const vis = el('select', { 'aria-label': 'Who can see them' },
      el('option', { value: 'private' }, 'Private'), el('option', { value: 'unlisted' }, 'Unlisted'), el('option', { value: 'public' }, 'Public'));
    const err = el('p', { class: 'error', hidden: true });
    const go = el('button', { class: 'btn primary', type: 'submit' });
    const oneInput = el('input', { value: oneName || (groups[0] && groups[0].name) || '', maxlength: 120, 'aria-label': 'Gallery name', required: !many });
    const rows = groups.map((g) => {
      const on = el('input', { type: 'checkbox', checked: true, 'aria-label': 'Make this gallery' });
      const name = el('input', { value: g.name, maxlength: 120, 'aria-label': `Name for ${g.path}` });
      on.addEventListener('change', () => { name.disabled = !on.checked; update(); });
      return { g, on, name, row: el('label', { class: 'gd-row' }, on,
        el('span', { class: 'gd-path' }, el('span', { text: g.path }), el('span', { class: 'muted', text: plural(g.photos.length, 'photo') })), name) };
    });
    const perFolder = el('input', { type: 'radio', name: 'gd-mode', value: 'folders', checked: true });
    const allInOne = el('input', { type: 'radio', name: 'gd-mode', value: 'one' });
    const list = el('div', { class: 'gd-rows' }, ...rows.map((r) => r.row));
    const oneBox = el('label', { class: 'gd-one' }, 'Gallery name', oneInput);
    function update() {
      const mode = !many || allInOne.checked ? 'one' : 'folders';
      list.hidden = mode !== 'folders';
      oneBox.hidden = mode !== 'one';
      const n = rows.filter((r) => r.on.checked).length;
      go.textContent = mode === 'one' ? 'Create gallery' : `Create ${plural(n, 'gallery', 'galleries')}`;
      go.disabled = mode === 'folders' && !n;
    }
    perFolder.addEventListener('change', update);
    allInOne.addEventListener('change', update);
    const total = use.length;
    const d = el('dialog', { class: 'modal gallery-dialog' },
      el('form', { class: 'stack', onsubmit: async (e) => {
        e.preventDefault();
        if (e.submitter && e.submitter.value === 'cancel') { d.close(); return; }
        const one = !many || allInOne.checked;
        const galleries = one ? [{ title: oneInput.value.trim(), photos: use.map((it) => it.p.rel) }]
          : rows.filter((r) => r.on.checked).map((r) => ({ title: r.name.value.trim(), photos: r.g.photos.map((p) => p.rel) }));
        if (galleries.some((g) => !g.title)) { err.textContent = 'Every gallery needs a name.'; err.hidden = false; return; }
        go.disabled = true;
        try {
          const r = await api('POST', '/api/inbox/galleries', { visibility: vis.value, galleries });
          d.close();
          toast(r.galleries.length === 1 ? `Gallery “${r.galleries[0].title}” created with ${plural(r.moved.length, 'photo')}`
            : `${plural(r.galleries.length, 'gallery', 'galleries')} created with ${plural(r.moved.length, 'photo')}`, 'ok');
          grid.clear();
          load();
        } catch (ex) { err.textContent = ex.message; err.hidden = false; go.disabled = false; }
      } },
        el('h2', { text: many ? 'Make galleries' : 'Make a gallery' }),
        el('p', { class: 'gd-scope', text: sel.length ? `Your ${plural(total, 'selected photo')}` + (many ? `, from ${plural(groups.length, 'folder')}.` : '.')
          : scopeText + (many ? `: ${plural(total, 'photo')} in ${plural(groups.length, 'folder')}.` : `: ${plural(total, 'photo')}.`) }),
        many ? el('div', { class: 'gd-modes' },
          el('label', { class: 'check' }, perFolder, 'One gallery per folder, named after it'),
          el('label', { class: 'check' }, allInOne, 'All in one gallery')) : null,
        many ? list : null, oneBox,
        el('label', { class: 'gd-vis' }, 'Who can see them', vis),
        err,
        el('div', { class: 'row end' },
          el('button', { class: 'btn ghost', type: 'submit', value: 'cancel', formnovalidate: true }, 'Cancel'), go)));
    document.body.append(d);
    d.addEventListener('close', () => d.remove());
    update();
    d.showModal();
  }

  // a folder group's photos as dialog items; `under` limits them to one subfolder and what's inside it
  function folderItems(b, v, under) {
    return v.filter((p) => !under || p.sub === under || (p.sub || '').startsWith(under + '/')).map((p) => ({
      p, key: b.name + '|' + (p.sub || ''),
      path: [b.folder, ...(p.sub ? p.sub.split('/') : [])].join(' / '),
      name: p.sub ? p.sub.split('/').pop() : b.folder,
    }));
  }

  function photoCount(v, all) {
    const bytes = v.reduce((n, p) => n + p.size, 0);
    const count = v.length < all.length ? `${v.length} of ${plural(all.length, 'photo')}` : plural(v.length, 'photo');
    return `${count} · ${fmtBytes(bytes)}`;
  }

  // An ordinary group (an upload, the Ingest batch, a day)
  function batchSection(b, v, shown) {
    shown.push(...v);
    const g = el('div', { class: 'grid' });
    grid.renderInto(g, v);
    return el('section', { class: 'batch' },
      el('div', { class: 'batch-head' }, el('h2', { text: b.name || 'Loose in the Inbox folder' }),
        el('span', { class: 'muted', text: photoCount(v, b.photos) }),
        el('button', { class: 'btn ghost small', type: 'button', onclick: () => grid.selectAll(v) }, 'Select all'),
        b.name ? el('button', { class: 'btn small', type: 'button', onclick: () => galleryDialog(
          v.map((p) => ({ p, key: b.name, path: b.name, name: labelOf(b.name) })),
          { scopeText: 'All the photos in this group', oneName: labelOf(b.name) }) }, 'Make gallery…') : null),
      g);
  }

  function folderSection(b, v, shown) {
    const open = openFolders.has(b.name);
    if (open) shown.push(...v);
    const subs = [...new Set(v.map((p) => p.sub || ''))].sort((x, y) => (x === '' ? -1 : y === '' ? 1 : x.localeCompare(y)));
    const nested = subs.some((s) => s);
    const folders = new Set(b.photos.map((p) => p.sub || '')).size;
    const head = el('div', { class: 'batch-head' },
      el('span', { class: 'badge', text: 'Folder' }), el('h2', { text: b.folder }),
      el('span', { class: 'muted', text: photoCount(v, b.photos) + (folders > 1 ? ` · ${plural(folders, 'folder')}` : '') }),
      open ? el('button', { class: 'btn ghost small', type: 'button', onclick: () => grid.selectAll(v) }, 'Select all') : null,
      el('button', { class: 'btn primary small', type: 'button', onclick: () => galleryDialog(folderItems(b, v),
        { scopeText: 'All the photos in this folder', oneName: b.folder }) }, folders > 1 ? 'Make galleries…' : 'Make gallery…'),
      el('button', { class: 'btn small', type: 'button', 'aria-expanded': String(open), onclick: () => {
        if (open) openFolders.delete(b.name); else openFolders.add(b.name);
        render();
      } }, open ? 'Close folder' : 'Open folder'));
    let body;
    if (!open) {
      body = el('button', { class: 'folder-peek', type: 'button', 'aria-label': `Open the folder (${plural(v.length, 'photo')})`,
        onclick: () => { openFolders.add(b.name); render(); } },
        ...v.slice(0, 6).map((p) => p.ready ? el('img', { src: previewSrc(p, 400), alt: '', loading: 'lazy', decoding: 'async' }) : el('span', { class: 'folder-peek-blank' })),
        v.length > 6 ? el('span', { class: 'folder-peek-more', text: `+${v.length - 6}` }) : null);
    } else if (!nested) {
      body = el('div', { class: 'grid' });
      grid.renderInto(body, v);
    } else {
      body = el('div', { class: 'subfolders' }, ...subs.map((sub) => {
        const sv = v.filter((p) => (p.sub || '') === sub);
        const g = el('div', { class: 'grid' });
        grid.renderInto(g, sv);
        return el('section', { class: 'subfolder' },
          el('div', { class: 'batch-head' },
            el('h3', {}, [b.folder, ...(sub ? sub.split('/') : [])].join(' / ')),
            el('span', { class: 'muted', text: photoCount(sv, b.photos.filter((p) => (p.sub || '') === sub)) }),
            el('button', { class: 'btn ghost small', type: 'button', onclick: () => grid.selectAll(sv) }, 'Select all'),
            sub ? el('button', { class: 'btn small', type: 'button', onclick: () => galleryDialog(folderItems(b, v, sub),
              { scopeText: `All the photos in ${sub.split('/').pop()}`, oneName: sub.split('/').pop() }) }, 'Make gallery…') : null),
          g);
      }));
    }
    return el('section', { class: 'batch folder-batch' }, head, body);
  }

  // Several folders waiting: one dialog for all of them.
  function allFoldersBar(folders) {
    const photos = folders.flatMap((b) => grid.view(b.photos));
    return el('div', { class: 'folders-bar' },
      el('span', { class: 'grow', text: `${plural(folders.length, 'folder')} from the ingest folder (${plural(photos.length, 'photo')})` }),
      el('button', { class: 'btn primary small', type: 'button', onclick: () => galleryDialog(
        folders.flatMap((b) => folderItems(b, grid.view(b.photos))), { scopeText: 'All the photos in these folders', oneName: '' }) }, 'Make galleries…'));
  }

  function renderIngest(ing) {
    const box = $('[data-ingest]');
    if (!ing.configured) {
      fill(box, el('span', { class: 'grow muted', text: 'No ingest folder. Set INGEST_DIR on the container to have new photos dropped there brought in automatically.' }));
      return;
    }
    const last = ing.last || {};
    const parts = [`${ing.mode === 'copy' ? 'Copies' : 'Moves'} new photos from `, el('code', { text: ing.folder })];
    const info = ing.error ? el('span', { class: 'error', text: ing.error })
      : el('span', { class: 'muted', text: !ing.enabled ? 'Paused (Settings)' : `Checked ${fmtAgo(ing.last_run)}` +
        (last.added ? ` · ${last.added} added` : '') + (last.duplicates ? ` · ${last.duplicates} already in the library` : '') +
        (last.waiting ? ` · ${last.waiting} still arriving` : '') + (last.skipped ? ` · ${plural(last.skipped, 'other file')} left there` : '') });
    fill(box, el('span', { class: 'grow' }, ...parts), info,
      el('button', { class: 'btn small', type: 'button', disabled: !ing.enabled, onclick: async () => {
        try { await api('POST', '/api/ingest/run', {}); toast('Checking the ingest folder…'); setTimeout(load, 2500); } catch (e) { fail(e); }
      } }, 'Check now'));
  }

  function renderTrash(t) {
    const box = $('[data-trash]');
    box.hidden = !t.photos;
    if (!t.photos) return;
    fill(box, el('span', { class: 'grow', text: `Trash: ${plural(t.photos, 'photo')} (${fmtBytes(t.bytes)})` }),
      el('button', { class: 'btn small', type: 'button', onclick: async () => {
        try { const r = await api('POST', '/api/trash/restore', {}); toast(`${plural(r.moved.length, 'photo')} restored to the Inbox`, 'ok'); load(); } catch (e) { fail(e); }
      } }, 'Restore all to Inbox'),
      el('button', { class: 'btn small danger', type: 'button', onclick: async () => {
        if (!(await confirmDialog(`Permanently delete ${plural(t.photos, 'photo')} in the Trash? This can't be undone.`, 'Empty Trash', true))) return;
        try { await api('POST', '/api/trash/empty', {}); toast('Trash emptied', 'ok'); load(); } catch (e) { fail(e); }
      } }, 'Empty Trash'));
  }

  selectionBar(grid, { onDone: load });
  ShareDialog.init(() => { grid.clear(); load(); });
  const tagBox = $('[data-tagbar]');
  const tagbar = new TagBar(tagBox, { defaultSort: 'Inbox order', onChange: render });
  grid.tagbar = tagbar;
  // One button for the whole Inbox (every batch, or every photo the filters show); it turns into "Select none".
  const selectEverything = $('[data-select-everything]');
  const barChange = grid.onChange;
  grid.onChange = (sel) => {
    barChange(sel);
    selectEverything.textContent = sel.length && sel.length === grid.shown.length ? 'Select none' : 'Select all';
  };
  selectEverything.addEventListener('click', () => grid.selectAll(grid.shown));
  Uploader.init({ onBatchDone: load, maxMb: () => (data ? data.max_upload_mb : 2048), formats: () => (data ? data.formats : null) });
  load();
};

const Uploader = {
  init({ onBatchDone, maxMb, formats }) {
    this.onBatchDone = onBatchDone;
    this.maxMb = maxMb;
    this.formats = formats;
    this.box = $('[data-uploads]');
    const input = $('#file-input');
    input.addEventListener('change', () => { this.add([...input.files]); input.value = ''; });
    const zone = $('[data-dropzone]');
    let depth = 0;
    window.addEventListener('dragenter', (e) => { if (e.dataTransfer?.types?.includes('Files')) { depth++; zone.hidden = false; } });
    window.addEventListener('dragleave', () => { depth = Math.max(0, depth - 1); if (!depth) zone.hidden = true; });
    window.addEventListener('dragover', (e) => { if (e.dataTransfer?.types?.includes('Files')) e.preventDefault(); });
    window.addEventListener('drop', (e) => {
      if (!e.dataTransfer?.files?.length) return;
      e.preventDefault();
      depth = 0;
      zone.hidden = true;
      this.add([...e.dataTransfer.files]);
    });
    window.addEventListener('beforeunload', (e) => { if (this.busy) { e.preventDefault(); e.returnValue = ''; } });
  },
  async add(files) {
    const fmt = this.formats() || { extensions: ['.jpg', '.jpeg'], labels: 'JPEG' };
    const jpegs = files.filter((f) => fmt.extensions.some((ext) => f.name.toLowerCase().endsWith(ext)));
    const skipped = files.length - jpegs.length;
    if (skipped) toast(`${plural(skipped, 'file')} skipped: only photos (${fmt.labels}) can be imported. Raw files aren't supported.`, 'error');
    if (!jpegs.length) return;
    const limit = this.maxMb() * 1024 * 1024;
    const tooBig = jpegs.filter((f) => f.size > limit);
    if (tooBig.length) toast(`${plural(tooBig.length, 'file')} over the ${this.maxMb()} MB limit skipped.`, 'error');
    const todo = jpegs.filter((f) => f.size <= limit);
    if (!todo.length) return;
    let batch;
    try { batch = (await api('POST', '/api/inbox/batches', { label: 'Upload' })).batch; } catch (e) { fail(e); return; }
    this.busy = true;
    this.box.hidden = false;
    const rows = todo.map((f) => {
      const bar = el('i');
      const state = el('span', { class: 'state muted', text: 'Waiting' });
      const row = el('div', { class: 'upload-row' }, el('span', { class: 'name', text: f.name }), el('div', { class: 'bar' }, bar), state);
      this.box.append(row);
      return { f, bar, state, row };
    });
    const results = { added: 0, duplicate: 0, failed: 0 };
    let next = 0;
    const worker = async () => {
      while (next < rows.length) {
        const r = rows[next++];
        try {
          const res = await this.send(r, batch);
          results[res.status] = (results[res.status] || 0) + 1;
          r.state.textContent = res.status === 'duplicate' ? `Already in ${res.existing}` : 'Done';
          r.bar.style.width = '100%';
          setTimeout(() => r.row.remove(), res.status === 'duplicate' ? 8000 : 1500);
        } catch (e) {
          results.failed++;
          r.state.textContent = e.message;
          r.state.className = 'state error';
        }
      }
    };
    await Promise.all([worker(), worker()]);  // two at a time: keeps the pipe full without starving the NAS
    this.busy = false;
    toast(`Uploaded ${plural(results.added, 'photo')}` + (results.duplicate ? `, ${results.duplicate} already in the library` : '') +
      (results.failed ? `, ${results.failed} failed` : ''), results.failed ? 'error' : 'ok');
    setTimeout(() => { if (!this.box.children.length) this.box.hidden = true; }, 9000);
    if (this.onBatchDone) this.onBatchDone();
  },
  send(r, batch) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      const q = new URLSearchParams({ name: r.f.name });
      if (batch) q.set('batch', batch);
      xhr.open('PUT', '/api/upload?' + q.toString());
      xhr.setRequestHeader('X-CSRF-Token', CSRF);
      xhr.setRequestHeader('Content-Type', 'application/octet-stream');
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) {
          r.bar.style.width = (100 * e.loaded / e.total).toFixed(1) + '%';
          r.state.textContent = `${fmtBytes(e.loaded)} / ${fmtBytes(e.total)}`;
        }
      };
      xhr.onload = () => {
        let body = {};
        try { body = JSON.parse(xhr.responseText); } catch (e) { /* not JSON */ }
        if (xhr.status >= 200 && xhr.status < 300) resolve(body);
        else reject(new Error(body.error || `Upload failed (${xhr.status})`));
      };
      xhr.onerror = () => reject(new Error('Connection lost'));
      r.state.textContent = 'Uploading';
      xhr.send(r.f);
    });
  },
};

Pages.galleries = () => {
  const box = $('[data-galleries]');
  const d = $('[data-new-gallery-dialog]');
  NewGallery.wire(d);
  $('[data-new-gallery]').addEventListener('click', async () => {
    const rel = await NewGallery.open();
    if (rel) location.href = '/gallery?rel=' + encodeURIComponent(rel);
  });
  api('GET', '/api/galleries').then(({ galleries }) => {
    if (!galleries.length) {
      fill(box, el('div', { class: 'empty' }, 'No galleries yet. Make one, then move photos into it from the Inbox.'));
      return;
    }
    fill(box, ...galleries.map((g) => el('a', { class: 'gcard', href: '/gallery?rel=' + encodeURIComponent(g.rel) },
      el('div', { class: 'cover' }, g.cover && g.cover.ready
        ? el('img', { src: previewSrc(g.cover, 400), srcset: previewWidths(g.cover).filter((w) => w <= 1200).map((w) => `${previewSrc(g.cover, w)} ${w}w`).join(', '), sizes: '300px', alt: '', loading: 'lazy' })
        : el('span', { text: g.photos ? 'Preparing…' : 'Empty' })),
      el('div', { class: 'meta' }, el('span', { class: 'title', text: g.title }),
        el('span', { class: 'sub' }, el('span', { class: 'badge ' + g.visibility, text: g.visibility }), plural(g.photos, 'photo'),
          g.photos ? el('span', { text: fmtBytes(g.bytes) }) : null,
          g.shares ? el('span', { text: plural(g.shares, 'share') }) : null),
        el('span', { class: 'sub mono', text: g.rel })))));
  }).catch((e) => fill(box, el('div', { class: 'notice error', text: e.message })));
};

Pages.gallery = () => {
  let rel = document.body.dataset.rel;
  const form = $('[data-settings-form]');
  let current = null;
  const grid = new PhotoGrid({ draggable: true, onReorder: async (photos) => {
    if (current) current.photos = photos;
    renderGrid();
    try {
      const r = await api('POST', '/api/gallery/order?rel=' + encodeURIComponent(rel), { names: photos.map((p) => p.name) });
      form.elements.sort.value = r.settings.sort;
      $('[data-order-hint]').textContent = 'Manual order saved.';
    } catch (e) { fail(e); load(); }
  } });

  const tagBox = $('[data-tagbar]');
  const tagbar = new TagBar(tagBox, { defaultSort: 'Gallery order', onChange: renderGrid });
  grid.tagbar = tagbar;

  async function load() {
    let g;
    try { g = await api('GET', '/api/gallery?rel=' + encodeURIComponent(rel)); } catch (e) {
      fill($('[data-grid]'), el('div', { class: 'notice error', text: e.message }));
      return;
    }
    current = g;
    document.title = `${g.title} · I-Mage admin`;
    $('[data-title]').textContent = g.title;
    $('[data-crumb]').textContent = g.rel;
    const pub = $('[data-public-link]');
    pub.hidden = !g.public_url;
    if (g.public_url) pub.href = g.public_url;
    if (!form.dataset.dirty) {
      const fe = form.elements;
      fe.title.value = g.settings.title;
      fe.description.value = g.settings.description;
      fe.sort.value = g.settings.sort;
      fe.downloads.value = g.settings.downloads;
      fe.watermark.checked = !!g.settings.watermark;
      fe.lifecycle.value = g.settings.lifecycle;
      fe.grace_days.value = g.settings.grace_days === null ? '' : g.settings.grace_days;
      fe.archive_on.value = g.settings.archive_on || '';
      for (const r of fe.visibility) r.checked = r.value === g.settings.visibility;
    }
    $('[data-rename-form]').elements.to.value = g.rel;
    $('[data-zip-link]').href = '/api/gallery/zip?rel=' + encodeURIComponent(g.rel);
    $('[data-zip-link]').hidden = !g.photos.length;
    $('[data-lifecycle-status]').textContent = lifecycleText(g.lifecycle, g.archive_dir);
    grid.cover = g.cover;
    grid.set(g.photos);
    tagbar.update(g.photos);
    tagBox.hidden = !g.photos.length;
    renderGrid();
    renderShares(g.shares);
    if (g.photos.some((p) => !p.ready && !p.error)) setTimeout(load, 2500);
  }

  // The grid through the tag filters and sort. Reordering by drag only makes sense in the gallery's own order.
  function renderGrid() {
    const g = current;
    if (!g) return;
    const v = grid.view(g.photos);
    grid.shown = v;
    grid.reorderable = tagbar.sort === 'default';
    const count = plural(g.photos.length, 'photo') + (g.photos.length ? ' · ' + fmtBytes(g.bytes) : '');
    $('[data-photo-count]').textContent = v.length < g.photos.length ? `${v.length} shown of ${count}` : count;
    $('[data-order-hint]').textContent = g.photos.length < 2 ? ''
      : grid.reorderable ? 'Drag photos to reorder them.' : 'Sorted for viewing; choose "Gallery order" to drag photos.';
    if (!g.photos.length) fill($('[data-grid]'), el('div', { class: 'empty' }, 'No photos yet. Move some here from the Inbox.'));
    else if (!v.length) fill($('[data-grid]'), el('div', { class: 'empty' }, 'No photos match these tags.'));
    else grid.renderInto($('[data-grid]'), v);
    grid.prune();
    grid.refreshSelection();
  }

  function renderShares(shares) {
    const box = $('[data-gallery-shares]');
    const active = shares.filter((s) => s.status === 'active');
    fill(box, el('h2', { text: 'Shares' }),
      active.length ? el('div', { class: 'list' }, active.map((s) => shareCard(s, { onChange: load, showGallery: false })))
        : el('p', { class: 'muted', text: 'No active shares. "Share with a client" makes a private, encrypted link.' }),
      shares.length > active.length ? el('a', { href: '/shares', class: 'hint', text: `${shares.length - active.length} ended (see Shares)` }) : null);
  }

  form.addEventListener('input', () => { form.dataset.dirty = '1'; });
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(form);
    try {
      await api('PATCH', '/api/gallery?rel=' + encodeURIComponent(rel), { settings: {
        title: fd.get('title'), description: fd.get('description'), visibility: fd.get('visibility'),
        sort: fd.get('sort'), downloads: fd.get('downloads'), watermark: form.elements.watermark.checked,
        lifecycle: fd.get('lifecycle'), archive_on: fd.get('archive_on'),
        grace_days: fd.get('grace_days') === '' ? null : Number(fd.get('grace_days')) } });
      delete form.dataset.dirty;
      const s = $('[data-saved]');
      s.hidden = false;
      setTimeout(() => { s.hidden = true; }, 2500);
      load();
    } catch (ex) { fail(ex); }
  });
  $('[data-rename-form]').addEventListener('submit', async (e) => {
    e.preventDefault();
    const to = e.target.elements.to.value.trim();
    if (!to || to === rel) return;
    try {
      const r = await api('POST', '/api/gallery/rename?rel=' + encodeURIComponent(rel), { to });
      location.href = '/gallery?rel=' + encodeURIComponent(r.rel);
    } catch (ex) { fail(ex); }
  });
  $('[data-delete-gallery]').addEventListener('click', async () => {
    if (!(await confirmDialog(`Remove "${current ? current.title : rel}"? Its ${current ? plural(current.photos.length, 'photo') : 'photos'} go back to the Inbox; nothing is deleted.`, 'Remove', true))) return;
    try {
      await api('DELETE', '/api/gallery?rel=' + encodeURIComponent(rel), {});
      location.href = '/galleries';
    } catch (ex) { fail(ex); }
  });
  ShareDialog.init(() => load());
  api('GET', '/api/shares').then((r) => { ShareDialog.s3 = r.s3; }).catch(() => {});
  $('[data-share]').addEventListener('click', () => ShareDialog.open({ gallery: rel }).catch(fail));
  selectionBar(grid, { onDone: load, galleryRel: rel, onCover: async (p) => {
    await api('PATCH', '/api/gallery?rel=' + encodeURIComponent(rel), { settings: { cover: p.name } });
    toast('Cover set', 'ok');
    grid.clear();
    load();
  } });
  load();
};

Pages.outbox = () => {
  let data = null;
  async function load() {
    try { data = await api('GET', '/api/outbox'); } catch (e) {
      fill($('[data-outbox-due]'), el('div', { class: 'notice error', text: e.message }));
      return;
    }
    $('[data-archive-note]').hidden = data.archive_dir;
    renderDue();
    renderList($('[data-outbox-archiving]'), 'Archiving now', data.archiving,
      (g) => [el('span', { class: 'muted', text: `${g.reason}; ${plural(g.photos, 'photo')} · ${fmtBytes(g.bytes)}` })]);
    renderList($('[data-outbox-upcoming]'), 'Coming up', data.upcoming,
      (g) => [el('span', { class: 'muted', text: lifecycleText(g, data.archive_dir) })]);
    renderArchives();
  }

  function act(label, fn, cls = 'btn small') {
    return el('button', { class: cls, type: 'button', onclick: async (e) => {
      e.target.disabled = true;
      try { await fn(); } catch (ex) { fail(ex); } finally { e.target.disabled = false; }
    } }, label);
  }

  function renderDue() {
    const box = $('[data-outbox-due]');
    if (!data.due.length) {
      fill(box, el('h2', { text: 'Waiting for you' }), el('div', { class: 'empty' }, 'Nothing waiting. Expired galleries show up here.'));
      return;
    }
    fill(box, el('h2', { text: 'Waiting for you' }), el('div', { class: 'cards' }, data.due.map((g) => {
      const fmt = el('select', { 'aria-label': 'Archive as' },
        [['folder', 'as a folder'], ['zip', 'as a .zip'], ['tar', 'as a .tar']].map(([v, l]) => el('option', { value: v }, l)));
      fmt.value = data.format;
      return el('div', { class: 'card share' },
        el('div', { class: 'top' }, el('a', { class: 'title', href: '/gallery?rel=' + encodeURIComponent(g.rel), text: g.title }),
          el('span', { class: 'badge ' + g.visibility, text: g.visibility })),
        el('div', { class: 'facts' }, el('span', { text: `${g.reason} (${fmtDay(g.expired_at)})` }),
          el('span', { text: `${plural(g.photos, 'photo')} · ${fmtBytes(g.bytes)}` }), el('span', { text: g.rel })),
        el('div', { class: 'actions' },
          data.archive_dir ? el('span', { class: 'row' }, act('Archive', async () => {
            const r = await api('POST', '/api/outbox/archive', { rel: g.rel, format: fmt.value });
            toast(`Archiving "${g.title}": see Publish for progress`, 'ok');
            if (r.job) Status.poll();
            load();
          }, 'btn small primary'), fmt) : null,
          g.photos ? el('a', { class: 'btn small', href: '/api/gallery/zip?rel=' + encodeURIComponent(g.rel), download: '' }, 'Download zip') : null,
          act('Back to the Inbox', async () => {
            if (!(await confirmDialog(`Move the ${plural(g.photos, 'photo')} of "${g.title}" back to the Inbox and remove the gallery? Its shares end.`, 'Move to Inbox'))) return;
            await api('POST', '/api/outbox/inbox', { rel: g.rel });
            toast(`"${g.title}" is back in the Inbox`, 'ok');
            load();
          }),
          act('Keep', async () => {
            const r = await api('POST', '/api/outbox/keep', { rel: g.rel });
            toast(`Kept "${g.title}" until ${fmtDay(r.hold_until)}`, 'ok');
            load();
          }),
          act('Delete…', async () => {
            if (!(await typedConfirm(`Delete "${g.title}" and its ${plural(g.photos, 'photo')} for good? This can't be undone.`, g.rel, 'Delete forever'))) return;
            await api('POST', '/api/outbox/delete', { rel: g.rel, confirm: g.rel });
            toast(`Deleted "${g.title}"`, 'ok');
            load();
          }, 'btn small danger')));
    })));
  }

  function renderList(box, title, rows, extra) {
    box.hidden = !rows.length;
    if (!rows.length) return;
    fill(box, el('h2', { text: title }), el('div', { class: 'list' }, rows.map((g) =>
      el('div', { class: 'strip' }, el('a', { href: '/gallery?rel=' + encodeURIComponent(g.rel), text: g.title }), ...extra(g)))));
  }

  function renderArchives() {
    const box = $('[data-outbox-archives]');
    box.hidden = !data.archive_dir;
    if (!data.archive_dir) return;
    fill(box, el('h2', { text: 'Archived' }),
      data.archives.length ? el('div', { class: 'list' }, data.archives.map((m) =>
        el('div', { class: 'strip' },
          el('span', { class: 'grow' }, el('strong', { text: m.title || m.rel }), ' ',
            el('span', { class: 'muted', text: `${fmtDate(m.archived)} · ${m.format} · ${plural(m.photos, 'photo')} · ${fmtBytes(m.bytes)} · ${m.id}` })),
          act('Restore', async () => {
            if (!(await confirmDialog(`Put "${m.title || m.rel}" back in the library? It comes back with its old settings; its shares stay ended.`, 'Restore'))) return;
            await api('POST', '/api/archive/restore', { id: m.id });
            toast(`Restoring "${m.title || m.rel}": see Publish for progress`, 'ok');
            Status.poll();
          }))))
        : el('p', { class: 'muted', text: 'Nothing archived yet.' }));
  }

  load();
  let running = 0;  // reload when an archive or restore job finishes, not on every status poll
  Status.listeners.push((st) => {
    const n = (st.jobs || []).filter((j) => j.kind === 'archive' || j.kind === 'restore').length;
    if (n < running && data) load();
    running = n;
  });
};

Pages.shares = () => {
  const box = $('[data-shares]');
  const showEnded = $('[data-show-ended]');
  async function load() {
    let r;
    try { r = await api('GET', '/api/shares'); } catch (e) { fill(box, el('div', { class: 'notice error', text: e.message })); return; }
    ShareDialog.s3 = r.s3;
    const note = $('[data-s3-note]');
    note.hidden = r.s3 && r.base_url;
    note.textContent = !r.s3 ? "S3 isn't set up for the admin, so shares are saved but not uploaded. Set S3_ENDPOINT, S3_BUCKET, S3_KEY and S3_SECRET."
      : 'Set base_url in site.yaml so share links start with your https:// address.';
    const list = r.shares.filter((s) => showEnded.checked || s.status === 'active');
    if (!list.length) fill(box, el('div', { class: 'empty' }, r.shares.length ? 'No active shares.' : 'No shares yet.'));
    else fill(box, ...list.map((s) => shareCard(s, { onChange: load })));
  }
  showEnded.addEventListener('change', load);
  ShareDialog.init(load);
  $('[data-share]').addEventListener('click', () => ShareDialog.open().catch(fail));
  load();
};

Pages.publish = () => {
  let watching = null;
  let timer = null;
  const histCount = $('[data-history-count]');
  histCount.value = localStorage.getItem('i-mage.history') || '10';
  if (!histCount.value) histCount.value = '10';
  histCount.addEventListener('change', () => { localStorage.setItem('i-mage.history', histCount.value); load(); });

  // History line: what a publish changed (counted in photos and pages, not files), else the job's own summary.
  function jobLine(j) {
    if (j.state === 'done' && j.changes) {
      const t = changeText(j.changes);
      return j.kind === 'check' ? (t === 'no changes' ? 'Everything is published' : `Would publish: ${t}`) : (t === 'no changes' ? 'Nothing needed uploading' : t);
    }
    return j.summary || j.phase;
  }

  async function load() {
    let r;
    try { r = await api('GET', '/api/jobs'); } catch (e) { fail(e); return; }
    const state = $('[data-publish-state]');
    $$('[data-publish]').forEach((b) => { b.disabled = !r.s3; });
    if (!r.s3) {
      state.className = 'notice warn';
      state.textContent = `Publishing needs ${r.missing.join(', ')} in the admin's environment.`;
    } else if (r.state.unpublished) {
      state.className = 'notice warn';
      state.textContent = `There are changes since the last publish (${fmtAgo(r.state.published_at)}).`;
    } else {
      state.className = 'notice ok';
      state.textContent = r.state.published_at ? `Everything is published (last publish ${fmtAgo(r.state.published_at)}).` : 'Nothing published from the admin yet.';
    }
    if (r.public_url && r.state.published_at) {
      state.append(' ', el('a', { href: r.public_url + '/', target: '_blank', rel: 'noopener', text: 'View the site' }));
    }
    const running = r.jobs.find((j) => j.state === 'running' || j.state === 'queued');
    if (running && !watching) watching = running.id;
    const hist = $('[data-history]');
    const all = r.jobs.filter((j) => j.kind !== 'preview');  // previews are reported on Settings → Site
    const limit = Number(histCount.value) || all.length;  // 0 = all
    const jobs = all.slice(0, limit);
    $('[data-history-note]').textContent = all.length > jobs.length ? `${jobs.length} of ${all.length}` : '';
    fill(hist, ...(jobs.length ? jobs.map((j) => el('div', { class: 'job', onclick: () => { watching = j.id; showJob(); } },
      el('span', { class: 'badge ' + j.state, text: j.state }),
      el('span', {}, el('strong', { text: j.title }), ' ', el('span', { class: 'summary', text: jobLine(j) })),
      el('span', { class: 'muted', text: fmtAgo(j.finished || j.started || j.created) }))) : [el('p', { class: 'muted', text: 'No jobs yet.' })]));
    showJob();
  }

  // The current job's card is built once per job and updated in place, so blocks animate instead of redrawing.
  let view = null;

  async function showJob() {
    clearTimeout(timer);
    const box = $('[data-current]');
    if (!watching) { box.hidden = true; view = null; return; }
    let job;
    try { job = (await api('GET', `/api/jobs/${watching}?log=300`)).job; } catch (e) { box.hidden = true; return; }
    box.hidden = false;
    if (!view || view.id !== job.id) {
      // Publishing right after a check: keep the check's map on screen and let the publish take it over,
      // so the same blocks start filling instead of the map vanishing and being drawn again.
      const carry = view && view.kind === 'check' && view.state === 'done' && job.kind === 'publish' ? view : null;
      view = { id: job.id, head: el('div', { class: 'row' }), status: el('div', { class: 'muted' }), bar: el('div', { class: 'bar big' }),
        maps: carry ? carry.maps : el('div', { class: 'cmaps' }), log: el('pre', { class: 'log' }),
        rendered: carry ? carry.rendered.map((r) => ({ ...r, carried: true })) : [] };
      view.logBox = el('details', { class: 'job-log' }, el('summary', { text: 'Log' }), view.log);
      const key = (cls, text) => el('span', {}, el('i', { class: 'blk ' + cls }), text);
      view.legend = el('div', { class: 'cmap-legend muted' }, key('n', 'new'), key('u', 'updated'), key('d', 'removed'),
        key('s', 'unchanged'), el('span', { text: 'One block per photo or page.' }));
      fill(box, view.head, view.status, view.bar, view.legend, view.maps, view.logBox);
    }
    view.kind = job.kind;
    view.state = job.state;
    const active = job.state === 'running' || job.state === 'queued';
    const pct = job.total ? Math.round(100 * job.done / job.total) : (job.state === 'done' ? 100 : 0);
    fill(view.head, el('h2', { text: job.title }), el('span', { class: 'badge ' + job.state, text: job.state }),
      active ? el('button', { class: 'btn small danger push-right', type: 'button', onclick: async () => {
        try { await api('POST', `/api/jobs/${job.id}/cancel`, {}); load(); } catch (e) { fail(e); }
      } }, 'Cancel') : null);
    view.status.textContent = active ? `${job.phase}${job.total ? ` · ${job.done} of ${job.total}` : ''}` : (job.summary || job.phase);
    view.bar.hidden = !active;
    fill(view.bar, progressFill(pct));
    const maps = job.maps || [];
    maps.forEach((m, i) => {
      const old = view.rendered[i];
      if (old && !old.carried) return;
      if (old && old.sig === mapSig(m)) { view.rendered[i] = adoptMap(old, m); return; }  // same plan: same blocks
      const r = changeMap(m, job.kind === 'check');
      if (old) old.node.replaceWith(r.node); else view.maps.append(r.node);
      view.rendered[i] = r;
    });
    if (!active) {  // the check's sections this publish never replaced (it failed early) aren't its own
      view.rendered.filter((r) => r.carried).forEach((r) => r.node.remove());
      view.rendered = view.rendered.filter((r) => !r.carried);
    }
    maps.forEach((m, i) => advanceMap(view.rendered[i], m, job, i === maps.length - 1));
    view.legend.hidden = !view.rendered.length;
    // No map (an older job, a failure before planning): the log is the story, so open it.
    if (!maps.length && !active && !view.opened) { view.logBox.open = true; view.opened = true; }
    const atEnd = view.log.scrollTop + view.log.clientHeight >= view.log.scrollHeight - 4;
    view.log.textContent = (job.log || []).join('\n') || '(no output yet)';
    if (atEnd) view.log.scrollTop = view.log.scrollHeight;
    if (active) timer = setTimeout(showJob, 500);
    else if (box.dataset.last === 'active') { box.dataset.last = ''; load(); }
    if (active) box.dataset.last = 'active';
  }

  // ----- the change map: one block per photo or page, grouped by gallery or share -----------------------
  // new = outlined blue, filled once uploaded; updated = outlined amber, filled once uploaded;
  // removed = red, shrinks away once deleted; unchanged = faint. The blocks being sent right now pulse.
  const MAP_NAMES = { site: 'Public site', shares: 'Client shares' };

  function changeText(c, unchanged) {
    const parts = [];
    if (c.n) parts.push(`${c.n} new`);
    if (c.u) parts.push(`${c.u} updated`);
    if (c.d) parts.push(`${c.d} removed`);
    if (unchanged !== undefined) parts.push(`${unchanged} unchanged`);
    return parts.join(' · ') || 'no changes';
  }

  // What a map would draw, ignoring progress: a publish whose plan matches the check can reuse its blocks.
  function mapSig(m) {
    return JSON.stringify([m.t, m.groups.map((g) => [g.g, g.n, g.u, g.d, g.s, g.more, g.items.map((it) => [it[0], it[1], it[2], it[3]])])]);
  }

  function adoptMap(r, m) {
    r.node.classList.remove('dry');
    const sum = r.node.querySelector('.cmap-sum');
    if (sum) sum.textContent = sum.textContent.replace(/^would be: /, '');
    for (const b of r.blocks) b.node.title = b.node.title.replace(': would be ', ': ');
    return { node: r.node, blocks: r.blocks, sig: r.sig };
  }

  function changeMap(m, dry) {
    const total = { n: 0, u: 0, d: 0, s: 0 };
    m.groups.forEach((g) => { for (const k in total) total[k] += g[k]; });
    const changed = m.groups.filter((g) => g.n + g.u + g.d);
    const same = m.groups.filter((g) => !(g.n + g.u + g.d));
    const blocks = [];
    const budget = Math.max(40, Math.floor(2400 / Math.max(1, m.groups.length)));  // a huge first publish stays light

    function group(g) {
      const strip = el('div', { class: 'blocks' });
      let drawn = 0;
      for (const [label, st, e, del] of g.items) {
        if (drawn++ >= budget) break;
        const b = el('i', { class: 'blk ' + st, title: `${label}: ${dry ? 'would be ' : ''}${({ n: 'new', u: 'updated', d: 'removed' })[st]}` });
        blocks.push({ node: b, e, del: !!del, st });
        strip.append(b);
      }
      const hidden = g.more + Math.max(0, g.items.length - budget);
      if (hidden) strip.append(el('span', { class: 'blk-more', text: `+${hidden}` }));
      for (let i = 0; i < Math.min(g.s, budget); i++) strip.append(el('i', { class: 'blk s', title: 'unchanged' }));
      if (g.s > budget) strip.append(el('span', { class: 'blk-more', text: `+${g.s - budget}` }));
      return el('div', { class: 'cgroup' },
        el('div', { class: 'cgroup-head' }, el('strong', { text: g.g }), el('span', { class: 'muted', text: changeText(g) })), strip);
    }

    const node = el('section', { class: 'cmap' + (dry ? ' dry' : '') },
      el('div', { class: 'cmap-head' }, el('h3', { text: MAP_NAMES[m.t] || m.t }),
        el('span', { class: 'muted cmap-sum', text: (dry && (total.n + total.u + total.d) ? 'would be: ' : '') + changeText(total, total.s) })),
      changed.length ? changed.map(group) : el('p', { class: 'muted small', text: 'Nothing to upload or remove here.' }),
      same.length ? el('details', { class: 'cgroup-same' },
        el('summary', { text: `${same.length} unchanged ${same.length === 1 ? 'group' : 'groups'}` }), same.map(group)) : null);
    return { node, blocks, sig: mapSig(m) };
  }

  function advanceMap(r, m, job, current) {
    const finished = job.state === 'done';
    const deletesDone = finished || !current || (m.del > 0 && m.deld >= m.del);  // an earlier map's target is finished
    let live = 0;
    for (const b of r.blocks) {
      if (job.kind === 'check') continue;  // a check changes nothing: the blocks stay as "to do"
      const up = b.e === 0 || m.done >= b.e;
      const done = up && (!b.del || deletesDone);
      b.node.classList.toggle('done', done);
      // The next few still to go are the ones in flight (uploads run in plan order).
      const going = !done && job.state === 'running' && current && live < 6 && (b.st === 'd' ? m.done >= m.up : true);
      b.node.classList.toggle('live', going);
      if (going) live++;
    }
  }

  $$('[data-publish]').forEach((b) => b.addEventListener('click', async () => {
    try {
      const r = await api('POST', '/api/publish', { dry_run: b.dataset.publish === 'dry' });
      watching = r.job.id;
      load();
    } catch (e) { fail(e); }
  }));
  load();
};

Pages.settings = () => {
  let images = [];
  async function load() {
    let r;
    try { r = await api('GET', '/api/settings'); } catch (e) { fail(e); return; }
    images = r.images || [];
    const box = $('[data-sections]');
    const s3info = kv([['Bucket', r.s3.enabled ? `${r.s3.endpoint} / ${r.s3.bucket}${r.s3.prefix ? '/' + r.s3.prefix : ''}` : '(S3 not configured)'],
      ['Public address', r.site && r.site.base_url ? r.site.base_url : '(not set: S3_PUBLIC_URL or Site → Address)']]);
    fill(box, ...r.schema.filter((s) => s.source === 'admin').map((s) => el('section', { class: 'card stack', id: s.id },
      el('h2', { text: s.title }), s.help ? el('p', { class: 'muted', text: s.help }) : null,
      s.id === 'publish' ? s3info : null,
      ...s.fields.map((f) => field(f, r.values[f.key])),
      s.id === 'email' ? emailTest() : null)));
    const p = r.paths;
    fill($('[data-paths]'), kv([['Library', p.library], ['Inbox', p.inbox], ['Trash', p.trash], ['Ingest folder', p.ingest || '(off)'],
      ['Archive folder', p.archive || '(off: set ARCHIVE_DIR)'], ['App data', p.data], ['Config', p.config]]));
  }

  function kv(rows) {
    return el('dl', { class: 'kv' }, rows.flatMap(([k, v]) => [el('dt', { text: k }), el('dd', { text: v })]));
  }

  function field(f, value) {
    const save = async (v) => {
      try { await api('PATCH', '/api/settings', { values: { [f.key]: v } }); toast('Saved', 'ok'); } catch (e) { fail(e); load(); }
    };
    if (f.kind === 'bool') {
      const input = el('input', { type: 'checkbox', checked: !!value, onchange: (e) => save(e.target.checked) });
      return el('label', { class: 'check' }, input, f.label, f.help ? el('span', { class: 'hint', text: ' ' + f.help }) : null);
    }
    let input;
    if (f.kind === 'choice') {
      input = el('select', { onchange: (e) => save(e.target.value) }, f.choices.map(([v, label]) => el('option', { value: v, selected: v === value }, label)));
    } else if (f.kind === 'asset') {  // an image uploaded on the Site tab; the page reloads so the top bar shows it
      const opts = [['', f.key === 'branding.logo' ? 'The I-Mage hat' : '(none)'], ...images.map((n) => [n, n])];
      if (value && !images.includes(value)) opts.push([value, value + ' (missing)']);
      input = el('select', { onchange: async (e) => { await save(e.target.value); location.reload(); } },
        opts.map(([v, label]) => el('option', { value: v, selected: v === (value || '') }, label)));
    } else if (f.key === 'branding.name') {
      input = el('input', { value: value || '', placeholder: 'I-Mage', maxlength: 60, onchange: async (e) => { await save(e.target.value); location.reload(); } });
    } else if (f.kind === 'int') {
      input = el('input', { type: 'number', min: f.min, max: f.max, value, onchange: (e) => save(Number(e.target.value)) });
    } else {
      input = el('input', { value: value || '', onchange: (e) => save(e.target.value) });
    }
    return el('label', {}, f.label, input, f.help ? el('span', { class: 'hint', text: f.help }) : null);
  }

  async function users() {
    try {
      const r = await api('GET', '/api/users');
      fill($('[data-users]'), ...r.users.map((u) => el('div', { class: 'user-row' },
        el('span', { class: 'name', text: u.name + (u.me ? ' (you)' : '') }), el('span', { class: 'badge', text: u.role }),
        u.me ? null : el('button', { class: 'btn small danger', type: 'button', onclick: async () => {
          if (!(await confirmDialog(`Remove the account ${u.name}?`, 'Remove', true))) return;
          try { await api('DELETE', '/api/users/' + encodeURIComponent(u.name), {}); users(); } catch (e) { fail(e); }
        } }, 'Remove'))));
    } catch (e) { fail(e); }
  }
  $('[data-add-user]').addEventListener('submit', async (e) => {
    e.preventDefault();
    const f = e.target;
    try {
      await api('POST', '/api/users', { name: f.elements.name.value, password: f.elements.password.value });
      toast('Account added', 'ok');
      f.reset();
      users();
    } catch (ex) { fail(ex); }
  });
  load();
  users();
};

Pages.site = () => {
  const form = $('[data-site-form]');
  const notice = $('[data-site-notice]');
  let state = null;     // last state from the server
  let dirty = false;
  const loadedFonts = new Set();

  const fieldId = (key) => 'f-' + key.replace(/\./g, '-');

  function markDirty() {
    dirty = true;
    $('[data-savebar]').hidden = false;
    $('[data-save-msg]').textContent = 'Unsaved changes';
    sample();
  }

  function input(f, value) {
    const id = fieldId(f.key);
    const common = { id, name: f.key, 'data-key': f.key };
    if (f.kind === 'bool') return el('input', { ...common, type: 'checkbox', checked: !!value });
    if (f.kind === 'choice') return el('select', common, f.choices.map(([v, l]) => el('option', { value: v, selected: v === value }, l)));
    if (f.kind === 'theme') return el('select', common, state.themes.map((t) => el('option', { value: t, selected: t === value }, t)));
    if (f.kind === 'asset') {
      return el('select', common, el('option', { value: '' }, '(none)'),
        state.assets.images.map((a) => el('option', { value: a.name, selected: a.name === value }, a.name)));
    }
    if (f.kind === 'int' || f.kind === 'number') {
      return el('input', { ...common, type: 'number', min: f.min, max: f.max, step: f.kind === 'number' ? '0.1' : '1', value });
    }
    if (f.kind === 'textarea') return el('textarea', { ...common, rows: 3 }, value || '');
    if (f.kind === 'color') {
      const text = el('input', { ...common, value: value || '', spellcheck: 'false', class: 'grow' });
      const hex = /^#[0-9a-f]{6}$/i.test(value) ? value : (/^#[0-9a-f]{3}$/i.test(value) ? '#' + value.slice(1).split('').map((c) => c + c).join('') : '#000000');
      const pick = el('input', { type: 'color', value: hex, 'aria-label': f.label + ' picker' });
      pick.addEventListener('input', () => { text.value = pick.value; markDirty(); });
      return el('div', { class: 'row' }, pick, text);
    }
    if (f.kind === 'font') {
      return el('input', { ...common, value: value || '', list: 'font-families', placeholder: '(theme default)', spellcheck: 'false' });
    }
    return el('input', { ...common, value: value ?? '', spellcheck: 'false' });
  }

  function field(f, value) {
    const control = input(f, value);
    const help = f.help ? el('span', { class: 'hint', text: f.help }) : null;
    if (f.kind === 'bool') return el('label', { class: 'check', for: fieldId(f.key) }, control, f.label, help);
    return el('label', { for: fieldId(f.key) }, f.label, control, help);
  }

  function readValue(node) {
    if (node.type === 'checkbox') return node.checked;
    if (node.type === 'number') return node.value === '' ? null : Number(node.value);
    return node.value;
  }

  function currentValues() {
    const out = {};
    $$('[data-key]', form).forEach((n) => { out[n.dataset.key] = readValue(n); });
    return out;
  }

  function changedValues() {
    const now = currentValues();
    const out = {};
    for (const [k, v] of Object.entries(now)) if (JSON.stringify(v) !== JSON.stringify(state.values[k])) out[k] = v;
    return out;
  }

  // ----- fonts -----
  function fontRow(f = { family: '', file: '', weight: '400', style: 'normal' }) {
    const files = state.assets.fonts.map((a) => a.name);
    const row = el('div', { class: 'font-row', 'data-font': '' },
      el('input', { 'data-f': 'family', value: f.family, placeholder: 'Family name', 'aria-label': 'Family', spellcheck: 'false' }),
      el('select', { 'data-f': 'file', 'aria-label': 'File' }, el('option', { value: '' }, '(choose a file)'),
        files.map((n) => el('option', { value: n, selected: n === f.file }, n))),
      el('select', { 'data-f': 'weight', 'aria-label': 'Weight' },
        [['300', 'Light'], ['400', 'Regular'], ['500', 'Medium'], ['600', 'Semibold'], ['700', 'Bold'], ['100 900', 'Variable']]
          .map(([v, l]) => el('option', { value: v, selected: v === String(f.weight) }, l))),
      el('select', { 'data-f': 'style', 'aria-label': 'Style' }, ['normal', 'italic'].map((v) => el('option', { value: v, selected: v === f.style }, v))),
      el('button', { class: 'btn ghost small', type: 'button', 'aria-label': 'Remove font', onclick: () => { row.remove(); markDirty(); families(); } }, '✕'));
    return row;
  }

  function fontsNow() {
    return $$('[data-font]', form).map((r) => {
      const o = {};
      $$('[data-f]', r).forEach((n) => { o[n.dataset.f] = n.value.trim(); });
      return o;
    });
  }

  function families() {
    let list = $('#font-families');
    if (!list) { list = el('datalist', { id: 'font-families' }); document.body.append(list); }
    const names = [...new Set(fontsNow().map((f) => f.family).filter(Boolean))];
    fill(list, names.map((n) => el('option', { value: n })));
    for (const f of fontsNow()) {  // make the sample able to use them (font-src 'self')
      const k = f.family + '|' + f.file + '|' + f.weight + '|' + f.style;
      if (!f.family || !f.file || loadedFonts.has(k) || !window.FontFace) continue;
      loadedFonts.add(k);
      const face = new FontFace(f.family, `url(/site-assets/${encodeURI(f.file)})`, { weight: f.weight, style: f.style });
      face.load().then((ff) => { document.fonts.add(ff); sample(); }).catch(() => {});
    }
  }

  // ----- images -----
  function renderImages() {
    fill($('[data-images]'), state.assets.images.length ? state.assets.images.map((a) => el('figure', { class: 'asset' },
      el('img', { src: '/site-assets/' + encodeURI(a.name) + '?v=' + a.size, alt: '' }),
      el('figcaption', {}, el('span', { text: a.name }),
        el('button', { class: 'btn ghost small', type: 'button', 'aria-label': 'Delete ' + a.name, onclick: async () => {
          if (!(await confirmDialog(`Delete ${a.name}?`, 'Delete', true))) return;
          try { state.assets = (await api('DELETE', '/api/site/assets?name=' + encodeURIComponent(a.name), {})).assets; refreshAssetPickers(); } catch (e) { fail(e); }
        } }, '✕')))) : [el('p', { class: 'muted', text: 'No images yet.' })]);
  }

  function refreshAssetPickers() {
    renderImages();
    $$('[data-key="loading.logo"]', form).forEach((sel) => {
      const v = sel.value;
      fill(sel, el('option', { value: '' }, '(none)'), state.assets.images.map((a) => el('option', { value: a.name, selected: a.name === v }, a.name)));
    });
    $$('[data-f="file"]', form).forEach((sel) => {
      const v = sel.value;
      fill(sel, el('option', { value: '' }, '(choose a file)'), state.assets.fonts.map((a) => el('option', { value: a.name, selected: a.name === v }, a.name)));
    });
  }

  async function upload(file, kind) {
    const q = new URLSearchParams({ kind, name: file.name });
    const res = await fetch('/api/site/assets?' + q, { method: 'PUT', body: file, credentials: 'same-origin',
      headers: { 'X-CSRF-Token': CSRF, 'Content-Type': 'application/octet-stream' } });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.error || 'Upload failed');
    state.assets = body.assets;
    return body.name;
  }

  // ----- loading-screen sample -----
  function sample() {
    const v = currentValues();
    const box = $('[data-intro-sample]');
    box.style.background = v['loading.background'] || '#000';
    box.style.color = v['loading.color'] || '#fff';
    box.style.fontFamily = v['loading.font'] || '';
    box.classList.toggle('off', !v['loading.enabled']);
    $('[data-intro-text]').textContent = v['loading.text'] || '';
    $('[data-intro-sub]').textContent = v['loading.subtext'] || '';
    const logo = $('[data-intro-logo]');
    logo.hidden = !v['loading.logo'];
    if (v['loading.logo']) logo.src = '/site-assets/' + encodeURI(v['loading.logo']);
    const empty = !v['loading.text'] && !v['loading.subtext'] && !v['loading.logo'];
    $('[data-intro-text]').textContent = v['loading.enabled'] ? (v['loading.text'] || (empty ? '(nothing to show: add a text or logo)' : '')) : 'Turned off';
  }

  // ----- watermark sample (saved settings, on one of your photos) -----
  function wmSample() {
    const img = $('[data-wm-sample]');
    const msg = $('[data-wm-msg]');
    const url = '/api/site/watermark-sample?t=' + Date.now();
    msg.textContent = 'Loading…';
    img.onload = () => {
      img.hidden = false;
      msg.textContent = dirty ? 'Shows the saved settings: save to update it.' : 'On one of your photos, with the saved settings. The site applies it at full resolution.';
    };
    img.onerror = async () => {
      img.hidden = true;
      try {
        const r = await fetch(url, { credentials: 'same-origin' });
        const body = await r.json();
        msg.textContent = body.error || 'Could not make a sample.';
      } catch (e) { msg.textContent = 'Could not make a sample.'; }
    };
    img.src = url;
  }

  // ----- load / save -----
  function render() {
    $('[data-site-file]').textContent = state.file;
    const problems = [];
    if (state.error) problems.push(state.error);
    if (!state.writable) problems.push('The config folder is read-only for the admin, so these settings can only be viewed. Mount it read-write to edit here.');
    notice.hidden = !problems.length;
    notice.className = 'notice ' + (state.error ? 'error' : 'warn');
    notice.textContent = problems.join(' ');
    fill($('[data-site-sections]'), state.schema.map((sec) => el('section', { class: 'card stack', id: sec.id },
      el('h2', { text: sec.title }), ...sec.fields.map((f) => field(f, state.values[f.key])))));
    fill($('[data-fonts]'), state.fonts.map((f) => fontRow(f)));
    $('[data-css]').value = state.css;
    refreshAssetPickers();
    families();
    $$('input, select, textarea, button[type=submit]', form).forEach((n) => { n.disabled = !state.writable; });
    const addr = $('[data-key="base_url"]', form);
    if (addr && state.public_url) addr.placeholder = state.public_url + '  (from S3_PUBLIC_URL)';
    dirty = false;
    $('[data-savebar]').hidden = true;
    sample();
    renderPreview();
    wmSample();
  }

  async function load() {
    try { state = await api('GET', '/api/site'); } catch (e) { fail(e); return; }
    render();
  }

  form.addEventListener('input', markDirty);
  form.addEventListener('change', (e) => { if (e.target.closest('[data-font]')) families(); markDirty(); });
  let rebuildPreview = null;  // set by the preview section below
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const payload = { values: changedValues(), version: state.version };
    const fonts = fontsNow();
    if (JSON.stringify(fonts) !== JSON.stringify(state.fonts)) payload.fonts = fonts;
    const css = $('[data-css]').value;
    if (css !== state.css) payload.css = css;
    $('[data-save-msg]').textContent = 'Saving…';
    try {
      state = await api('PATCH', '/api/site', payload);
      render();
      toast('Saved. Publish to make it live.', 'ok');
      if (state.preview.built && rebuildPreview) rebuildPreview();  // keep "Open preview" matching what's saved
    } catch (ex) {
      $('[data-save-msg]').textContent = 'Not saved';
      notice.hidden = false;
      notice.className = 'notice error';
      notice.textContent = ex.message;
      notice.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }
  });
  $('[data-discard]').addEventListener('click', () => render());
  window.addEventListener('beforeunload', (e) => { if (dirty) { e.preventDefault(); e.returnValue = ''; } });

  $('[data-add-font]').addEventListener('click', () => { $('[data-fonts]').append(fontRow()); markDirty(); });
  $('[data-upload-font]').addEventListener('change', async (e) => {
    const file = e.target.files[0];
    e.target.value = '';
    if (!file) return;
    try {
      const name = await upload(file, 'font');
      refreshAssetPickers();
      const family = file.name.replace(/\.[^.]+$/, '').replace(/[-_ ]?(regular|bold|italic|light|medium|semibold|variable|vf|webfont)\b/gi, '').replace(/[-_]+/g, ' ').trim();
      $('[data-fonts]').append(fontRow({ family, file: name, weight: /bold/i.test(file.name) ? '700' : '400', style: /italic/i.test(file.name) ? 'italic' : 'normal' }));
      markDirty();
      families();
      toast(`Uploaded ${name}. Check the family name, then save.`, 'ok');
    } catch (ex) { fail(ex); }
  });
  $('[data-upload-image]').addEventListener('change', async (e) => {
    const file = e.target.files[0];
    e.target.value = '';
    if (!file) return;
    try {
      const name = await upload(file, 'image');
      refreshAssetPickers();
      const logo = $('[data-key="loading.logo"]', form);
      if (logo && !logo.value) { logo.value = name; markDirty(); }
      toast(`Uploaded ${name}`, 'ok');
    } catch (ex) { fail(ex); }
  });

  // ----- preview -----
  let previewTimer = null;
  function renderPreview(job) {
    const p = state.preview;
    job = job || p.job;
    const box = $('[data-preview-status]');
    const active = !!job && (job.state === 'running' || job.state === 'queued');
    // never offer a preview older than the saved settings: it would show the old look
    $('[data-open-preview]').hidden = !p.built || p.stale || active;
    if (!job) { box.hidden = true; return; }
    box.hidden = false;
    box.className = 'notice ' + (job.state === 'failed' ? 'error' : active ? '' : 'ok');
    box.textContent = active ? `Building the preview: ${job.phase}${job.total ? ` ${job.done}/${job.total}` : ''}…`
      : job.state === 'done' ? `Preview built ${fmtAgo(job.finished)}.` : `Preview failed: ${job.summary}`;
    $('[data-build-preview]').disabled = active;
  }
  async function watch(id) {
    clearTimeout(previewTimer);
    try {
      const { job } = await api('GET', `/api/jobs/${id}`);
      renderPreview(job);
      if (job.state === 'running' || job.state === 'queued') { previewTimer = setTimeout(() => watch(id), 1000); return; }
      state.preview.built = job.state === 'done' || state.preview.built;
      if (job.state === 'done') state.preview.stale = false;
      state.preview.job = job;
      renderPreview(job);
      if (job.state === 'done') toast('Preview ready: use "Open preview".', 'ok');
    } catch (e) { fail(e); }
  }
  async function buildPreview() {
    try {
      const { job } = await api('POST', '/api/site/preview', {});
      renderPreview(job);
      watch(job.id);
    } catch (e) { fail(e); }
  }
  rebuildPreview = buildPreview;
  $('[data-build-preview]').addEventListener('click', async () => {
    if (dirty && !(await confirmDialog('The preview uses the saved settings. Preview without your unsaved changes?', 'Preview anyway'))) return;
    buildPreview();
  });

  load().then(() => {
    const j = state && state.preview.job;
    if (j && (j.state === 'running' || j.state === 'queued')) watch(j.id);
    else if (state && state.preview.stale) buildPreview();  // settings changed since the last preview
  });
};

document.addEventListener('DOMContentLoaded', () => {
  Dropdown.start();
  const page = document.body.dataset.page;
  if (page && Pages[page]) Pages[page]();
  if ($('.topbar')) Status.poll();
});
