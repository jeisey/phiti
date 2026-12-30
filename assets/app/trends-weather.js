// Trends, the weather part: do people still report graffiti when it pours, snows or freezes?
//
// Every comparison is against "usual": the same weekday in the four weeks before and after. Spring is busier than
// winter and Monday busier than Sunday, so a plain average would mistake the calendar for the weather.
import { db, st, select, thinMonths, photoRow } from './store.js';
import { h, s, num, pct, plural, showTip, hideTip, fitted, toDate, dateShort } from './ui.js';
import { tile } from './wall.js';

const DAY = 1440, MONTHS = 'JFMAMJJASOND';
const dayName = (d) => toDate(d * DAY).toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
const monthOf = (d) => { const x = toDate(d * DAY); return (x.getUTCFullYear() - 2014) * 12 + x.getUTCMonth(); };
export const signed = (x) => { const n = Math.round(x * 100); return `${n < 0 ? '−' : n > 0 ? '+' : ''}${Math.abs(n)}%`; };

const perDay = (rows, n) => { const c = new Float64Array(n); for (const r of rows) { const d = Math.floor(db.t[r] / DAY); if (d < n) c[d]++; } return c; };
/** The average of the same weekday in the four weeks on either side, or NaN where too few of those can be used. */
function usualFor(count, skip) {
  return count.map((_, d) => {
    let sum = 0, k = 0;
    for (let w = -4; w <= 4; w++) { const i = d + 7 * w; if (w && i >= 0 && i < count.length && !skip[i]) { sum += count[i]; k++; } }
    return k >= 4 ? sum / k : NaN;
  });
}

const BURST = 3;
let city; // days no comparison may use, decided once for the whole city: before the feed began, holes in it, and bursts
function cityDays(n) {
  if (city?.n === n) return city;
  const all = [];
  for (let r = 0; r < db.N; r++) if (db.mo[r] >= 0 && db.first[r] === -1) all.push(r);
  const count = perDay(all, n), thin = thinMonths(), start = count.findIndex((x) => x > 0);
  const skip = Uint8Array.from(count, (_, d) => (d < start || thin.has(monthOf(d)) ? 1 : 0));
  const usual = usualFor(count, skip);
  let bursts = 0;
  for (let d = 0; d < n; d++) if (!skip[d] && count[d] >= 30 && count[d] > BURST * usual[d]) { skip[d] = 2; bursts++; }
  return city = { n, skip, bursts };
}

/** Photos per day for the current filters, what would be usual, and the days that count. */
function daily(w) {
  const { skip, bursts } = cityDays(w.n), rows = select({ skip: ['time'] }), count = perDay(rows, w.n), usual = usualFor(count, skip), days = [];
  for (let d = 0; d < w.n; d++) {
    const m = monthOf(d);
    if (!skip[d] && !Number.isNaN(usual[d]) && m >= (st.from ?? 0) && m <= (st.to ?? 1e6)) days.push(d);
  }
  return { w, rows, count, usual, days, ok: new Set(days), bursts, skip };
}

/** How far these days ran above or below usual, with the 95% range that chance leaves open. */
function effect(x, days) {
  let n = 0, e = 0, v = 0;
  for (const d of days) { n += x.count[d]; e += x.usual[d]; }
  const ratio = n / e;
  for (const d of days) v += (x.count[d] - ratio * x.usual[d]) ** 2;
  return { days: days.length, n, e, by: ratio - 1, give: (1.96 * Math.sqrt(v)) / e, enough: days.length >= 8 && e >= 40 };
}

const KINDS = [
  ['freeze', 'Freezing all day', 'the high stayed at 32°F or below', (w, d) => w.hi[d] <= 32],
  ['snow', 'An inch of snow', 'or more', (w, d) => w.snow[d] >= 10],
  ['pour', 'An inch of rain', 'or more, and no snow', (w, d) => w.rain[d] >= 100 && !w.snow[d]],
  ['wind', 'Very windy', 'gusts of 40 mph or more', (w, d) => w.gust[d] >= 40],
  ['heat', 'Very hot', '90°F or more', (w, d) => w.hi[d] >= 90],
  ['wet', 'Some rain', 'a tenth of an inch up to an inch', (w, d) => w.rain[d] >= 10 && w.rain[d] < 100 && !w.snow[d]],
  ['fair', 'Dry and mild', '55 to 79°F, no rain, no strong wind', (w, d) => w.hi[d] >= 55 && w.hi[d] < 80 && !w.rain[d] && w.gust[d] < 30],
];
const known = (w, d) => w.hi[d] != null && w.rain[d] != null && w.snow[d] != null;

