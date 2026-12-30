// Trends, the neighborhood part: who asks 311 to clean up, and do some wait longer than others?
//
// Always the whole city, whatever place is chosen: one neighborhood alone has nothing to be compared with. The other
// filters do count. Places with too few residents to describe (parks, the airport) come without figures and stay out.
import { db, st, select, halfLife, thinMonths, hoodName, linkTo, visit, loadHoods } from './store.js';
import { h, s, num, pct, plural, typical, showTip, hideTip, fitted } from './ui.js';
import { eachRing } from './context.js';

/** A finger cannot point first, so on a touch screen a tap shows the figures and does not leave the page. */
const hovers = matchMedia('(hover: hover)'), open = (x) => { hideTip(); visit(linkTo({ hood: x.name })); };
const PLACE = ['hood', 'area', 'zip', 'at'], FEED = 11; // the city's records begin in month 11, December 2014
const money = (v) => (v >= 200000 ? '$200,000 or more' : `$${num(Math.round(v / 1000) * 1000)}`), short = (v) => `$${Math.round(v / 1000)}k`;
const rate1 = (v) => (v >= 10 ? num(Math.round(v)) : v.toFixed(1));

/** Everything the cards share: photos and photos per 1,000 residents a year for each neighborhood that has figures. */
function measure(f) {
  const rows = select({ skip: PLACE }), by = new Map();
  for (const r of rows) if (db.h[r] >= 0) (by.get(db.h[r]) || by.set(db.h[r], []).get(db.h[r])).push(r);
  let months = 0;
  const thin = thinMonths();
  for (let m = Math.max(FEED, st.from ?? 0); m <= Math.min(db.months - 1, st.to ?? 1e6); m++) if (!thin.has(m)) months++;
  const years = Math.max(1, months) / 12;
  const list = f.income.map((income, i) => income != null && { i, name: hoodName(i), income, residents: f.residents[i], density: f.density[i], rows: by.get(i) || [] }).filter(Boolean);
  for (const x of list) { x.n = x.rows.length; x.rate = (x.n / x.residents / years) * 1000; }
  return { list, years, total: list.reduce((n, x) => n + x.n, 0) };
}
const pooled = (list, years) => (list.reduce((n, x) => n + x.n, 0) / list.reduce((n, x) => n + x.residents, 0) / years) * 1000;

/** Five groups of neighborhoods from lowest to highest income, each home to about a fifth of the residents. */
function fifths({ list, years }) {
  const sorted = list.slice().sort((a, b) => a.income - b.income), all = sorted.reduce((n, x) => n + x.residents, 0), out = Array.from({ length: 5 }, () => []);
  let upto = 0;
  for (const x of sorted) { out[Math.min(4, Math.floor(((upto + x.residents / 2) / all) * 5))].push(x); upto += x.residents; }
  return out.map((l) => {
    const rows = l.flatMap((x) => x.rows).filter((r) => db.c[r] !== -2), days = rows.filter((r) => db.c[r] >= 0).map((r) => db.c[r]).sort((a, b) => a - b);
    const open = (d) => { let lo = 0, hi = days.length; while (lo < hi) { const m = (lo + hi) >> 1; if (days[m] <= d * 10) lo = m + 1; else hi = m; } return 1 - lo / rows.length; };
    return { list: l, from: l[0].income, to: l.at(-1).income, rate: pooled(l, years), half: halfLife(rows), n: rows.length, open };
  });
}
const thirds = (list, key) => { const v = list.map((x) => x[key]).sort((a, b) => a - b), a = v[Math.floor(v.length / 3)], b = v[Math.floor((2 * v.length) / 3)]; return (x) => (x[key] < a ? 0 : x[key] < b ? 1 : 2); };

