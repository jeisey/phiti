// The filter row: one chip per dimension, each opening a searchable menu with live counts.
import { db, st, res, on, go, facet, hasFilters, hoodName, CLEAR } from './store.js';
import { h, icon, menu, num, monthLabel, monthKey, parseMonth, street } from './ui.js';

const el = document.getElementById('filters');
export function initFilters() {
  on('results', render);
  on('route', render);
  render();
}

const chip = (label, value, open, clear) => {
  const b = h('button', { class: `chip${value ? ' set' : ''}`, type: 'button', 'aria-haspopup': 'dialog', 'aria-expanded': 'false', data: { label } },
    value || label, icon('down'));
  b.addEventListener('click', () => menu(b, open));
  if (!value) return b;
  return h('span', { class: 'chip-set' }, b,
    h('button', { class: 'chip-x', type: 'button', 'aria-label': `Clear ${label.toLowerCase()}`, data: { label: `x-${label}` }, onclick: () => go(clear) }, icon('close')));
};

export const themeLabel = (id) => db.man.themes.find((t) => t.id === id)?.label || id;
export const writerBySlug = (slug) => db.writers.find((w) => w.slug === slug);

function render() {
  const c = db.man.coverage || {};
  const where = st.at ? street(st.at) : st.hood || st.area || (st.zip && `ZIP ${st.zip}`);
  const dates = st.from == null && st.to == null ? '' : st.from === st.to ? monthLabel(st.from)
    : `${monthLabel(st.from ?? 0)} to ${monthLabel(st.to ?? db.months - 1)}`;
  const kids = [
    chip('Where', where, whereMenu, { hood: '', area: '', zip: '', at: '' }),
    chip('Dates', dates, dateMenu, { from: null, to: null }),
    (db.writers.length > 0 || st.writer) && chip('Writer', st.writer && (writerBySlug(st.writer)?.name || st.writer), writerMenu, { writer: '' }),
    (c.scanned > 0 || st.theme.length > 0) && chip('Style and subject', st.theme.map(themeLabel).join(' + '), themeMenu, { theme: [] }),
    chip('Open or closed', { open: 'Still up', closed: 'Closed' }[st.status], statusMenu, { status: '' }),
    st.q && h('span', { class: 'chip-set' }, h('span', { class: 'chip set' }, `“${st.q}”`),
      h('button', { class: 'chip-x', type: 'button', 'aria-label': 'Clear search', data: { label: 'x-search' }, onclick: () => go({ q: '' }) }, icon('close'))),
    (c.scanned > 0 || st.junk) && h('label', { class: 'chip toggle' },
      h('input', { type: 'checkbox', data: { label: 'junk' }, checked: st.junk, onchange: (e) => go({ junk: e.target.checked }) }), 'Hide junk'),
    hasFilters() && h('button', { class: 'link', type: 'button', data: { label: 'x-all' }, onclick: () => go(CLEAR) }, 'Clear all'),
    h('span', { class: 'end' }, h('span', { class: 'tally' }, tally()), st.view === 'wall' && sortSelect()),
  ];
  // Keep focus on the same control across re-renders.
  const label = el.contains(document.activeElement) ? document.activeElement.dataset.label : null;
  el.replaceChildren(...kids.flat().filter(Boolean));
  if (!label) return;
  const at = (x) => el.querySelector(`[data-label="${CSS.escape(x)}"]`);
  (at(label) || at(label.replace(/^x-/, '')) || at('Where')).focus({ preventScroll: true });
}

function tally() {
  if (db.complete) return `${num(res.rows.length)} ${res.rows.length === 1 ? 'photo' : 'photos'}`;
  return `${num(res.rows.length)} photos so far…`;
}

function sortSelect() {
  const opts = [['new', 'Newest first'], ['old', 'Oldest first'], ['slow', 'Longest up']];
  if ((db.man.coverage?.scanned || 0) > 0) opts.splice(2, 0, ['best', 'Best looking']);
  return h('select', { id: 'sort', class: 'chip', 'aria-label': 'Sort', data: { label: 'sort' }, onchange: (e) => go({ sort: e.target.value }) },
    opts.map(([v, t]) => h('option', { value: v, selected: st.sort === v }, t)));
}

