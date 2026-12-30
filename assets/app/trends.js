// Trends: how long graffiti lasts, where it goes up, when people report it. Everything follows the filters.
// Open requests are always counted in "how long": the city closes the easy ones first, so leaving
// the open ones out would make every recent year look fast.
import { db, st, linkTo, halfLife, select, lastSolidMonth, gaps, hoodName, hasFilters, loadExtra } from './store.js';
import { h, s, num, pct, plural, typical, showTip, hideTip, street, monthLabel, fitted, reduced } from './ui.js';
import { topWalls, wallList } from './context.js';
import { weather } from './trends-weather.js';
import { neighborhoods } from './trends-hoods.js';

const DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
const hour = (x) => (x % 24 === 0 ? 'midnight' : x === 12 ? 'noon' : `${x % 12} ${x < 12 ? 'am' : 'pm'}`);

export function mount(root) {
  let turn = 0; // answers to an earlier choice of filters are thrown away
  /** A part of the page that needs a file of its own. It appears once that is in, and not at all without it. */
  const part = (name, build) => {
    const box = h('div', { class: `part ${name}` }), mine = turn;
    if (db.complete) loadExtra(name).then((data) => {
      const x = mine === turn && data && build(data, { card });
      if (x) box.replaceChildren(h('header', { class: 'page-head' }, h('h2', { class: 'tall' }, x.title), h('div', null, h('p', null, x.text), h('p', { class: 'fine' }, x.source))), h('div', { class: 'charts' }, x.cards.filter(Boolean)));
    });
    return box;
  };
  return {
    update(rows) {
      turn++;
      if (!rows.length) { root.replaceChildren(h('div', { class: 'empty' }, h('h2', { class: 'tall' }, 'Nothing to chart'), h('p', null, 'No photos match these filters.'))); return; }
      const known = rows.filter((r) => db.c[r] >= 0).map((r) => db.c[r]).sort((a, b) => a - b);
      const half = halfLife(rows), scope = st.hood || st.area || (st.at && street(st.at)) || '';
      const open = rows.filter((r) => db.c[r] === -1).length;
      root.replaceChildren(
        h('section', { class: 'page-head' },
          h('h1', { class: 'tall' }, `${scope ? `${scope}: ` : ''}${half != null ? `half closed in ${typical(half)}` : 'over half still open'}`),
          h('div', null, h('p', null, `Based on ${plural(rows.length, 'photo')}${hasFilters() ? ' matching your filters' : ''}. Use the filters or the drips above to change what is counted.`), gapNote(), jump())),
        h('div', { class: 'charts' },
          known.length > 20 && card('How long it stays up', `Share of requests still open, by days since the report. ${counted(rows, open)}`, fitted((w) => survival(known, open, half, w)), 'wide'),
          card('Where it goes up', 'Photos by neighborhood', hoodBars(rows)),
          card('Walls that keep getting hit', 'Addresses with the most separate photos', wallList(topWalls(rows, 12))),
          card('When people report it', 'Photos by day and hour, Philadelphia time', clock(rows), 'wide'),
          card('Is the city getting faster?', 'Days until half of the requests were closed, by year reported', speed(rows)),
          card('Heating up, cooling off', changeNote(), change()),
          db.man.coverage?.scanned > 0 && db.man.themes.length > 0 && card('What is on the wall', 'Share of scanned photos', themes(rows))),
        part('weather', weather),
        part('hood_stats', neighborhoods),
        h('div', { class: 'charts' }, card('How sound is the data?', 'Checks that run on every update', quality(), 'wide')));
    },
    destroy: hideTip,
  };
}

/** Down the page to a part that has a file of its own. */
function jump() {
  const parts = [['weather', 'Weather'], ['hood_stats', 'Neighborhoods']].filter(([k]) => db.man.files?.[k]);
  return parts.length > 0 && h('p', { class: 'jump' }, 'Jump to ', parts.map(([k, label]) => h('button', { class: 'btn', type: 'button', onclick: () => document.querySelector(`.part.${k}`)?.scrollIntoView({ behavior: reduced.matches ? 'auto' : 'smooth' }) }, label)));
}

