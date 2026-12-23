// Trends: how long graffiti lasts, where it goes up, when people report it. Everything follows the filters.
import { db, st, linkTo, median, lastSolidMonth, hoodName, hasFilters } from './store.js';
import { h, s, num, pct, plural, typical, showTip, hideTip, street, monthLabel, fitted } from './ui.js';
import { topWalls, wallList } from './context.js';

const DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
const hour = (x) => (x % 24 === 0 ? 'midnight' : x === 12 ? 'noon' : `${x % 12} ${x < 12 ? 'am' : 'pm'}`);

export function mount(root) {
  return {
    update(rows) {
      if (!rows.length) { root.replaceChildren(h('div', { class: 'empty' }, h('h2', { class: 'tall' }, 'Nothing to chart'), h('p', null, 'No photos match these filters.'))); return; }
      const known = rows.filter((r) => db.c[r] >= 0).map((r) => db.c[r]).sort((a, b) => a - b);
      const med = median(known), scope = st.hood || st.area || (st.at && street(st.at)) || '';
      root.replaceChildren(
        h('section', { class: 'page-head' },
          h('h1', { class: 'tall' }, known.length ? `${scope ? `${scope}: half` : 'Half'} of it is gone in ${typical(med)}` : `Graffiti in ${scope || 'Philly'}`),
          h('div', null, h('p', null, `Based on ${plural(rows.length, 'photo')}${hasFilters() ? ' matching your filters' : ''}. Use the filters or the drips above to change what is counted.`))),
        h('div', { class: 'charts' },
          known.length > 20 && card('How long it stays up', `Share still on the wall, by days since the report. ${undated(rows, known)}`, fitted((w) => survival(known, w)), 'wide'),
          card('Where it goes up', 'Photos by neighborhood', hoodBars(rows)),
          card('Walls that keep getting hit', 'Addresses with the most separate photos', wallList(topWalls(rows, 12))),
          card('When people report it', 'Photos by day and hour, Philadelphia time', clock(rows), 'wide'),
          card('Is the city getting faster?', 'Typical days until buffed, by year reported', speed(rows)),
          card('Heating up, cooling off', changeNote(), change(rows)),
          db.man.coverage?.scanned > 0 && db.man.themes.length > 0 && card('What is on the wall', 'Share of scanned photos', themes(rows)),
          card('How sound is the data?', 'Checks that run on every update', quality())));
    },
    destroy: hideTip,
  };
}

const card = (title, sub, body, cls = '') => body && h('section', { class: `card ${cls}` }, h('h2', null, title), sub && h('p', { class: 'sub' }, sub), body);
const undated = (rows, known) => {
  const miss = rows.filter((r) => db.c[r] === -2).length;
  return miss ? `${num(miss)} closed requests with no published date are left out.` : `Based on ${num(known.length)} closed requests.`;
};

