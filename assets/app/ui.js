// Small DOM + formatting helpers. Everything user- or OCR-supplied goes in as text, never HTML.

export function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  apply(el, props);
  add(el, kids);
  return el;
}
const SVG = 'http://www.w3.org/2000/svg';
export function s(tag, props, ...kids) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v);
  }
  add(el, kids);
  return el;
}
function apply(el, props) {
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'style' && typeof v === 'object') for (const [a, b] of Object.entries(v)) el.style.setProperty(a, b);
    else if (k === 'data') Object.assign(el.dataset, v);
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, v);
  }
}
function add(el, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k == null || k === false) continue;
    el.append(k instanceof Node ? k : String(k));
  }
}

export const nf = new Intl.NumberFormat('en-US');
export const num = (n) => nf.format(n);
export const plural = (n, one, many = one + 's') => `${num(n)} ${n === 1 ? one : many}`;
export const pct = (x) => `${Math.round(x * 100)}%`;

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
export const monthLabel = (m) => `${MONTHS[m % 12]} ${2014 + Math.floor(m / 12)}`;
export const monthKey = (m) => `${2014 + Math.floor(m / 12)}-${String((m % 12) + 1).padStart(2, '0')}`;
export const parseMonth = (str) => {
  const x = /^(\d{4})-(\d{2})$/.exec(str || '');
  return x && x[2] >= 1 && x[2] <= 12 ? (x[1] - 2014) * 12 + (x[2] - 1) : null;
};