const card = (title, sub, body, cls = '') => body && h('section', { class: `card ${cls}` }, h('h2', null, title), sub && h('p', { class: 'sub' }, sub), body);
const counted = (rows, open) => {
  const miss = rows.filter((r) => db.c[r] === -2).length;
  return `${open ? `That includes ${plural(open, 'request')} the city has never closed.` : 'All of them have been closed.'}${miss ? ` ${num(miss)} with no published closing date ${miss === 1 ? 'is' : 'are'} left out.` : ''}`;
};

function survival(c, open, half, W) {
  const H = 280, L = 44, R = 16, T = 12, B = 28, DAYSX = 30;
  const x = (d) => L + (d / DAYSX) * (W - L - R), y = (p) => T + (1 - p) * (H - T - B);
  const still = (d) => { let lo = 0, hi = c.length; const t = d * 10; while (lo < hi) { const m = (lo + hi) >> 1; if (c[m] <= t) lo = m + 1; else hi = m; } return 1 - lo / (c.length + open); };
  let line = `M${x(0)},${y(1)}`;
  for (let d = 0.25; d <= DAYSX; d += 0.25) line += `L${x(d).toFixed(1)},${y(still(d)).toFixed(1)}`;
  const m = half == null ? Infinity : half / 10;
  const cross = s('g', { class: 'cross', visibility: 'hidden' }, s('line', { y1: T, y2: H - B }), s('circle', { r: 5 }));
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, class: 'chart', role: 'img', 'aria-label': `After 7 days ${pct(still(7))} are still open, after 30 days ${pct(still(30))}` },
    [0, 0.25, 0.5, 0.75, 1].map((p) => [s('line', { class: 'grid', x1: L, x2: W - R, y1: y(p), y2: y(p) }), s('text', { class: 'tick', x: L - 8, y: y(p) + 4, 'text-anchor': 'end' }, pct(p))]),
    [0, 5, 10, 15, 20, 25, 30].map((d) => s('text', { class: 'tick', x: x(d), y: H - 8, 'text-anchor': d === 30 ? 'end' : 'middle' }, d === 30 ? '30 days' : d)),
    s('path', { class: 'area', d: `${line}L${x(DAYSX)},${y(0)}L${x(0)},${y(0)}Z` }), s('path', { class: 'line', d: line }),
    m < DAYSX && [s('circle', { class: 'mark', cx: x(m), cy: y(0.5), r: 5 }), s('text', { class: 'note', x: x(m) + 12, y: y(0.5) - 6 }, `Half closed after ${typical(half)}`)], cross);
  svg.addEventListener('pointermove', (e) => {
    const b = svg.getBoundingClientRect(), d = Math.max(0, Math.min(DAYSX, (((e.clientX - b.left) / b.width) * W - L) / (W - L - R) * DAYSX)), p = still(d);
    cross.setAttribute('visibility', 'visible');
    cross.firstChild.setAttribute('x1', x(d)); cross.firstChild.setAttribute('x2', x(d));
    cross.lastChild.setAttribute('cx', x(d)); cross.lastChild.setAttribute('cy', y(p));
    showTip(e.clientX, b.top + (y(p) / H) * b.height, h('strong', null, `${pct(p)} still open`), `${d.toFixed(1)} days after the report`);
  });
  svg.addEventListener('pointerleave', () => { cross.setAttribute('visibility', 'hidden'); hideTip(); });
  return svg;
}

function hoodBars(rows) {
  const m = new Map();
  for (const r of rows) if (db.h[r] >= 0) m.set(db.h[r], (m.get(db.h[r]) || 0) + 1);
  const top = [...m].sort((a, b) => b[1] - a[1]).slice(0, 12);
  if (!top.length) return null;
  return bars(top.map(([i, n]) => [hoodName(i), n, linkTo({ hood: hoodName(i) })]));
}
const bars = (items, fmt = num) => h('ol', { class: 'bars' }, items.map(([label, n, href]) => h('li', null,
  h('a', { href }, h('span', null, label), h('i', { style: { width: `${(n / items[0][1]) * 100}%` } }), h('b', null, fmt(n))))));

