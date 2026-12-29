// What sits at the head of the wall: the opening statement, or a profile of the writer,
// neighborhood or address being looked at.
import { db, st, res, loadHoods, halfLife, monthPos, writerStats, hoodName, linkTo, go, rowsAtAddress } from './store.js';
import { h, s, num, plural, dateShort, street, typical, monthLabel, showTip, hideTip, pct, fitted } from './ui.js';
import { writerBySlug } from './filters.js';
import { fate } from './wall.js';
import { sprayed } from './spray.js';
import { suggestLore } from './slip.js';

let opening; // made once: the wall is laid out again as years arrive, and the paint must not start over
export function intro() {
  if (opening) return opening;
  const m = db.man, what = 'graffiti removal requests';
  const h1 = h('h1', null, h('span', { class: 'sr' }, `${num(m.total)} ${what}`));
  h1.append(sprayed(num(m.total), () => h1.classList.add('told')), h('span', { class: 'what', 'aria-hidden': 'true' }, what));
  return opening = h('section', { class: 'intro' }, h1,
    h('div', { class: 'lede' },
      h('p', null, `Each one reached 311 with a photo, and this is what was on the wall. Half were closed within ${Math.ceil(m.median_days)} days.`),
      h('p', { class: 'doors' },
        db.writers.length ? h('a', { href: linkTo({ view: 'writers' }) }, 'Most observed tags') : null,
        h('a', { href: linkTo({ view: 'map' }) }, 'Watch it spread on the map'),
        h('a', { href: linkTo({ view: 'trends' }) }, 'How long it lasts'))));
}

/** Returns the profile element for the current filters, or null. */
export function profile() {
  if (st.writer && writerBySlug(st.writer)) return writerProfile(writerBySlug(st.writer));
  if (st.at) return wallProfile(st.at);
  if (st.hood) return hoodProfile(st.hood);
  return null;
}

/** HELLO my name is */
export function sticker(name, { href, sub, tilt = 0, tone = 'red' } = {}) {
  return h(href ? 'a' : 'div', { class: `sticker ${tone}`, href, style: { '--tilt': `${tilt}deg` } },
    h('span', { class: 'hello' }, h('b', null, 'HELLO'), h('i', null, 'my name is')),
    h('span', { class: 'who', style: { '--len': Math.max(4, name.length) } }, name),
    sub && h('span', { class: 'sub' }, sub));
}

/** Time to close, shown only when it can be told: not while over half the requests are open. */
const halfFact = (rows) => { const t = halfLife(rows); return t != null && fact(typical(t), 'until half were closed'); };
const fact = (value, label) => h('div', { class: 'fact' }, h('dd', null, value), h('dt', null, label));