export function neighborhoods(f, { card }) {
  const x = measure(f);
  if (x.total < 1000) return null;
  const five = fifths(x), [low, high] = [five[0], five[4]], times = high.rate / low.rate, timed = five.every((q) => q.n >= 100 && q.half != null);
  const gap = timed ? (low.half - high.half) / 10 : null, same = gap != null && Math.abs(gap) < 1;
  const asks = times >= 1.2 ? `Neighborhoods with the highest incomes send ${times.toFixed(1).replace('.0', '')} times as many graffiti photos per resident as those with the lowest.` : 'With these filters, neighborhoods with high incomes do not send clearly more photos per resident than those with low ones.';
  const wait = timed ? ` Once a report is in, ${same ? 'the wait is nearly the same' : 'the wait differs'}: half are closed within ${typical(high.half)} where incomes are highest and ${typical(low.half)} where they are lowest.` : '';
  const g = grid9(x), rise = (row) => row[2].rate / row[0].rate, packed = rise(g[0]), loose = rise(g[2]), told = packed > 1.5 * loose && loose < 1.4 && Math.min(...g.flat().map((c) => c.n)) >= 30;
  return {
    title: same ? 'Rich or poor, about the same wait' : 'Who asks, and who waits',
    text: asks + wait,
    source: `Income, age and housing are from the Census Bureau’s American Community Survey, ${f.period.replace('-', ' to ')}. This counts reports, not graffiti: few can mean clean walls or nobody asking.`,
    cards: [
      card('Income and reports, side by side', hovers.matches ? 'Point at a neighborhood to find it on both maps, or click to see its photos' : 'Tap a neighborhood to find it on both maps', maps(x), 'wide'),
      card('Is it about money?', `Each circle is a neighborhood, sized by its residents.${told ? ' In the densest ones, reports climb with income. Where homes are spread out, they do not.' : ''}`, [h('p', { class: 'key' }, h('span', { class: 'k-snow' }, 'The densest third of neighborhoods'), h('span', null, 'All others')), fitted((W) => bubbles(x, W))], 'wide'),
      card('Money, or living close together?', `Photos per 1,000 residents a year.${told ? ` Where people live packed together, the highest incomes go with ${Math.round(packed)} times the reports of the lowest. Where homes are spread out, with about as many.` : ''}`, square(g)),
      card('What busy neighborhoods have in common', 'How closely each figure goes with photos per resident. 0 is no link, 1 a perfect one.', links(f, x)),
      timed && card('Do lower-income neighborhoods wait longer?', `Hardly. After two weeks, ${pct(low.open(14))} of requests are still open where incomes are lowest, and ${pct(high.open(14))} where they are highest.`.replace('Hardly', Math.abs(low.open(14) - high.open(14)) < 0.05 ? 'Hardly' : low.open(14) > high.open(14) ? 'Yes' : 'No'), [waitKey(), fitted((W) => waits(five, W))]),
      timed && card('Five slices of the city', 'Neighborhoods from lowest to highest income, with a fifth of all residents in each row', slices(five)),
      card('The figures', `Every neighborhood with at least 1,000 residents and 400 households`, table(x), 'wide'),
    ],
  };
}

const tip = (e, x, ...more) => showTip(e.clientX, e.clientY, h('strong', null, x.name), `${money(x.income)} median income`, `${rate1(x.rate)} photos per 1,000 residents a year`, `${num(x.residents)} residents`, ...more);

