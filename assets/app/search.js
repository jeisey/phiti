// One search box: writers, neighborhoods, addresses, styles, or any words read off a wall.
import { db, go, CLEAR, hoodName } from './store.js';
import { h, num, street } from './ui.js';

const input = document.getElementById('search'), box = document.getElementById('search-results');
let items = [], at = -1, counts = null;

export function initSearch() {
  input.addEventListener('input', update);
  input.addEventListener('focus', update);
  input.addEventListener('blur', () => setTimeout(() => { if (!box.contains(document.activeElement)) shut(); }, 120));
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); move(e.key === 'ArrowDown' ? 1 : -1); }
    else if (e.key === 'Enter') { e.preventDefault(); if (at >= 0) pick(items[at]); else enter(); }
    else if (e.key === 'Escape') { shut(); input.blur(); }
  });
  addEventListener('keydown', (e) => {
    if (e.key === '/' && !/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName) && !document.querySelector('dialog[open]')) { e.preventDefault(); input.focus(); input.select(); }
  });
}
const shut = () => { box.hidden = true; input.setAttribute('aria-expanded', 'false'); input.removeAttribute('aria-activedescendant'); at = -1; };
const pick = (it) => { input.value = ''; shut(); input.blur(); go({ ...CLEAR, view: it.view || keepView(), ...it.patch, p: null }); };
const keepView = () => (location.hash.startsWith('#/map') ? 'map' : 'wall');
/** Enter goes to the place or writer of exactly that name, if there is one, else searches everything. */
function enter() {
  const q = input.value.trim(), same = (x) => x.label.toLowerCase() === q.toLowerCase();
  if (q) pick(items.find((it) => !it.patch.theme && same(it)) || { patch: { q } });
}

function tallies() {
  if (counts?.size === db.loaded.size) return counts;
  const a = new Uint32Array(db.addr.length), hd = new Uint32Array(db.man.hoods.length);
  for (let r = 0; r < db.N; r++) if (db.mo[r] >= 0 && db.first[r] === -1) { a[db.a[r]]++; if (db.h[r] >= 0) hd[db.h[r]]++; }
  return (counts = { size: db.loaded.size, a, hd });
}

function update() {
  const q = input.value.trim().toLowerCase();
  items = [];
  if (!q) { shut(); return; }
  const terms = q.split(/\s+/), c = tallies(), all = (x) => terms.every((t) => x.includes(t));
  const rank = (x) => (x.startsWith(q) ? 0 : 1);
  const push = (group, xs) => xs.forEach((x, i) => items.push({ ...x, group: i ? null : group }));
  push('Writers', db.writers.filter((w) => w.name.toLowerCase().includes(q)).sort((a, b) => rank(a.name.toLowerCase()) - rank(b.name.toLowerCase()) || a.rank - b.rank)
    .slice(0, 5).map((w) => ({ label: w.name, n: w.n, cls: 'hand', patch: { writer: w.slug } })));
  push('Neighborhoods', db.man.hoods.map((x, i) => ({ label: x, n: c.hd[i], patch: { hood: hoodName(i) } })).filter((x) => x.n && all(x.label.toLowerCase()))
    .sort((a, b) => rank(a.label.toLowerCase()) - rank(b.label.toLowerCase()) || b.n - a.n).slice(0, 4));
  if (/^\d{3,5}$/.test(q)) push('ZIP codes', db.man.zips.filter((z) => z.startsWith(q)).slice(0, 4).map((z) => ({ label: z, patch: { zip: z } })));
  if (db.man.coverage?.scanned) push('Styles and subjects', db.man.themes.filter((t) => t.label.toLowerCase().includes(q)).slice(0, 4).map((t) => ({ label: t.label, patch: { theme: [t.id] } })));
  const hits = [];
  db.addr.forEach((a, i) => { if (all(a.toLowerCase())) hits.push(i); });
  push('Addresses', hits.sort((a, b) => c.a[b] - c.a[a]).slice(0, 6).map((i) => ({ label: street(db.addr[i]), n: c.a[i], patch: { at: db.addr[i] } })));
  items.push({ label: `All photos matching “${input.value.trim()}”`, group: 'Everything', patch: { q: input.value.trim() } });
  at = -1;
  box.replaceChildren(...items.flatMap((it, i) => [
    it.group && h('div', { class: 'group', role: 'presentation' }, it.group),
    h('div', { id: `sr-${i}`, role: 'option', 'aria-selected': 'false', class: it.cls, onmousedown: (e) => e.preventDefault(), onclick: () => pick(it) }, // a click, so a swipe can scroll the list
      h('span', null, it.label), it.n != null && h('small', null, num(it.n))),
  ]).filter(Boolean));
  box.hidden = false;
  input.setAttribute('aria-expanded', 'true');
}
function move(d) {
  if (box.hidden) update();
  if (!items.length) return;
  at = (at + d + items.length + (at < 0 && d < 0 ? 1 : 0)) % items.length;
  box.querySelectorAll('[role=option]').forEach((el, i) => {
    el.setAttribute('aria-selected', String(i === at));
    if (i === at) { el.scrollIntoView({ block: 'nearest' }); input.setAttribute('aria-activedescendant', el.id); }
  });
}