/** { head, cards } for the weather data `w` (site-data/weather.json), or null when these filters leave too little. */
export function weather(w, { card }) {
  const x = daily(w), sum = x.days.reduce((n, d) => n + x.count[d], 0);
  if (sum < 300 || x.days.length < 200) return null;
  const kinds = KINDS.map(([id, label, note, is]) => ({ id, label, note, ...effect(x, x.days.filter((d) => known(w, d) && is(w, d))) })).filter((k) => k.enough);
  const of = Object.fromEntries(kinds.map((k) => [k.id, k])), sure = (k) => k && k.by + k.give < 0;
  const cold = sure(of.freeze), list = (ids) => ids.filter((id) => sure(of[id])).map((id, i) => `${i ? of[id].label.toLowerCase() : of[id].label} ${i ? '' : 'means '}${pct(-of[id].by)} fewer`).join(', ');
  const others = list(cold ? ['snow', 'pour'] : ['snow', 'pour', 'wind', 'heat']);
  return {
    title: cold ? 'The cold keeps people in' : others ? 'Bad weather keeps some people in' : 'Rain or shine',
    text: cold ? `When it never gets above freezing, 311 gets ${pct(-of.freeze.by)} fewer graffiti photos than usual.${others && ` ${others}.`}`
      : others ? `${others} graffiti photos than usual. With these filters, the cold makes no clear difference.` : 'With these filters, no kind of bad weather clearly changes how many photos people send.',
    source: ['Weather is NOAA’s daily record for Philadelphia International Airport', `, through ${dateShort((w.n - 1) * DAY)}.`].join(''),
    cards: [
      kinds.length > 2 && card('Do people report in bad weather?', 'Photos per day compared with usual: the same weekday in the four weeks before and after', [fitted((W) => swing(kinds, W)), fine(x)], 'wide'),
      card('Every day, by its temperature', `Each dot is one day. The line is the average for each five degrees.`, [key(), fitted((W) => cloud(x, W))], 'wide'),
      card('Which months are busiest?', busiest(x), fitted((W) => months(x, W))),
      echo(x, card),
      records(x, card),
    ],
  };
}

const fine = (x) => h('p', { class: 'fine' }, `A day can count in more than one row. The thin line is the range chance alone leaves open (95%). ${x.bursts ? `Left out everywhere here: ${plural(x.bursts, 'day')} on which the city got over three times its usual number, which would drown out any weather.` : ''}`);