// ---- two maps that point at the same place ----
const shade = (hue, v) => `color-mix(in srgb, var(--${hue}) ${Math.round(Math.max(0, Math.min(1, v)) * 100)}%, var(--faint))`;
function maps(x) {
  const top = Math.max(1, ...x.list.map((q) => q.rate)), lo = 20000, hi = 140000, at = new Map(x.list.map((q) => [q.i, q]));
  const box = h('div', { class: 'twins' });
  loadHoods().then((geo) => {
    const marks = []; // [neighborhood, its shape on either map]
    const light = (i) => { for (const [k, el] of marks) el.classList.toggle('lit', k === i); };
    const draw = (label, fill, legend) => {
      const W = 440, H = 480, B = [-75.283, 39.866, -74.955, 40.139], k = Math.cos((40 * Math.PI) / 180), z = Math.min(W / ((B[2] - B[0]) * k), H / (B[3] - B[1]));
      const X = (v) => (v - B[0]) * k * z, Y = (v) => H - (v - B[1]) * z;
      const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': `${label} by neighborhood. The table below has every figure.` });
      for (const g of geo.features) {
        let d = '';
        eachRing(g.geometry, (ring) => { d += `M${ring.map(([a, b]) => `${X(a).toFixed(1)},${Y(b).toFixed(1)}`).join('L')}Z`; });
        const i = g.properties.i, q = at.get(i), el = s('path', { d, class: `${q ? '' : 'none'}${st.hood === g.properties.name ? ' chosen' : ''}` });
        if (q) {
          el.style.fill = fill(q);
          el.addEventListener('pointermove', (e) => { light(i); tip(e, q); });
          el.addEventListener('click', (e) => (hovers.matches ? open(q) : (light(i), tip(e, q))));
        } else el.addEventListener('pointermove', (e) => { light(-1); showTip(e.clientX, e.clientY, h('strong', null, g.properties.name), 'Too few residents to compare'); });
        marks.push([i, el]);
        svg.append(el);
      }
      svg.addEventListener('pointerleave', () => { light(-1); hideTip(); });
      return h('figure', null, h('figcaption', null, label), svg, legend);
    };
    const scale = (hue, ends, curve) => h('div', { class: 'ramp' }, h('i', { style: { background: `linear-gradient(90deg, ${Array.from({ length: 11 }, (_, i) => shade(hue, i / 10)).join(',')})` } }), h('div', null, ends.map(([v, t]) => h('span', { style: { left: `${curve(v) * 100}%` } }, t))));
    const inc = (v) => (v - lo) / (hi - lo), hot = (v) => Math.sqrt(v / top);
    box.append(draw('Median household income', (q) => shade('blue', inc(q.income)), scale('blue', [[lo, '$20k'], [80000, '$80k'], [hi, '$140k']], inc)),
      draw('Photos per 1,000 residents a year', (q) => shade('red', hot(q.rate)), scale('red', [[0, '0'], [top / 9, rate1(top / 9)], [top * 4 / 9, rate1(top * 4 / 9)], [top, rate1(top)]], hot)));
  }).catch(() => box.closest('.card')?.remove());
  return box;
}