function writerProfile(w) {
  const idx = db.writers.indexOf(w), rows = db.writerRows.get(idx) || [];
  const parts = [
    ['Observed', w.parts.ups, `in ${plural(w.n, 'photo')}`],
    ['Spread', w.parts.spread, `across ${plural(writerStats(rows).get(idx)?.hoods.size ?? 0, 'neighborhood')}`],
    ['Run', w.parts.run, `reported in ${plural(w.months, 'month')}`],
    ['Fresh', w.parts.fresh, `last reported ${dateShort(minOf(w.last))}`],
  ];
  return h('section', { class: 'profile writer' },
    h('div', { class: `lead${w.lore ? ' told' : ''}` },
      sticker(w.name, { tilt: -2, tone: idx % 3 === 1 ? 'blue' : 'red' }),
      h('p', { class: 'rank' }, h('b', null, `No. ${num(w.rank)}`), ` of ${plural(db.writers.length, 'tag')}. All-City score ${Math.round(w.score)}`),
      w.lore ? lore(w) : h('button', { class: 'btn', type: 'button', onclick: () => suggestLore(w, 'add') }, 'Add what you know')),
    h('div', { class: 'facts-col' },
      h('h2', null, 'Observations'),
      h('ul', { class: 'meters' }, parts.map(([label, v, note]) => h('li', null,
        h('span', null, label), h('span', { class: 'meter' }, h('i', { style: { width: pct(v) } })), h('small', null, note)))),
      yearBars(w.years),
      w.variants.length > 0 && h('p', { class: 'fine' }, 'Also read as ', w.variants.slice(0, 6).join(', '), '.'),
      h('p', { class: 'fine' }, 'Names are read off photos by software. ', h('button', { class: 'link', type: 'button', onclick: () => suggestLore(w, 'misread') }, 'Report a wrong name'))),
    h('div', { class: 'facts-col' },
      miniMap(rows, { hoods: w.hoods.map((x) => x[0]) }),
      h('p', { class: 'chips' }, w.hoods.slice(0, 5).map(([i, n]) => h('a', { class: 'pill', href: linkTo({ hood: hoodName(i), writer: w.slug }) }, hoodName(i), h('small', null, num(n))))),
      w.with.length > 0 && h('p', { class: 'chips' }, h('span', { class: 'fine' }, 'Often in the same photo as'),
        w.with.map(([i]) => h('a', { class: 'pill hand', href: linkTo({ writer: db.writers[i].slug }) }, db.writers[i].name)))));
}

const MEANING = { firsthand: 'What the name means', reported: 'What the name is said to mean', motif: 'What the image means', community: 'How people read it' };
/** What has been published about a writer, with its sources. Only names in our dictionary have this. */
function lore(w) {
  const { story, meaning, aka, sources } = w.lore;
  const out = (i, ...kids) => h('a', { href: sources[i].u, target: '_blank', rel: 'noopener', 'aria-label': `Source ${i + 1}: ${sources[i].t}` }, kids);
  return h('section', { class: 'lore' },
    h('h2', { class: 'tall' }, 'Lore'),
    h('p', { class: 'story' }, story),
    meaning && h('div', { class: 'meaning' }, h('h3', null, MEANING[meaning.kind]), h('p', null, meaning.text, meaning.src.map((n) => h('sup', null, out(n - 1, n))))),
    aka && h('p', null, 'Also known as ', h('b', null, aka.join(', ')), '.'),
    h('div', { class: 'fine' },
      h('ol', { 'aria-label': 'Sources' }, sources.map(({ t, y }, i) => h('li', null, `${i + 1}. `, out(i, y ? `${t}, ${y}` : t)))),
      h('p', null, 'Matched by name. Two people can write the same one.')),
    h('p', null, h('button', { class: 'btn', type: 'button', onclick: () => suggestLore(w) }, 'Suggest a change')));
}
const minOf = (iso) => (Date.parse(`${iso.slice(0, 10)}T00:00:00Z`) - Date.UTC(2014, 0, 1)) / 60000;

function hoodProfile(name) {
  const rows = res.rows, i = db.man.hoods.indexOf(name);
  const walls = topWalls(rows, 5), names = topWriters(rows, 6);
  return h('section', { class: 'profile hood' },
    h('div', { class: 'lead' }, h('h1', { class: 'tall' }, name),
      h('dl', { class: 'facts' },
        fact(num(rows.length), 'photos'),
        halfFact(rows),
        fact(num(rows.filter((r) => db.c[r] === -1).length), 'still open'))),
    h('div', { class: 'facts-col' },
      walls.length > 0 && [h('h2', null, 'Walls that keep getting hit'), wallList(walls)],
      names.length > 0 && [h('h2', null, 'Most observed tags here'), h('p', { class: 'chips' }, names.map(([w, n]) => h('a', { class: 'pill hand', href: linkTo({ hood: name, writer: db.writers[w].slug }) }, db.writers[w].name, h('small', null, num(n)))))]),
    h('div', { class: 'facts-col' }, miniMap(rows, { hoods: [i], zoom: i })));
}