/** Diverging bars around "a usual day". */
function swing(kinds, W) {
  const small = W < 620, step = small ? 78 : 46, T = 26, L = small ? 0 : 250, H = T + kinds.length * step + 6, LABEL = 52; // room for a figure at either end
  const low = Math.max(0.1, ...kinds.map((k) => k.give - k.by)), high = Math.max(0.02, ...kinds.map((k) => k.by + k.give));
  const x = (v) => L + LABEL + ((v + low) / (low + high)) * (W - L - 2 * LABEL);
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, class: 'chart swing', role: 'img', 'aria-label': kinds.map((k) => `${k.label}: ${signed(k.by)}`).join(', ') },
    s('line', { class: 'zero', x1: x(0), x2: x(0), y1: T - 6, y2: H }), s('text', { class: 'tick', x: x(0), y: 12, 'text-anchor': 'middle' }, 'A usual day'));
  kinds.forEach((k, i) => {
    const y = T + i * step, mid = y + (small ? 53 : step / 2), a = Math.min(x(0), x(k.by)), wide = Math.abs(x(k.by) - x(0)), left = k.by < 0;
    const lo = x(k.by - k.give), hi = x(k.by + k.give), end = left ? Math.min(a, lo) - 8 : Math.max(a + wide, hi) + 8;
    const g = s('g', { class: 'swing-row' }, s('rect', { x: 0, y, width: W, height: step, fill: 'transparent' }),
      s('text', { class: 'name', x: 0, y: small ? y + 18 : mid - 2 }, k.label), s('text', { class: 'tick', x: 0, y: small ? y + 34 : mid + 15 }, k.note),
      s('path', { class: left ? 'dn' : 'up', d: cap(x(0), x(k.by), mid - 9, 18) }), s('line', { class: 'range', x1: lo, x2: hi, y1: mid, y2: mid }),
      s('text', { class: 'note', x: end, y: mid + 5, 'text-anchor': left ? 'end' : 'start' }, signed(k.by)));
    g.addEventListener('pointermove', (e) => showTip(e.clientX, e.clientY, h('strong', null, `${signed(k.by)} on ${plural(k.days, 'day')}`), `${(k.n / k.days).toFixed(1)} photos a day, where ${(k.e / k.days).toFixed(1)} is usual`, `Between ${signed(k.by - k.give)} and ${signed(k.by + k.give)}, allowing for chance`));
    g.addEventListener('pointerleave', hideTip);
    svg.append(g);
  });
  return svg;
}
/** A bar from `a` to `b`, square at `a` and rounded at `b`. */
export function cap(a, b, y, t) {
  const r = Math.min(4, Math.abs(b - a), t / 2), k = b < a ? -1 : 1;
  return `M${a},${y}H${b - k * r}Q${b},${y} ${b},${y + r}V${y + t - r}Q${b},${y + t} ${b - k * r},${y + t}H${a}Z`;
}

const key = () => h('p', { class: 'key' }, h('span', { class: 'k-dry' }, 'Dry'), h('span', { class: 'k-rain' }, 'Rain, a tenth of an inch or more'), h('span', { class: 'k-snow' }, 'Snow'));
const speckle = (d, k) => { const v = Math.sin(d * 12.9898 + k * 78.233) * 43758.5453; return v - Math.floor(v) - 0.5; }; // whole degrees and whole photos would stack

function cloud(x, W) {
  const { w, count } = x, H = Math.min(440, Math.max(300, W * 0.4)), L = 40, R = 10, T = 14, B = 40;
  const days = x.days.filter((d) => known(w, d)), max = Math.max(...days.map((d) => count[d])), top = Math.ceil((max + 1) / 20) * 20 || 20;
  const t0 = Math.floor(Math.min(...days.map((d) => w.hi[d])) / 10) * 10, t1 = Math.ceil(Math.max(...days.map((d) => w.hi[d])) / 10) * 10;
  const X = (t) => L + ((t - t0) / (t1 - t0)) * (W - L - R), Y = (n) => T + (1 - Math.sqrt(Math.max(0, n)) / Math.sqrt(top)) * (H - T - B);
  const pts = days.map((d) => ({ d, x: X(w.hi[d] + speckle(d, 1) * 0.9), y: Y(count[d] + speckle(d, 2) * 0.7), k: w.snow[d] > 0 ? 'snow' : w.rain[d] >= 10 ? 'rain' : 'dry' }));
  const dots = (k) => s('path', { class: `dots ${k}`, d: pts.filter((p) => p.k === k).map((p) => `M${p.x.toFixed(1)},${p.y.toFixed(1)}h0`).join('') });
  const bins = [];
  for (let t = t0; t < t1; t += 5) { const b = days.filter((d) => w.hi[d] >= t && w.hi[d] < t + 5); if (b.length >= 8) bins.push([t + 2.5, b.reduce((n, d) => n + count[d], 0) / b.length]); }
  const ring = s('circle', { class: 'ring', r: 6, visibility: 'hidden' });
  const ticks = [0, 5, 10, 20, 40, 60, 80, 120, 160, 240].filter((v) => v <= top && (v === 0 || Y(0) - Y(v) > 16));
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, class: 'chart cloud', style: `--dot: ${W < 620 ? 3 : 4.5}px`, role: 'img', 'aria-label': `Average photos a day by high temperature: ${bins.map(([t, n]) => `around ${Math.round(t)} degrees, ${n.toFixed(0)}`).join('; ')}` },
    ticks.map((v) => [s('line', { class: 'grid', x1: L, x2: W - R, y1: Y(v), y2: Y(v) }), s('text', { class: 'tick', x: L - 8, y: Y(v) + 4, 'text-anchor': 'end' }, v)]),
    Array.from({ length: (t1 - t0) / 10 + 1 }, (_, i) => t0 + i * 10).filter((t) => W > 520 || (t / 10) % 2 === 0).map((t) => s('text', { class: 'tick', x: X(t), y: H - 20, 'text-anchor': 'middle' }, `${t}°`)),
    s('text', { class: 'tick', x: (L + W - R) / 2, y: H - 3, 'text-anchor': 'middle' }, 'High temperature that day'),
    dots('dry'), dots('rain'), dots('snow'),
    s('path', { class: 'halo', d: `M${bins.map(([t, n]) => `${X(t).toFixed(1)},${Y(n).toFixed(1)}`).join('L')}` }), s('path', { class: 'line thick', d: `M${bins.map(([t, n]) => `${X(t).toFixed(1)},${Y(n).toFixed(1)}`).join('L')}` }), ring);
  svg.addEventListener('pointermove', (e) => {
    const b = svg.getBoundingClientRect(), px = ((e.clientX - b.left) / b.width) * W, py = ((e.clientY - b.top) / b.height) * H;
    let best = null, near = 28 ** 2;
    for (const p of pts) { const q = (p.x - px) ** 2 + (p.y - py) ** 2; if (q < near) { near = q; best = p; } }
    if (!best) { ring.setAttribute('visibility', 'hidden'); hideTip(); return; }
    ring.setAttribute('visibility', 'visible'); ring.setAttribute('cx', best.x); ring.setAttribute('cy', best.y);
    showTip(b.left + (best.x / W) * b.width, b.top + (best.y / H) * b.height, h('strong', null, plural(count[best.d], 'photo')), dayName(best.d), sky(w, best.d));
  });
  svg.addEventListener('pointerleave', () => { ring.setAttribute('visibility', 'hidden'); hideTip(); });
  return svg;
}
const sky = (w, d) => [`High ${w.hi[d]}°F`, w.snow[d] > 0 && `${w.snow[d] / 10} in of snow`, w.rain[d] > 0 && !w.snow[d] && `${(w.rain[d] / 100).toFixed(2)} in of rain`, w.gust[d] >= 40 && `gusts to ${w.gust[d]} mph`].filter(Boolean).join(', ');