function bubbles(x, W) {
  const H = Math.min(520, Math.max(360, W * 0.46)), L = 40, R = 12, T = 16, B = 42, dense = thirds(x.list, 'density'), top = Math.max(1, ...x.list.map((q) => q.rate)) * 1.08;
  const lo = 10000, hi = Math.max(150000, ...x.list.map((q) => q.income + 8000)), X = (v) => L + ((v - lo) / (hi - lo)) * (W - L - R), Y = (v) => T + (1 - Math.sqrt(v / top)) * (H - T - B);
  const size = (q) => Math.max(3, Math.sqrt(q.residents) * (W < 620 ? 0.075 : 0.105)), pts = x.list.map((q) => ({ q, x: X(q.income), y: Y(q.rate), r: size(q), hot: dense(q) === 2 })).sort((a, b) => b.r - a.r);
  const ticks = [0, 1, 2, 5, 10, 20, 40, 60, 80, 120, 200].filter((v) => v <= top), kept = ticks.filter((v, i) => !i || Y(0) - Y(v) > 18).filter((v, i, a) => !i || Y(a[i - 1]) - Y(v) > 16);
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, class: 'chart bubbles', role: 'img', 'aria-label': 'Photos per 1,000 residents a year against median household income. The table below has every figure.' },
    kept.map((v) => [s('line', { class: 'grid', x1: L, x2: W - R, y1: Y(v), y2: Y(v) }), s('text', { class: 'tick', x: L - 8, y: Y(v) + 4, 'text-anchor': 'end' }, v)]),
    [20, 40, 60, 80, 100, 120, 140].filter((v, i) => W > 520 || i % 2 === 0).map((v) => s('text', { class: 'tick', x: X(v * 1000), y: H - 21, 'text-anchor': 'middle' }, `$${v}k`)),
    s('text', { class: 'tick', x: (L + W - R) / 2, y: H - 3, 'text-anchor': 'middle' }, 'Median household income'),
    pts.map((p) => s('circle', { class: `${p.hot ? 'hot' : ''}${st.hood === p.q.name ? ' chosen' : ''}`, cx: p.x, cy: p.y, r: p.r })));
  // Names for the loudest places, the quietest rich ones and the chosen one, as far as they fit.
  const by = (fn) => x.list.slice().sort(fn), rich = by((a, b) => b.income - a.income).slice(0, 45), taken = [];
  const named = [...x.list.filter((q) => q.name === st.hood), ...by((a, b) => b.rate - a.rate).slice(0, W < 620 ? 4 : 9), ...rich.sort((a, b) => a.rate - b.rate).slice(0, W < 620 ? 2 : 5), ...by((a, b) => a.income - b.income).slice(0, 3), ...by((a, b) => b.residents - a.residents).slice(0, 3)];
  for (const q of new Set(named)) {
    const p = pts.find((o) => o.q === q), wide = q.name.length * 7.2, left = p.x + p.r + 5 + wide > W - R, bx = left ? p.x - p.r - 5 - wide : p.x + p.r + 5;
    const b = [bx, p.y - 9, bx + wide, p.y + 6];
    if (b[0] < L || taken.some((o) => b[0] < o[2] && b[2] > o[0] && b[1] < o[3] && b[3] > o[1])) continue;
    taken.push(b);
    svg.append(s('text', { class: 'tag', x: left ? p.x - p.r - 5 : bx, y: p.y + 4, 'text-anchor': left ? 'end' : 'start' }, q.name));
  }
  const ring = svg.appendChild(s('circle', { class: 'ring', visibility: 'hidden' }));
  const near = (e) => {
    const b = svg.getBoundingClientRect(), px = ((e.clientX - b.left) / b.width) * W, py = ((e.clientY - b.top) / b.height) * H;
    let best = null, least = 24;
    for (const p of pts) { const d = Math.hypot(p.x - px, p.y - py) - p.r; if (d < least && (d > 0 || !best || p.r <= best.r)) { least = Math.max(0, d) || 1e-6; best = p; } }
    return best;
  };
  svg.addEventListener('pointermove', (e) => {
    const p = near(e);
    svg.style.cursor = p ? 'pointer' : '';
    if (!p) { ring.setAttribute('visibility', 'hidden'); hideTip(); return; }
    for (const [k, v] of [['cx', p.x], ['cy', p.y], ['r', p.r + 2], ['visibility', 'visible']]) ring.setAttribute(k, v);
    tip(e, p.q, `${num(p.q.density)} people per square mile`);
  });
  svg.addEventListener('pointerleave', () => { ring.setAttribute('visibility', 'hidden'); hideTip(); });
  svg.addEventListener('click', (e) => { const p = near(e); if (p) hovers.matches ? open(p.q) : tip(e, p.q); });
  return svg;
}

// ---- how packed, by how rich ----
const grid9 = ({ list, years }) => {
  const d = thirds(list, 'density'), m = thirds(list, 'income');
  return [2, 1, 0].map((r) => [0, 1, 2].map((c) => { const l = list.filter((x) => d(x) === r && m(x) === c); return { l, n: l.reduce((n, x) => n + x.n, 0), rate: l.length ? pooled(l, years) : null }; }));
};
function square(g) {
  const top = Math.max(...g.flat().map((c) => c.rate ?? 0));
  return h('div', { class: 'nine', role: 'table', 'aria-label': 'Photos per 1,000 residents a year, by how densely people live and by income' },
    h('div', { role: 'row' }, h('span', { role: 'cell' }), ['Lowest incomes', 'Middle', 'Highest incomes'].map((t) => h('span', { role: 'columnheader' }, t))),
    g.map((row, i) => h('div', { role: 'row' }, h('span', { role: 'rowheader' }, ['Packed', 'In between', 'Spread out'][i]), row.map(({ l, rate }) => {
      const v = Math.sqrt((rate ?? 0) / top);
      return h('b', { role: 'cell', class: v > 0.62 ? 'full' : '', style: { background: shade('red', v) }, onpointerleave: hideTip,
        onpointermove: (e) => l.length && showTip(e.clientX, e.clientY, h('strong', null, plural(l.length, 'neighborhood')), `Such as ${l.slice().sort((a, b) => b.n - a.n).slice(0, 3).map((q) => q.name).join(', ')}`) }, rate == null ? '' : rate1(rate));
    }))));
}