function clock(rows) {
  const g = Array.from({ length: 7 }, () => new Uint32Array(24));
  for (const r of rows) { const t = db.t[r], d = Math.floor(t / 1440); g[(d + 3) % 7][Math.floor((t % 1440) / 60)]++; } // 1 Jan 2014 was a Wednesday
  const max = Math.max(1, ...g.flatMap((x) => [...x]));
  return h('div', { class: 'clock', role: 'img', 'aria-label': 'Photos by day of week and hour', onpointerleave: hideTip },
    [1, 2, 3, 4, 5, 6, 0].map((d) => [h('span', { class: 'day' }, DAYS[d].slice(0, 3)), Array.from(g[d], (n, i) =>
      h('i', { style: { '--v': (n / max).toFixed(3) }, onpointerenter: (e) => showTip(e.clientX, e.clientY, h('strong', null, `${DAYS[d]}, ${hour(i)} to ${hour(i + 1)}`), plural(n, 'photo')) }))]),
    h('span', { class: 'day' }), Array.from({ length: 24 }, (_, i) => h('span', { class: 'hr' }, i % 6 === 0 ? hour(i) : '')));
}

function speed(rows) {
  const yrs = db.man.years.map(({ y }) => {
    const all = rows.filter((r) => Math.floor(db.mo[r] / 12) === y - 2014 && db.c[r] !== -2), t = halfLife(all);
    const open = all.length ? all.filter((r) => db.c[r] === -1).length / all.length : 0;
    return { y, n: all.length, m: all.length >= 15 && t != null ? t / 10 : null, open, stuck: all.length >= 15 && t == null };
  });
  const pts = yrs.filter((p) => p.m != null), stuck = yrs.filter((p) => p.stuck).map((p) => p.y);
  if (pts.length < 2) return null;
  const list = stuck.length > 1 ? `${stuck.slice(0, -1).join(', ')} and ${stuck.at(-1)}` : stuck[0];
  return [fitted((w) => speedChart(yrs, pts, w)),
    stuck.length > 0 && h('p', { class: 'fine' }, `No point for ${list}: over half of those requests are still marked open.`),
    yrs.some((p) => p.m != null && p.open >= LOOSE) && h('p', { class: 'fine' }, `Hollow points: at least ${pct(LOOSE)} of that year is still marked open.`)].filter(Boolean);
}
const LOOSE = 0.1;
function speedChart(yrs, pts, W) {
  const H = 240, L = 34, R = 14, T = 18, B = 28, top = Math.max(5, Math.ceil(Math.max(...pts.map((p) => p.m)) / 2) * 2);
  const x = (i) => L + ((i + 0.5) / yrs.length) * (W - L - R), y = (v) => T + (1 - v / top) * (H - T - B);
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, class: 'chart', role: 'img', 'aria-label': pts.map((p) => `${p.y}: ${p.m.toFixed(1)} days`).join(', ') },
    [0, top / 2, top].map((v) => [s('line', { class: 'grid', x1: L, x2: W - R, y1: y(v), y2: y(v) }), s('text', { class: 'tick', x: L - 8, y: y(v) + 4, 'text-anchor': 'end' }, +v.toFixed(1))]),
    yrs.map((p, i) => i % 2 && s('text', { class: 'tick', x: x(i), y: H - 8, 'text-anchor': 'middle' }, p.y)),
    s('path', { class: 'line', d: `M${yrs.map((p, i) => p.m != null && `${x(i).toFixed(1)},${y(p.m).toFixed(1)}`).filter(Boolean).join('L')}` }));
  yrs.forEach((p, i) => {
    if (p.m == null) return;
    const g = s('g', { class: 'pt' }, s('circle', { cx: x(i), cy: y(p.m), r: 14, fill: 'transparent' }), s('circle', { class: p.open >= LOOSE ? 'mark hollow' : 'mark', cx: x(i), cy: y(p.m), r: 4.5 }));
    g.addEventListener('pointerenter', (e) => showTip(e.clientX, e.clientY, h('strong', null, `${p.y}: ${p.m.toFixed(1)} days`), plural(p.n, 'request'), p.open >= 0.005 && `${pct(p.open)} still marked open`));
    g.addEventListener('pointerleave', hideTip);
    svg.append(g);
  });
  return svg;
}

