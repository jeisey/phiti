// The drip timeline: reports per month, hanging from the header like wet paint.
// Drag to choose dates, click a drip for one month, click again to clear.
import { db, st, res, on, go, gaps, thinMonths } from './store.js';
import { s, h, num, monthLabel, showTip, hideTip, reduced } from './ui.js';

const el = document.getElementById('timeline');
let svg, drips = [], heights = [], drag = null, W = 0, H = 0, playhead = null, raf;
const GAP = 0.34, FOOT = 18, M0 = 11; // M0: December 2014, the first month with data

export function initTimeline() {
  svg = s('svg', { role: 'img', 'aria-label': 'Reports per month' });
  el.append(svg);
  on('results', () => draw(true));
  on('complete', () => { build(); });
  new ResizeObserver(() => { if (el.clientWidth !== W || el.clientHeight !== H) build(); }).observe(el);
  el.addEventListener('pointerdown', down);
  el.addEventListener('pointermove', move);
  el.addEventListener('pointerleave', hideTip);
  addEventListener('pointerup', up);
  addEventListener('pointercancel', () => { drag = null; draw(); });
  build();
}

const slot = () => W / (db.months - M0);
const X = (m) => (m - M0) * slot();
const monthAt = (x) => Math.max(M0, Math.min(db.months - 1, M0 + Math.floor((x - el.getBoundingClientRect().left) / slot())));

function build() {
  W = el.clientWidth; H = el.clientHeight;
  if (!W || !db.months) return;
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  svg.replaceChildren();
  drips = [];
  for (let m = 0; m < db.months; m++) drips.push(svg.appendChild(s('path', { class: 'drip' })));
  const every = W < 620 ? 2 : 1;
  for (let y = 2015; (y - 2014) * 12 < db.months; y++) {
    if ((y - 2015) % every) continue;
    const x = X((y - 2014) * 12);
    if (W - x < 34) continue;
    svg.append(s('text', { x: x + 2, y: H - 4, class: 'year' }, W < 620 ? `’${String(y).slice(2)}` : y));
  }
  // Where the city published almost no photos, a dashed line stands in for the missing drips.
  for (const [a, b] of gaps()) if (b > a) svg.append(s('path', { class: 'gap', d: `M${X(a) + 2},5H${X(b + 1) - 2}` }));
  playhead = svg.appendChild(s('path', { class: 'playhead', hidden: true }));
  heights = new Array(db.months).fill(0);
  draw(true);
}

/** A drip: flared where it leaves the paint line, round at the bottom. */
function drip(x, w, len) {
  if (len <= 0.5) return '';
  const r = w / 2, f = Math.min(w * 0.55, len * 0.4), L = Math.max(len, r + f);
  return `M${x - f},0Q${x},0 ${x},${f}V${L - r}A${r},${r} 0 0 0 ${x + w},${L - r}V${f}Q${x + w},0 ${x + w + f},0Z`;
}

function draw(animate) {
  if (!drips.length || !res.byMonth) return;
  const max = Math.max(1, ...res.byMonth), room = H - FOOT;
  const target = Array.from(res.byMonth, (n) => (n ? Math.max(3, (n / max) * room) : 0));
  const [a, b] = drag ? [Math.min(drag.a, drag.b), Math.max(drag.a, drag.b)] : [st.from ?? 0, st.to ?? db.months - 1];
  const on_ = drag || st.from != null || st.to != null;
  drips.forEach((d, m) => {
    d.classList.toggle('in', Boolean(on_) && m >= a && m <= b);
    d.classList.toggle('out', Boolean(on_) && (m < a || m > b));
  });
  cancelAnimationFrame(raf);
  const from = heights.slice(), t0 = performance.now(), dur = animate && !reduced.matches ? 420 : 0;
  const w = slot() * (1 - GAP), pad = (slot() * GAP) / 2;
  const step = (now) => {
    const k = dur ? Math.min(1, (now - t0) / dur) : 1, e = 1 - (1 - k) ** 3;
    drips.forEach((d, m) => {
      heights[m] = from[m] + (target[m] - from[m]) * e;
      d.setAttribute('d', m < M0 ? '' : drip(X(m) + pad, w, heights[m]));
    });
    if (k < 1) raf = requestAnimationFrame(step);
  };
  step(t0);
}

function down(e) {
  if (e.button) return;
  drag = { a: monthAt(e.clientX), b: monthAt(e.clientX), x: e.clientX, moved: false };
  el.setPointerCapture?.(e.pointerId);
}
function move(e) {
  const m = monthAt(e.clientX);
  if (drag) {
    if (Math.abs(e.clientX - drag.x) > 4) drag.moved = true;
    if (drag.moved && drag.b !== m) { drag.b = m; draw(); }
  }
  const r = el.getBoundingClientRect();
  const label = drag?.moved ? `${monthLabel(Math.min(drag.a, drag.b))} to ${monthLabel(Math.max(drag.a, drag.b))}` : monthLabel(m);
  const n = drag?.moved
    ? res.byMonth.slice(Math.min(drag.a, drag.b), Math.max(drag.a, drag.b) + 1).reduce((x, y) => x + y, 0)
    : res.byMonth?.[m] ?? 0;
  showTip(e.clientX, r.bottom + 40, h('strong', null, label), `${num(n)} ${n === 1 ? 'photo' : 'photos'}`, !drag?.moved && thinMonths().has(m) && 'The city published almost no photos this month');
}
function up() {
  if (!drag) return;
  const { a, b, moved } = drag;
  drag = null;
  const from = Math.min(a, b), to = Math.max(a, b);
  if (!moved && st.from === from && st.to === from) go({ from: null, to: null });
  else if (from === M0 && to === db.months - 1) go({ from: null, to: null });
  else go({ from, to });
  draw();
}

/** Mark the month currently on screen (wall scroll) or playing (map). `null` hides it. */
export function setPlayhead(m) {
  if (!playhead) return;
  if (m == null) { playhead.setAttribute('hidden', ''); return; }
  playhead.removeAttribute('hidden');
  const x = X(m + 0.5);
  playhead.setAttribute('d', `M${x},${H - FOOT + 1}l5,-7h-10z`);
}