/** Spearman's rank correlation: does the order of one list follow the order of the other? */
function together(a, b) {
  const rank = (v) => { const o = v.map((_, i) => i).sort((p, q) => v[p] - v[q]), r = []; for (let i = 0; i < o.length;) { let j = i; while (j < o.length && v[o[j]] === v[o[i]]) j++; for (let k = i; k < j; k++) r[o[k]] = (i + j - 1) / 2; i = j; } return r; };
  const p = rank(a), q = rank(b), m = (a.length - 1) / 2;
  let up = 0, pp = 0, qq = 0;
  for (let i = 0; i < p.length; i++) { up += (p[i] - m) * (q[i] - m); pp += (p[i] - m) ** 2; qq += (q[i] - m) ** 2; }
  return up / Math.sqrt(pp * qq);
}
function links(f, x) {
  const rates = x.list.map((q) => q.rate);
  const rows = [['Aged 18 to 34', 'young'], ['College degree', 'degree'], ['Density', 'density'], ['Renters', 'renters'], ['Empty homes', 'vacant'], ['High incomes', 'income'], ['Poverty', 'poverty']]
    .map(([label, k]) => [label, together(x.list.map((q) => f[k][q.i]), rates)]).sort((a, b) => b[1] - a[1]);
  return [h('ol', { class: 'bars links' }, rows.map(([label, v]) => h('li', null, h('div', null, h('span', null, label), h('i', { class: v < -0.05 ? 'dn' : '', style: { width: `${Math.max(0.5, Math.abs(v) * 100)}%` } }), h('b', null, `${v < -0.005 ? '−' : ''}${Math.abs(v).toFixed(2)}`))))),
    h('p', { class: 'fine' }, 'These go together. That does not mean one causes the other. Shops, offices and visitors send photos too, and none of them count as residents.')];
}