/** The hundred busiest days next to all days: is there such a thing as reporting weather? */
function busiest(x) {
  const mid = (a) => a.slice().sort((p, q) => p - q)[a.length >> 1], days = x.days.filter((d) => known(x.w, d));
  const top = days.slice().sort((a, b) => x.count[b] - x.count[a]).slice(0, 100), dry = (l) => l.filter((d) => !x.w.rain[d]).length / l.length;
  if (days.length < 1000) return 'Photos per day, averaged over the years, with the usual high below';
  return `Photos per day, averaged over the years. The 100 busiest days had ordinary weather: a typical high of ${mid(top.map((d) => x.w.hi[d]))}°F, and ${pct(dry(top))} were dry. Over all days it is ${mid(days.map((d) => x.w.hi[d]))}°F and ${pct(dry(days))}.`;
}
function months(x, W) {
  const H = 268, T = 24, B = 58, L = 30, m = Array.from({ length: 12 }, () => ({ n: 0, days: 0, hi: 0 }));
  const by = new Map(); // only years with all twelve months, so that no month leans on the busy years
  for (const d of x.days) { const k = monthOf(d), y = Math.floor(k / 12); (by.get(y) || by.set(y, new Set()).get(y)).add(k % 12); }
  const full = new Set([...by].filter(([, v]) => v.size === 12).map(([y]) => y));
  for (const d of x.days) { const k = monthOf(d); if (full.size && !full.has(Math.floor(k / 12))) continue; const o = m[k % 12]; o.n += x.count[d]; o.days++; o.hi += x.w.hi[d] ?? 0; }
  const avg = m.map((o) => (o.days ? o.n / o.days : 0)), top = Math.max(...avg) * 1.02, best = avg.indexOf(Math.max(...avg));
  const slot = (W - L) / 12, bw = Math.min(24, slot - 4), Y = (v) => T + (1 - v / top) * (H - T - B), digits = top < 10 ? 1 : 0;
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, class: 'chart months', role: 'img', 'aria-label': avg.map((v, i) => `${name(i)} ${v.toFixed(1)}`).join(', ') },
    [0, 0.5, 1].map((p) => { const v = p * (top / 1.02); return [s('line', { class: 'grid', x1: L, x2: W, y1: Y(v), y2: Y(v) }), s('text', { class: 'tick', x: L - 6, y: Y(v) + 4, 'text-anchor': 'end' }, v.toFixed(p && digits))]; }));
  avg.forEach((v, i) => {
    const cx = L + (i + 0.5) * slot, y = Y(v), r = Math.min(4, H - B - y), hi = m[i].days ? Math.round(m[i].hi / m[i].days) : null;
    const g = s('g', { class: i === best ? 'col best' : 'col' }, s('rect', { x: L + i * slot, y: 0, width: slot, height: H, fill: 'transparent' }),
      s('path', { d: `M${cx - bw / 2},${H - B}V${y + r}Q${cx - bw / 2},${y} ${cx - bw / 2 + r},${y}H${cx + bw / 2 - r}Q${cx + bw / 2},${y} ${cx + bw / 2},${y + r}V${H - B}Z` }),
      i === best && s('text', { class: 'note', x: cx, y: y - 7, 'text-anchor': 'middle' }, v.toFixed(digits)),
      s('text', { class: 'tick', x: cx, y: H - B + 18, 'text-anchor': 'middle' }, MONTHS[i]), hi != null && s('text', { class: 'tick', x: cx, y: H - B + 38, 'text-anchor': 'middle' }, `${hi}°`));
    g.addEventListener('pointermove', (e) => showTip(e.clientX, e.clientY, h('strong', null, `${v.toFixed(1)} photos a day`), `${name(i)}, usual high ${hi}°F`));
    g.addEventListener('pointerleave', hideTip);
    svg.append(g);
  });
  return svg;
}
const name = (i) => new Date(Date.UTC(2020, i, 1)).toLocaleDateString('en-US', { month: 'long', timeZone: 'UTC' });