function wallProfile(at) {
  const rows = rowsAtAddress(db.addr.indexOf(at));
  if (!rows.length) return null;
  return h('section', { class: 'profile wallp' },
    h('div', { class: 'lead' }, h('h1', { class: 'tall' }, street(at)),
      h('dl', { class: 'facts' },
        fact(num(rows.length), rows.length === 1 ? 'report' : 'reports'),
        fact(dateShort(db.t[rows[0]]), 'first report'),
        halfFact(rows))),
    h('div', { class: 'facts-col wide' }, h('h2', null, 'Life of this wall'), wallLife(rows)));
}

/** Every report at one address on a single line: gone up, painted out, gone up again. */
export const wallLife = (rows, current) => fitted((w) => lifeLine(rows, current, w));
function lifeLine(rows, current, W) {
  if (rows.length > 40) return lifeColumns(rows, current, W); // too many dots to tell apart
  const H = 54, M = db.months, x = (r) => 6 + (monthPos(r) / M) * (W - 12);
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, class: 'life', role: 'img', 'aria-label': `${rows.length} reports between ${dateShort(db.t[rows[0]])} and ${dateShort(db.t[rows.at(-1)])}` },
    s('line', { x1: 0, x2: W, y1: 20, y2: 20, class: 'axis' }));
  for (let y = 2015; (y - 2014) * 12 < M; y += W < 500 ? 3 : 2) svg.append(s('text', { x: 6 + (((y - 2014) * 12) / M) * (W - 12), y: H - 6, class: 'tick' }, y));
  for (const r of rows) {
    const dot = s('circle', { cx: x(r), cy: 20, r: r === current ? 8 : 5, class: `dot${r === current ? ' now' : ''}${db.c[r] === -1 ? ' open' : ''}` });
    dot.addEventListener('pointerenter', (e) => showTip(e.clientX, e.clientY, h('strong', null, dateShort(db.t[r])), fate(r)));
    dot.addEventListener('pointerleave', hideTip);
    dot.addEventListener('click', () => go({ p: db.id[r] }));
    svg.append(dot);
  }
  return svg;
}

/** The same story for walls hit constantly: reports per month as columns. */
function lifeColumns(rows, current, W) {
  const H = 96, B = 74, M = db.months, slot = (W - 12) / M, x = (m) => 6 + m * slot;
  const by = new Map();
  for (const r of rows) (by.get(db.mo[r]) || by.set(db.mo[r], []).get(db.mo[r])).push(r);
  const max = Math.max(...[...by.values()].map((v) => v.length));
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, class: 'life', role: 'img', 'aria-label': `${rows.length} reports, at most ${max} in one month` },
    s('line', { x1: 0, x2: W, y1: B, y2: B, class: 'axis' }));
  for (let y = 2015; (y - 2014) * 12 < M; y += W < 500 ? 3 : 2) svg.append(s('text', { x: x((y - 2014) * 12), y: H - 6, class: 'tick' }, y));
  for (const [m, v] of by) {
    const hh = Math.max(4, (v.length / max) * (B - 8)), w = Math.max(3, slot - 2);
    const g = s('g', { class: 'col' }, s('rect', { x: x(m) - 2, y: 0, width: Math.max(slot, 8), height: B, fill: 'transparent' }),
      s('rect', { x: x(m), y: B - hh, width: w, height: hh, rx: Math.min(2, w / 2), class: v.includes(current) ? 'now' : '' }));
    g.addEventListener('pointerenter', (e) => showTip(e.clientX, e.clientY, h('strong', null, monthLabel(m)), plural(v.length, 'report')));
    g.addEventListener('pointerleave', hideTip);
    g.addEventListener('click', () => go({ p: db.id[v[0]] }));
    svg.append(g);
  }
  return svg;
}