// ---- waiting ----
const waitKey = () => h('p', { class: 'key' }, h('span', { class: 'k-snow' }, 'Lowest-income fifth'), h('span', { class: 'k-rain' }, 'Highest-income fifth'), h('span', { class: 'k-mid' }, 'The three between'));
function waits(five, W) {
  const H = 270, L = 44, R = 12, T = 10, B = 30, D = 30, x = (d) => L + (d / D) * (W - L - R), y = (p) => T + (1 - p) * (H - T - B);
  const line = (q) => { let d = `M${x(0)},${y(q.open(0))}`; for (let t = 0.25; t <= D; t += 0.25) d += `L${x(t).toFixed(1)},${y(q.open(t)).toFixed(1)}`; return d; };
  const cross = s('line', { class: 'zero', y1: T, y2: H - B, visibility: 'hidden' });
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, class: 'chart waits', role: 'img', 'aria-label': `Still open after 7 days: ${pct(five[0].open(7))} where incomes are lowest, ${pct(five[4].open(7))} where they are highest` },
    [0, 0.25, 0.5, 0.75, 1].map((p) => [s('line', { class: 'grid', x1: L, x2: W - R, y1: y(p), y2: y(p) }), s('text', { class: 'tick', x: L - 8, y: y(p) + 4, 'text-anchor': 'end' }, pct(p))]),
    [0, 5, 10, 15, 20, 25, 30].filter((d) => W > 420 || d !== 25).map((d) => s('text', { class: 'tick', x: x(d), y: H - 8, 'text-anchor': d === 30 ? 'end' : 'middle' }, d === 30 ? '30 days' : d)),
    [1, 2, 3].map((i) => s('path', { class: 'line mid', d: line(five[i]) })), s('path', { class: 'line snow', d: line(five[0]) }), s('path', { class: 'line pour', d: line(five[4]) }), cross);
  svg.addEventListener('pointermove', (e) => {
    const b = svg.getBoundingClientRect(), d = Math.max(0, Math.min(D, Math.round((((e.clientX - b.left) / b.width) * W - L) / (W - L - R) * D)));
    cross.setAttribute('visibility', 'visible'); cross.setAttribute('x1', x(d)); cross.setAttribute('x2', x(d));
    showTip(e.clientX, e.clientY, h('strong', null, `Still open after ${plural(d, 'day')}`), `${pct(five[0].open(d))} where incomes are lowest`, `${pct(five[4].open(d))} where incomes are highest`, `${five.slice(1, 4).map((q) => pct(q.open(d))).join(', ')} between`);
  });
  svg.addEventListener('pointerleave', () => { cross.setAttribute('visibility', 'hidden'); hideTip(); });
  return svg;
}
function slices(five) {
  const col = (label, get, say) => { const top = Math.max(...five.map(get)); return { label, cell: (q) => h('td', null, h('i', { style: { '--v': (get(q) / top).toFixed(4) } }), h('b', null, say(q))) }; };
  const cols = [col('Photos per 1,000 residents a year', (q) => q.rate, (q) => rate1(q.rate)), col('Days until half were closed', (q) => q.half / 10, (q) => (q.half / 10).toFixed(1))];
  return h('table', { class: 'slices' }, h('thead', null, h('tr', null, h('th', { scope: 'col' }, 'Median income'), cols.map((c) => h('th', { scope: 'col' }, c.label)))),
    h('tbody', null, five.map((q) => h('tr', null, h('th', { scope: 'row' }, `${short(q.from)} to ${short(q.to)}`), cols.map((c) => c.cell(q))))));
}

function table({ list }) {
  const cols = [['Neighborhood', (q) => q.name, null], ['Residents', (q) => q.residents, num], ['Median income', (q) => q.income, (v) => (v >= 200000 ? '$200,000+' : `$${num(v)}`)], ['People per sq mi', (q) => q.density, num], ['Photos', (q) => q.n, num], ['Per 1,000 residents a year', (q) => q.rate, rate1],
    ['Half closed after', (q) => (q.n >= 20 ? halfLife(q.rows) : null), (v) => (v == null ? '–' : typical(v))]].map(([label, get, say]) => ({ label, say, get: new Map(list.map((q) => [q, get(q)])) }));
  const body = h('tbody'), heads = [];
  const sort = (i, down) => {
    const v = cols[i].get, order = list.slice().sort((a, b) => (typeof v.get(a) === 'string' ? v.get(a).localeCompare(v.get(b)) : (v.get(a) ?? -1) - (v.get(b) ?? -1)) * (down ? -1 : 1));
    heads.forEach((th, k) => (k === i ? th.setAttribute('aria-sort', down ? 'descending' : 'ascending') : th.removeAttribute('aria-sort')));
    body.replaceChildren(...order.map((q) => h('tr', null, cols.map((c, k) => (k ? h('td', null, c.say(c.get.get(q))) : h('th', { scope: 'row' }, h('a', { href: linkTo({ hood: q.name }) }, q.name)))))));
  };
  cols.forEach((c, i) => heads.push(h('th', { scope: 'col' }, h('button', { type: 'button', onclick: () => sort(i, heads[i].getAttribute('aria-sort') !== (i ? 'descending' : 'ascending') ? i > 0 : i === 0) }, c.label))));
  sort(5, true);
  return h('details', { class: 'passes' }, h('summary', null, `Show all ${list.length} neighborhoods`), h('div', { class: 'scroll' }, h('table', { class: 'board figures' }, h('thead', null, h('tr', null, heads)), body)));
}