/** The days after a storm: does the quiet last, and do people catch up? */
const AFTER = 7;
function echo(x, card) {
  const storms = [['snow', 'An inch of snow', 1], ['pour', 'An inch of rain', 2]].map(([id, label, k]) => {
    const is = KINDS.find((q) => q[0] === id)[3], hit = new Set();
    for (let d = 0; d < x.w.n; d++) if (known(x.w, d) && is(x.w, d)) hit.add(d);
    const steps = Array.from({ length: AFTER + 1 }, (_, lag) => effect(x, x.days.filter((d) => hit.has(d - lag))));
    const later = effect(x, x.days.filter((d) => { for (let i = 1; i <= AFTER; i++) if (hit.has(d - i) && !hit.has(d)) return true; return false; }));
    return { id, label, k, steps, later };
  }).filter((q) => q.steps.every((e) => e.enough));
  if (storms.length < 2) return null;
  const say = (q) => (Math.abs(q.later.by) < q.later.give ? 'at about the usual level' : `${pct(Math.abs(q.later.by))} ${q.later.by < 0 ? 'below' : 'above'} usual`);
  return card('Do they catch up after a storm?', `Over the week after an inch of snow, reports run ${say(storms[0])}. After an inch of rain, they run ${say(storms[1])}.`,
    [h('p', { class: 'key' }, h('span', { class: 'k-snow' }, 'Snow'), h('span', { class: 'k-rain' }, 'Rain')), fitted((W) => echoChart(storms, W))]);
}
function echoChart(storms, W) {
  const H = 246, L = 44, R = 8, T = 10, B = 36, all = storms.flatMap((q) => q.steps);
  const lo = Math.floor(Math.min(...all.map((e) => e.by - e.give)) * 5) / 5, hi = Math.ceil(Math.max(0.1, ...all.map((e) => e.by + e.give)) * 5) / 5;
  const X = (i, k = 0) => L + ((i + 0.5) / (AFTER + 1)) * (W - L - R) + (k - 1.5) * 8, Y = (v) => T + ((hi - v) / (hi - lo)) * (H - T - B);
  const grid = []; for (let v = Math.ceil(lo * 5 - 1e-9) / 5; v <= hi + 1e-9; v += 0.2) grid.push(Math.round(v * 10) / 10);
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, class: 'chart echo', role: 'img', 'aria-label': storms.map((q) => `${q.label}: ${q.steps.map((e, i) => `day ${i} ${signed(e.by)}`).join(', ')}`).join('. ') },
    grid.map((v) => [s('line', { class: v ? 'grid' : 'zero', x1: L, x2: W - R, y1: Y(v), y2: Y(v) }), s('text', { class: 'tick', x: L - 8, y: Y(v) + 4, 'text-anchor': 'end' }, v ? signed(v) : 'Usual')]),
    storms[0].steps.map((_, i) => s('text', { class: 'tick', x: X(i, 1.5), y: H - 16, 'text-anchor': 'middle' }, i ? `+${i}` : 'Storm')), s('text', { class: 'tick', x: W - R, y: H - 1, 'text-anchor': 'end' }, 'days later'),
    storms.map((q) => [s('path', { class: `line ${q.id}`, d: `M${q.steps.map((e, i) => `${X(i, q.k).toFixed(1)},${Y(e.by).toFixed(1)}`).join('L')}` }),
      q.steps.map((e, i) => [s('line', { class: `range ${q.id}`, x1: X(i, q.k), x2: X(i, q.k), y1: Y(e.by - e.give), y2: Y(e.by + e.give) }), s('circle', { class: `dot ${q.id}`, cx: X(i, q.k), cy: Y(e.by), r: 4.5 })])]));
  storms[0].steps.forEach((_, i) => svg.append(s('rect', { x: X(i, 1.5) - (W - L - R) / 16, y: 0, width: (W - L - R) / 8, height: H, fill: 'transparent',
    onpointermove: (e) => showTip(e.clientX, e.clientY, h('strong', null, i ? `${plural(i, 'day')} after` : 'The day itself'), storms.map((q) => h('div', null, `${signed(q.steps[i].by)} after ${q.label.toLowerCase()}`))), onpointerleave: hideTip })));
  return svg;
}