export function topWalls(rows, n) {
  const m = new Map();
  for (const r of rows) m.set(db.a[r], (m.get(db.a[r]) || 0) + 1);
  return [...m].filter((x) => x[1] > 1).sort((a, b) => b[1] - a[1]).slice(0, n);
}
export const topWriters = (rows, n) => [...writerStats(rows)].map(([w, x]) => [w, x.n]).sort((a, b) => b[1] - a[1]).slice(0, n);
export const wallList = (walls) => h('ol', { class: 'bars' }, walls.map(([a, n]) => h('li', null,
  h('a', { href: linkTo({ at: db.addr[a] }) }, h('span', null, street(db.addr[a])),
    h('i', { style: { width: `${(n / walls[0][1]) * 100}%` } }), h('b', null, num(n))))));

export const yearAt = (i) => db.man.years[i].y;
export function yearBars(years) {
  const max = Math.max(1, ...years);
  return h('div', { class: 'yearbars', role: 'img', 'aria-label': years.map((n, i) => `${yearAt(i)}: ${n}`).join(', ') }, years.map((n, i) => {
    const el = h('div', null, h('i', { style: { height: `${(n / max) * 100}%` } }), h('small', null, `’${String(yearAt(i)).slice(2)}`));
    el.addEventListener('pointerenter', (e) => showTip(e.clientX, e.clientY, h('strong', null, yearAt(i)), plural(n, 'photo')));
    el.addEventListener('pointerleave', hideTip);
    return el;
  }));
}

/** City outline with every matching photo as a dot. Pure SVG + canvas, no map library. */
export function miniMap(rows, { hoods = [], zoom = -1 } = {}) {
  const box = h('div', { class: 'minimap' });
  loadHoods().then((geo) => {
    let feats = geo.features, b = [-75.285, 39.865, -74.955, 40.14];
    if (zoom >= 0) {
      const f = feats.find((x) => x.properties.i === zoom);
      if (f) {
        b = [Infinity, Infinity, -Infinity, -Infinity];
        eachRing(f.geometry, (ring) => ring.forEach(([x, y]) => { b = [Math.min(b[0], x), Math.min(b[1], y), Math.max(b[2], x), Math.max(b[3], y)]; }));
        const px = (b[2] - b[0]) * 0.18, py = (b[3] - b[1]) * 0.18;
        b = [b[0] - px, b[1] - py, b[2] + px, b[3] + py];
      }
    }
    const k = Math.cos((40 * Math.PI) / 180), W = 340, H = Math.min(zoom >= 0 ? 300 : 420, Math.max(200, (W * (b[3] - b[1])) / ((b[2] - b[0]) * k)));
    const sc = Math.min(W / ((b[2] - b[0]) * k), H / (b[3] - b[1]));
    const X = (x) => W / 2 + (x - (b[0] + b[2]) / 2) * k * sc, Y = (y) => H / 2 - (y - (b[1] + b[3]) / 2) * sc;
    const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': `Map of ${rows.length} photos` });
    const set = new Set(hoods);
    for (const f of feats) {
      let d = '';
      eachRing(f.geometry, (ring) => { d += `M${ring.map(([x, y]) => `${X(x).toFixed(1)},${Y(y).toFixed(1)}`).join('L')}Z`; });
      svg.append(s('path', { d, class: set.has(f.properties.i) ? 'on' : '' }));
    }
    const step = Math.max(1, Math.ceil(rows.length / 2500));
    let dots = '';
    for (let i = 0; i < rows.length; i += step) {
      const r = rows[i];
      if (!Number.isNaN(db.lat[r])) dots += `M${X(db.lon[r]).toFixed(1)},${Y(db.lat[r]).toFixed(1)}h0`;
    }
    svg.append(s('path', { d: dots, class: 'dots' }));
    box.append(svg);
  }).catch(() => box.remove());
  return box;
}
export function eachRing(g, fn) {
  for (const poly of g.type === 'Polygon' ? [g.coordinates] : g.coordinates) poly.forEach(fn);
}