function survival(c, W) {
  const H = 280, L = 44, R = 16, T = 12, B = 28, DAYSX = 30;
  const x = (d) => L + (d / DAYSX) * (W - L - R), y = (p) => T + (1 - p) * (H - T - B);
  const still = (d) => { let lo = 0, hi = c.length; const t = d * 10; while (lo < hi) { const m = (lo + hi) >> 1; if (c[m] <= t) lo = m + 1; else hi = m; } return 1 - lo / c.length; };
  let line = `M${x(0)},${y(1)}`;
  for (let d = 0.25; d <= DAYSX; d += 0.25) line += `L${x(d).toFixed(1)},${y(still(d)).toFixed(1)}`;
  const m = median(c) / 10;
  const cross = s('g', { class: 'cross', visibility: 'hidden' }, s('line', { y1: T, y2: H - B }), s('circle', { r: 5 }));
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, class: 'chart', role: 'img', 'aria-label': `After 7 days ${pct(still(7))} is still up, after 30 days ${pct(still(30))}` },
    [0, 0.25, 0.5, 0.75, 1].map((p) => [s('line', { class: 'grid', x1: L, x2: W - R, y1: y(p), y2: y(p) }), s('text', { class: 'tick', x: L - 8, y: y(p) + 4, 'text-anchor': 'end' }, pct(p))]),
    [0, 5, 10, 15, 20, 25, 30].map((d) => s('text', { class: 'tick', x: x(d), y: H - 8, 'text-anchor': d === 30 ? 'end' : 'middle' }, d === 30 ? '30 days' : d)),
    s('path', { class: 'area', d: `${line}L${x(DAYSX)},${y(0)}L${x(0)},${y(0)}Z` }), s('path', { class: 'line', d: line }),
    m < DAYSX && [s('circle', { class: 'mark', cx: x(m), cy: y(0.5), r: 5 }), s('text', { class: 'note', x: x(m) + 12, y: y(0.5) - 6 }, `Half gone after ${typical(m * 10)}`)], cross);
  svg.addEventListener('pointermove', (e) => {
    const b = svg.getBoundingClientRect(), d = Math.max(0, Math.min(DAYSX, (((e.clientX - b.left) / b.width) * W - L) / (W - L - R) * DAYSX)), p = still(d);
    cross.setAttribute('visibility', 'visible');
    cross.firstChild.setAttribute('x1', x(d)); cross.firstChild.setAttribute('x2', x(d));
    cross.lastChild.setAttribute('cx', x(d)); cross.lastChild.setAttribute('cy', y(p));
    showTip(e.clientX, b.top + (y(p) / H) * b.height, h('strong', null, `${pct(p)} still up`), `${d.toFixed(1)} days after the report`);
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
  const yrs = db.man.years.map((y, i) => {
    const all = rows.filter((r) => Math.floor(db.mo[r] / 12) === i && db.c[r] !== -1), c = all.filter((r) => db.c[r] >= 0).map((r) => db.c[r]);
    return { y: y.y, n: c.length, m: c.length >= 15 ? median(c) / 10 : null, full: all.length ? c.length / all.length : 0 };
  });
  const pts = yrs.filter((p) => p.m != null);
  if (pts.length < 2) return null;
  return [fitted((w) => speedChart(yrs, pts, w)), yrs.some((p) => p.m != null && p.full < 0.7) && h('p', { class: 'fine' }, 'Hollow points: the city published a closing date for under 70% of that year, so read them loosely.')].filter(Boolean);
}
function speedChart(yrs, pts, W) {
  const H = 240, L = 34, R = 14, T = 18, B = 28, top = Math.max(5, Math.ceil(Math.max(...pts.map((p) => p.m)) / 2) * 2);
  const x = (i) => L + ((i + 0.5) / yrs.length) * (W - L - R), y = (v) => T + (1 - v / top) * (H - T - B);
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, class: 'chart', role: 'img', 'aria-label': pts.map((p) => `${p.y}: ${p.m.toFixed(1)} days`).join(', ') },
    [0, top / 2, top].map((v) => [s('line', { class: 'grid', x1: L, x2: W - R, y1: y(v), y2: y(v) }), s('text', { class: 'tick', x: L - 8, y: y(v) + 4, 'text-anchor': 'end' }, +v.toFixed(1))]),
    yrs.map((p, i) => i % 2 && s('text', { class: 'tick', x: x(i), y: H - 8, 'text-anchor': 'middle' }, p.y)),
    s('path', { class: 'line', d: `M${yrs.map((p, i) => p.m != null && `${x(i).toFixed(1)},${y(p.m).toFixed(1)}`).filter(Boolean).join('L')}` }));
  yrs.forEach((p, i) => {
    if (p.m == null) return;
    const g = s('g', { class: 'pt' }, s('circle', { cx: x(i), cy: y(p.m), r: 14, fill: 'transparent' }), s('circle', { class: p.full < 0.7 ? 'mark hollow' : 'mark', cx: x(i), cy: y(p.m), r: 4.5 }));
    g.addEventListener('pointerenter', (e) => showTip(e.clientX, e.clientY, h('strong', null, `${p.y}: ${p.m.toFixed(1)} days`), `${num(p.n)} dated closures`, p.full < 0.7 && `Only ${pct(p.full)} of that year's closures have a date`));
    g.addEventListener('pointerleave', hideTip);
    svg.append(g);
  });
  return svg;
}

const WINDOW = 12;
/** The latest full year of data, ending with the last month that looks complete. */
const span = () => { const end = lastSolidMonth(); return [end - WINDOW + 1, end]; };
const changeNote = () => { const [a, b] = span(); return `Photos from ${monthLabel(a)} to ${monthLabel(b)}, against the year before`; };
function change(rows) {
  const [a, b] = span(), now = new Map(), was = new Map();
  for (const r of rows) {
    const m = db.mo[r], i = db.h[r];
    if (i < 0) continue;
    if (m >= a && m <= b) now.set(i, (now.get(i) || 0) + 1);
    else if (m >= a - WINDOW && m < a) was.set(i, (was.get(i) || 0) + 1);
  }
  const all = [...new Set([...now.keys(), ...was.keys()])].map((i) => ({ i, a: was.get(i) || 0, b: now.get(i) || 0 })).map((x) => ({ ...x, d: x.b - x.a })).filter((x) => x.a + x.b >= 20);
  if (all.length < 4) return h('p', { class: 'fine' }, 'Not enough photos in the last two years to compare.');
  const up = all.filter((x) => x.d > 0).sort((x, y) => y.d - x.d).slice(0, 5), dn = all.filter((x) => x.d < 0).sort((x, y) => x.d - y.d).slice(0, 5);
  const max = Math.max(...[...up, ...dn].map((x) => Math.abs(x.d)));
  const row = (x) => h('li', null, h('a', { href: linkTo({ hood: hoodName(x.i) }), onpointerenter: (e) => showTip(e.clientX, e.clientY, h('strong', null, hoodName(x.i)), `${num(x.a)} → ${num(x.b)} photos`), onpointerleave: hideTip },
    h('span', null, hoodName(x.i)), h('i', { class: x.d > 0 ? 'up' : 'dn', style: { width: `${(Math.abs(x.d) / max) * 100}%` } }), h('b', null, `${x.d > 0 ? '+' : '−'}${num(Math.abs(x.d))}`)));
  return h('div', { class: 'updown' }, up.length > 0 && [h('h3', null, 'More than last year'), h('ol', { class: 'bars' }, up.map(row))], dn.length > 0 && [h('h3', null, 'Less than last year'), h('ol', { class: 'bars' }, dn.map(row))]);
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