/** The most extreme day of each kind, and the photos people sent anyway. */
function records(x, card) {
  const { w, rows } = x, open = []; // any day the city was publishing, bursts included: this is about single days
  for (let d = 0; d < w.n; d++) { const m = monthOf(d); if (x.skip[d] !== 1 && known(w, d) && m >= (st.from ?? 0) && m <= (st.to ?? 1e6)) open.push(d); }
  const most = (v) => open.reduce((a, d) => (a == null || (v(d) ?? -1e9) > v(a) ? d : a), null);
  const picks = [['Snowiest', most((d) => w.snow[d]), (d) => `${w.snow[d] / 10} in`], ['Coldest', most((d) => -w.hi[d]), (d) => `${w.hi[d]}°`], ['Wettest', most((d) => w.rain[d]), (d) => `${(w.rain[d] / 100).toFixed(1)} in`],
    ['Windiest', most((d) => w.gust[d]), (d) => `${w.gust[d]} mph`], ['Hottest', most((d) => w.hi[d]), (d) => `${w.hi[d]}°`]].filter(([kind, d]) => d != null && (kind !== 'Snowiest' || w.snow[d] >= 10));
  const want = new Map(picks.map(([, d]) => [d, []]));
  for (const r of rows) want.get(Math.floor(db.t[r] / DAY))?.push(photoRow(r));
  if (![...want.values()].some((l) => l.length)) return null;
  return card('The worst days, and who reported anyway', 'The most extreme day of each kind, with photos sent to 311 that day. Tap one to open it.', h('ol', { class: 'records' }, picks.map(([kind, d, value]) => {
    const list = want.get(d), show = list.filter((r) => db.scan[r] !== 2).sort((a, b) => db.q[b] - db.q[a]).slice(0, 3);
    return h('li', null, h('b', { class: 'tall' }, value(d)), h('div', null, h('strong', null, `${kind} day`), h('span', null, dayName(d)),
      h('span', null, `${list.length ? plural(list.length, 'photo') : 'No photos'}${Number.isNaN(x.usual[d]) ? '' : `, where ${num(Math.round(x.usual[d]))} would be usual`}`)),
      h('div', { class: 'shots' }, show.map((r) => tile(r, { caption: false }))));
  })), 'wide');
}