/** A filterable option list. items: [{label, n, patch, note, on}] */
function list(items, close, placeholder) {
  const ul = h('ul', { class: 'opts' });
  const max = Math.max(1, ...items.map((i) => i.n || 0));
  const paint = (q = '') => {
    const x = q.trim().toLowerCase();
    const hits = items.filter((i) => !x || i.label.toLowerCase().includes(x)).slice(0, 300);
    ul.replaceChildren(...hits.map((i) => h('li', null,
      h('button', { type: 'button', 'aria-pressed': i.on ? 'true' : null, class: i.cls, onclick: () => { close(true); go(i.patch); } },
        h('span', { class: 'fill', style: { width: `${((i.n || 0) / max) * 100}%` } }),
        h('span', { class: 'name' }, i.label), i.n != null && h('span', { class: 'n' }, num(i.n))))));
    if (!hits.length) ul.append(h('li', { class: 'none' }, 'Nothing by that name.'));
  };
  paint();
  const input = items.length > 12 && h('input', { type: 'search', placeholder, 'aria-label': placeholder, oninput: (e) => paint(e.target.value),
    onkeydown: (e) => { if (e.key === 'Enter') { e.preventDefault(); ul.querySelector('button')?.click(); } } }); // or the same Enter presses the chip that gets focus
  return [input, ul].filter(Boolean);
}

function whereMenu(el, close) {
  const n = facet('where');
  const items = [...n].filter(([i]) => i >= 0).sort((a, b) => b[1] - a[1])
    .map(([i, c]) => ({ label: hoodName(i), n: c, on: st.hood === hoodName(i), patch: { hood: hoodName(i), area: '', zip: '', at: '' } }));
  el.append(...list(items, close, 'Find a neighborhood'));
}
function writerMenu(el, close) {
  const n = facet('writer');
  const items = [...n].sort((a, b) => b[1] - a[1]).map(([i, c]) => {
    const w = db.writers[i];
    return { label: w.name, n: c, on: st.writer === w.slug, patch: { writer: w.slug }, cls: 'hand' };
  });
  el.append(...list(items, close, 'Find a writer'));
}
function themeMenu(el, close) {
  const n = facet('theme'), groups = new Map();
  db.man.themes.forEach((t, i) => { if (n.get(i) || st.theme.includes(t.id)) (groups.get(t.group) || groups.set(t.group, []).get(t.group)).push([t, n.get(i) || 0]); });
  const names = { style: 'Style', surface: 'Painted on', content: 'In the picture' };
  for (const [g, items] of groups) {
    el.append(h('h3', null, names[g] || g), ...list(items.sort((a, b) => b[1] - a[1]).map(([t, c]) => {
      const has = st.theme.includes(t.id);
      return { label: t.label, n: c, on: has, patch: { theme: has ? st.theme.filter((x) => x !== t.id) : [...st.theme, t.id] } };
    }), close));
  }
}
function statusMenu(el, close) {
  const n = facet('status');
  el.append(...list([
    { label: 'Closed by the city', n: n.get('closed') || 0, on: st.status === 'closed', patch: { status: st.status === 'closed' ? '' : 'closed' } },
    { label: 'Still up: the request is open', n: n.get('open') || 0, on: st.status === 'open', patch: { status: st.status === 'open' ? '' : 'open' } },
  ], close));
}
function dateMenu(el, close) {
  const lo = '2014-12', hi = monthKey(db.months - 1);
  const f = h('input', { type: 'month', id: 'from', placeholder: 'YYYY-MM', min: lo, max: hi, value: st.from != null ? monthKey(st.from) : lo });
  const t = h('input', { type: 'month', id: 'to', placeholder: 'YYYY-MM', min: lo, max: hi, value: st.to != null ? monthKey(st.to) : hi });
  const years = [...new Set(db.man.years.map((y) => y.y))].reverse();
  el.append(
    h('form', { class: 'dates', onsubmit: (e) => {
      e.preventDefault();
      let a = parseMonth(f.value), b = parseMonth(t.value);
      if (a != null && b != null && a > b) [a, b] = [b, a];
      if (a != null && a <= parseMonth(lo)) a = null; // the whole range is no filter
      if (b === db.months - 1) b = null;
      close(true); go({ from: a, to: b });
    } }, h('label', { for: 'from' }, 'From', f), h('label', { for: 'to' }, 'To', t), h('button', { class: 'btn', type: 'submit' }, 'Show dates')),
    h('div', { class: 'years' }, years.map((y) => {
      const a = (y - 2014) * 12, b = Math.min(a + 11, db.months - 1);
      return h('button', { type: 'button', 'aria-pressed': st.from === a && st.to === b ? 'true' : null, onclick: () => { close(true); go({ from: a, to: b }); } }, y);
    })));
}