// Shard timestamps are Philadelphia wall-clock minutes since 2014-01-01, so read them back as UTC.
const EPOCH = Date.UTC(2014, 0, 1);
export const toDate = (min) => new Date(EPOCH + min * 60000);
const D = (o) => new Intl.DateTimeFormat('en-US', { timeZone: 'UTC', ...o });
const fmtShort = D({ month: 'short', day: 'numeric', year: 'numeric' });
const fmtLong = D({ weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' });
const fmtTime = D({ hour: 'numeric', minute: '2-digit' });
export const dateShort = (min) => fmtShort.format(toDate(min));
export const dateLong = (min) => fmtLong.format(toDate(min));
export const timeOf = (min) => fmtTime.format(toDate(min));
export const isoDay = (min) => toDate(min).toISOString().slice(0, 10);

/** Tenths of a day → words a person would say. */
export function lasted(tenths) {
  const d = tenths / 10;
  if (d < 1) return 'less than a day';
  if (d < 1.5) return '1 day';
  if (d < 60) return `${Math.round(d)} days`;
  if (d < 730) return `${Math.round(d / 30.4)} months`;
  return `${(d / 365).toFixed(1)} years`;
}

/** A median: keep one decimal while it matters, so the same figure never rounds two ways. */
export const typical = (tenths) => (tenths < 100 ? `${(tenths / 10).toFixed(1)} days` : lasted(tenths));

/** 311 addresses arrive in caps ("S 47TH ST & PINE ST"). Set them in readable case. */
export function street(str) {
  return str.toLowerCase()
    .replace(/(^|[\s&/(-])([a-z])/g, (_, a, b) => a + b.toUpperCase())
    .replace(/\b0+(\d+(?:st|nd|rd|th)\b)/gi, '$1')
    .replace(/\bMc([a-z])/g, (_, a) => `Mc${a.toUpperCase()}`);
}

const ICONS = {
  close: 'M5 5l14 14M19 5L5 19',
  prev: 'M15 4l-8 8 8 8', next: 'M9 4l8 8-8 8',
  down: 'M6 9l6 6 6-6',
  save: 'M6 3h12v18l-6-5-6 5z',
  play: 'M7 4l13 8-13 8z', pause: 'M7 4v16M17 4v16',
  sun: 'M12 7a5 5 0 100 10 5 5 0 000-10zM12 1v2M12 21v2M1 12h2M21 12h2M4 4l2 2M18 18l2 2M4 20l2-2M18 6l2-2',
  check: 'M4 12l6 6L20 6',
};
export const icon = (name, filled) => s('svg', { viewBox: '0 0 24 24', width: 20, height: 20, 'aria-hidden': 'true', class: 'ic' },
  s('path', { d: ICONS[name], fill: filled ? 'currentColor' : 'none', stroke: 'currentColor', 'stroke-width': 2.2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }));

// An open dialog covers everything outside it, for eyes and for screen readers alike.
const stage = () => document.querySelector('dialog[open]') || document.body;

const toastEl = document.getElementById('toast');
let toastTimer;
export function toast(msg) {
  const el = toastEl;
  if (el.parentNode !== stage()) stage().append(el);
  el.textContent = msg;
  el.classList.add('on');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('on'), 2600);
}

export const reduced = matchMedia('(prefers-reduced-motion: reduce)');

/** A stable patch of cover-up paint for a request: crews never quite match the wall. */
const BUFFS = ['putty', 'battleship', 'tan', 'brick', 'sage'];
export const buff = (id) => `var(--buff-${BUFFS[(id * 7) % BUFFS.length]})`;

const touch = matchMedia('(pointer: coarse)');

/** Anchored popover menu; closes on outside press, Escape, or when `close()` is called. */
let openMenu = null;
export const closeMenu = () => openMenu?.close();
export function menu(anchor, build) {
  // The chips are redrawn as data arrives, so compare what they stand for, not the elements.
  const isAnchor = (el) => el?.closest?.('[data-label]')?.dataset.label === anchor.dataset.label;
  if (openMenu) { const same = isAnchor(openMenu.anchor); openMenu.close(); if (same) return; }
  const el = h('div', { class: 'menu', role: 'dialog', tabindex: -1, 'aria-label': anchor.dataset.label || anchor.textContent });
  const chip = () => (anchor.isConnected ? anchor : document.querySelector(`[data-label="${CSS.escape(anchor.dataset.label || '')}"]`));
  const close = (refocus) => {
    if (openMenu?.el !== el) return;
    openMenu = null;
    el.remove();
    anchor.setAttribute('aria-expanded', 'false');
    document.removeEventListener('pointerdown', outside, true);
    removeEventListener('keydown', esc, true);
    removeEventListener('resize', place);
    visualViewport?.removeEventListener('resize', place);
    if (refocus) chip()?.focus();
  };
  // A phone's keyboard and address bar resize the page as they come and go, so a resize moves the menu
  // and never closes it. The keyboard covers the page without shrinking it: only visualViewport knows.
  const place = () => {
    const r = chip()?.getBoundingClientRect(), seen = visualViewport ? visualViewport.offsetTop + visualViewport.height : innerHeight;
    if (!r?.height) return; // the header is folded away
    el.style.left = `${Math.max(8, Math.min(r.left, innerWidth - el.offsetWidth - 8))}px`;
    el.style.top = `${r.bottom + 6}px`;
    el.style.maxHeight = `${Math.max(120, Math.min(innerHeight, seen) - r.bottom - 20)}px`;
  };
  const outside = (e) => { if (!el.contains(e.target) && !isAnchor(e.target)) close(); };
  const esc = (e) => { if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); close(true); } };
  openMenu = { anchor, el, close };
  build(el, close);
  document.body.append(el);
  place();
  anchor.setAttribute('aria-expanded', 'true');
  document.addEventListener('pointerdown', outside, true);
  addEventListener('keydown', esc, true);
  addEventListener('resize', place);
  visualViewport?.addEventListener('resize', place);
  // On a touch screen, focusing a search field would throw the keyboard over the list. Tap it to type.
  (touch.matches ? el : el.querySelector('input, button') || el).focus({ preventScroll: true });
}

/** One shared tooltip for charts and the timeline. */
let tip;
export function showTip(x, y, ...content) {
  tip ||= h('div', { class: 'tip', 'aria-hidden': 'true' });
  if (tip.parentNode !== stage()) stage().append(tip);
  tip.replaceChildren(...content.flat().filter(Boolean).map((c) => (c instanceof Node ? c : h('div', null, c))));
  tip.hidden = false;
  const w = tip.offsetWidth, hh = tip.offsetHeight;
  tip.style.left = `${Math.max(6, Math.min(x - w / 2, innerWidth - w - 6))}px`;
  tip.style.top = `${y - hh - 12 < 4 ? y + 18 : y - hh - 12}px`;
}
export const hideTip = () => { if (tip) tip.hidden = true; };

export const photoAlt = (name, where) => `${name} on a wall at ${where}`;

/** Draw an SVG at its real pixel width, and again whenever that width changes, so text never scales. */
export function fitted(draw) {
  const box = h('div', { class: 'fitted' });
  let w = 0;
  new ResizeObserver(() => { const n = Math.round(box.clientWidth); if (n && n !== w) { w = n; box.replaceChildren(draw(n)); } }).observe(box);
  return box;
}