const WINDOW = 12;
/** The latest full year of data, ending with the last month that looks complete. */
/** Holes in the city's feed inside the chosen dates, in words. */
function gapNote() {
  const g = gaps().filter(([a, b]) => b >= (st.from ?? 0) && a <= (st.to ?? db.months));
  if (!g.length) return null;
  const list = g.map(([a, b]) => (a === b ? `in ${monthLabel(a)}` : `from ${monthLabel(a)} to ${monthLabel(b)}`)).join(' and ');
  return h('p', { class: 'fine' }, `The city published almost no photos ${list}. Those months look quiet, but that says nothing about the walls.`);
}
const span = () => { const end = lastSolidMonth(); return [end - WINDOW + 1, end]; };
const changeNote = () => { const [a, b] = span(); return `Photos from ${monthLabel(a)} to ${monthLabel(b)}, against the year before`; };
function change() {
  const [a, b] = span(), now = new Map(), was = new Map();
  for (const r of select({ skip: ['time'] })) { // always these two years, whatever dates are chosen: half a comparison would look like growth
    const m = db.mo[r], i = db.h[r];
    if (i < 0) continue;
    if (m >= a && m <= b) now.set(i, (now.get(i) || 0) + 1);
    else if (m >= a - WINDOW && m < a) was.set(i, (was.get(i) || 0) + 1);
  }
  const all = [...new Set([...now.keys(), ...was.keys()])].map((i) => ({ i, a: was.get(i) || 0, b: now.get(i) || 0 })).map((x) => ({ ...x, d: x.b - x.a })).filter((x) => x.a + x.b >= 20);
  if (all.length < 4) return h('p', { class: 'fine' }, 'Not enough photos in those two years to compare.');
  const up = all.filter((x) => x.d > 0).sort((x, y) => y.d - x.d).slice(0, 5), dn = all.filter((x) => x.d < 0).sort((x, y) => x.d - y.d).slice(0, 5);
  const max = Math.max(...[...up, ...dn].map((x) => Math.abs(x.d)));
  const row = (x) => h('li', null, h('a', { href: linkTo({ hood: hoodName(x.i) }), onpointerenter: (e) => showTip(e.clientX, e.clientY, h('strong', null, hoodName(x.i)), `${num(x.a)} → ${num(x.b)} photos`), onpointerleave: hideTip },
    h('span', null, hoodName(x.i)), h('i', { class: x.d > 0 ? 'up' : 'dn', style: { width: `${(Math.abs(x.d) / max) * 100}%` } }), h('b', null, `${x.d > 0 ? '+' : '−'}${num(Math.abs(x.d))}`)));
  return h('div', { class: 'updown' }, up.length > 0 && [h('h3', null, 'More than the year before'), h('ol', { class: 'bars' }, up.map(row))], dn.length > 0 && [h('h3', null, 'Fewer than the year before'), h('ol', { class: 'bars' }, dn.map(row))]);
}

function themes(rows) {
  const n = new Uint32Array(db.man.themes.length); let seen = 0;
  for (const r of rows) { if (db.scan[r] !== 1 || db.q[r] < 0) continue; seen++; const t = db.th[r]; for (let i = 0; i < n.length; i++) if (t & (1 << i)) n[i]++; }
  if (seen < 20) return null;
  return bars(db.man.themes.map((t, i) => [t.label, n[i] / seen, linkTo({ theme: [t.id] })]).filter((x) => x[1] > 0.002).sort((a, b) => b[1] - a[1]).slice(0, 14), (v) => (v < 0.01 ? '<1%' : pct(v)));
}

function quality() {
  const q = db.man.quality?.checks || [];
  if (!q.length) return null;
  const list = (xs) => h('ul', { class: 'checks' }, xs.map((c) => h('li', { class: c.ok ? 'ok' : 'bad' }, h('b', null, c.ok ? 'Pass' : 'Watch'),
    h('span', null, c.name.replace(/_/g, ' ').replace(/^./, (x) => x.toUpperCase()), c.detail && h('small', null, c.detail)))));
  const bad = q.filter((c) => !c.ok), good = q.filter((c) => c.ok);
  return [bad.length ? list(bad) : null, h('details', { class: 'passes' }, h('summary', null, `${good.length} of ${q.length} checks pass`), list(good))].filter(Boolean);
}
