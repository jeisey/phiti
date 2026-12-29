// A number written with a spray can: soft edges, stray specks, paint that runs. The digits are tall and
// thin, after Philadelphia's own tall-print hands. The same number always comes out the same, so it can be
// drawn again at any size and in either theme without changing its looks.
import { h, s, reduced } from './ui.js';

// Each digit as the strokes an arm makes, on a grid 300 high (then set a little lower, see TALL): [width, stroke, …].
const HAND = {
  0: [96, 'M54 13C24 10 13 62 13 150C13 242 22 287 48 287C76 287 84 236 84 150C84 60 76 12 44 16'],
  1: [58, 'M12 62C24 50 34 34 40 12C42 100 40 200 41 288'],
  2: [98, 'M14 82C13 34 28 12 50 13C74 14 84 42 82 82C79 146 38 214 13 284C36 280 62 284 90 282'],
  3: [94, 'M14 58C18 26 30 12 48 13C70 14 80 42 78 78C76 116 62 138 38 142C68 142 82 172 81 216C80 262 68 288 44 287C24 286 14 266 12 236'],
  4: [98, 'M58 12C46 78 30 138 11 192C36 188 62 190 92 188', 'M70 112C72 172 69 232 71 290'],
  5: [94, 'M82 14C62 17 44 15 26 16C25 56 22 92 18 134C28 118 40 112 52 113C76 115 83 154 82 200C80 256 66 288 42 287C24 286 14 268 12 240'],
  6: [96, 'M70 13C34 44 14 124 13 206C13 258 24 288 48 287C74 286 84 256 83 214C82 174 70 150 50 151C32 152 19 172 15 204'],
  7: [94, 'M11 17C36 14 62 18 86 14C70 98 46 190 38 290'],
  8: [96, 'M80 60C78 26 66 12 48 13C26 14 16 42 17 78C19 122 40 138 58 158C76 178 84 196 83 224C82 264 70 288 47 287C24 286 13 262 13 226C14 190 26 172 44 152C62 134 78 116 80 66'],
  9: [96, 'M82 92C78 128 64 150 46 149C24 148 13 122 13 82C13 40 26 12 50 13C74 14 84 46 83 98C82 176 62 246 28 288'],
  ',': [34, 'M20 262C24 286 18 308 8 326'],
};
const R = 14.5, STEP = 2.6, GAP = 25; // half the width of the line, the distance between puffs, the space between digits
const TALL = 0.85, EDGE = 34, FOOT = 52; // height of the digits, room around them for overspray, and below them for the drips
const LIFT = 55, HANG = 320, RUN = 1500; // ms between strokes, for the mist to clear, and for a drip to come to rest

/** mulberry32: chance that repeats itself */
const chance = (a) => () => { a = (a + 0x6d2b79f5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };

/** Where every puff, speck and drip lands, and when. */
function plan(text) {
  const rnd = chance(311), bell = () => (rnd() + rnd() + rnd()) / 1.5 - 1;
  const puffs = [], drips = [];
  let x = 0, t = 0;
  for (const ch of text) {
    const [w, ...strokes] = HAND[ch];
    for (const d of strokes) {
      const path = s('path', { d }), len = path.getTotalLength(), n = Math.ceil(len / STEP), took = 70 + len * 0.36, wave = rnd() * 6;
      let low = null;
      for (let i = 0; i <= n; i++) {
        const u = i / n, at = path.getPointAtLength(u * len), p = { x: at.x, y: at.y * TALL };
        // The hand slows into both ends of a stroke, and paint gathers there.
        const slow = Math.cos(2 * Math.PI * u), r = R * (1 + 0.07 * slow + 0.07 * Math.sin(wave + u * 9));
        const specks = Array.from({ length: 5 }, () => { const a = rnd() * 6.283, far = r * (0.86 + Math.abs(bell()) * 1.5); return [Math.cos(a) * far, Math.sin(a) * far, 0.3 + rnd() ** 3 * 1.5, 0.35 + rnd() * 0.6]; });
        const puff = { x: x + p.x, y: p.y, r, t: t + took * (u + (0.55 * Math.sin(2 * Math.PI * u)) / (2 * Math.PI)), specks };
        puffs.push(puff);
        if (!low || puff.y > low.y + 0.5) low = puff;
      }
      const runs = ch === ',' ? 0 : 1 + (rnd() > 0.45);
      for (let k = 0; k < runs; k++) drips.push({ x: low.x + (k ? (rnd() > 0.5 ? 9 : -9) : bell() * 3), y: low.y + 4, len: 10 + rnd() * (k ? 14 : 34), w: 2.4 + rnd() * 2.6, t: low.t + 160 + rnd() * 260 });
      t += took + LIFT;
    }
    x += w + GAP;
  }
  return { puffs, drips, width: x - GAP, sprayed: t, rest: Math.max(...drips.map((d) => d.t)) + RUN };
}

/** An element holding `text` (digits and commas). It sprays itself on once it is seen; `then` runs when the can is put down. */
export function sprayed(text, then) {
  const canvas = h('canvas'), mist = h('canvas', { class: 'mist' }), ctx = canvas.getContext('2d'), air = mist.getContext('2d');
  if (!ctx) { then(); return h('span', { class: 'spray plain' }, text); }
  const job = plan(text), W = job.width + 2 * EDGE, H = 300 * TALL + EDGE + FOOT;
  canvas.style.aspectRatio = `${W} / ${H}`;
  let at = 0, last = null, next = 0, k = 0, soft, told = false;

  /** Start over at the current size and color, up to where the can was. */
  const redo = () => {
    const wide = canvas.clientWidth;
    if (!wide) return;
    k = (wide / W) * Math.min(devicePixelRatio || 1, 3);
    canvas.width = mist.width = Math.round(W * k); canvas.height = mist.height = Math.round(H * k);
    const paint = getComputedStyle(canvas).color, n = Math.ceil(R * 2.6 * k);
    soft = h('canvas', { width: n, height: n });
    const c = soft.getContext('2d'), g = c.createRadialGradient(n / 2, n / 2, 0, n / 2, n / 2, n / 2);
    for (const [stop, a] of [[0, 0.62], [0.5, 0.56], [0.7, 0.26], [0.86, 0.07], [1, 0]]) g.addColorStop(stop, `rgb(0 0 0 / ${a})`);
    c.fillStyle = g; c.fillRect(0, 0, n, n);
    c.globalCompositeOperation = 'source-in'; c.fillStyle = paint; c.fillRect(0, 0, n, n);
    for (const c of [ctx, air]) c.setTransform(k, 0, 0, k, EDGE * k, EDGE * k);
    ctx.fillStyle = ctx.strokeStyle = paint; ctx.lineCap = 'round';
    next = 0;
    for (const d of job.drips) d.done = 0;
    draw();
  };
  const draw = () => {
    for (; next < job.puffs.length && job.puffs[next].t <= at; next++) {
      const p = job.puffs[next], r = p.r * 1.3;
      ctx.globalAlpha = 1; ctx.drawImage(soft, p.x - r, p.y - r, 2 * r, 2 * r);
      if (next % 4 === 0) { ctx.globalAlpha = 0.035; ctx.drawImage(soft, p.x - r * 2.5, p.y - r * 2.5, 5 * r, 5 * r); }
      for (const [dx, dy, size, a] of p.specks) { ctx.globalAlpha = a; ctx.beginPath(); ctx.arc(p.x + dx, p.y + dy, size, 0, 7); ctx.fill(); }
    }
    ctx.globalAlpha = 1;
    for (const d of job.drips) {
      const u = Math.min(1, Math.max(0, (at - d.t) / RUN)), to = d.len * (1 - (1 - u) ** 3);
      if (to <= d.done) continue;
      ctx.lineWidth = d.w * (1 - 0.35 * u);
      ctx.beginPath(); ctx.moveTo(d.x, d.y + d.done); ctx.lineTo(d.x, d.y + to); ctx.stroke();
      if (u === 1) { ctx.beginPath(); ctx.ellipse(d.x, d.y + to, d.w * 0.62, d.w * 0.9, 0, 0, 7); ctx.fill(); }
      d.done = to;
    }
    // What hangs in the air behind the can for a moment.
    air.clearRect(-EDGE, -EDGE, W, H);
    for (let i = next - 1; i >= 0 && at - job.puffs[i].t < HANG; i -= 3) {
      const p = job.puffs[i], age = (at - p.t) / HANG, r = R * (2.2 + 3 * age);
      air.globalAlpha = 0.13 * (1 - age); air.drawImage(soft, p.x - r, p.y - r - 9 * age, 2 * r, 2 * r);
    }
    if (!told && at >= job.sprayed) { told = true; then(); }
  };
  const tick = (now) => {
    // Loading the older years can hold the page up. The can waits rather than skip a stroke.
    at += last == null ? 0 : Math.min(now - last, 50);
    last = now;
    if (k) draw();
    if (at < job.rest) requestAnimationFrame(tick);
  };
  if (reduced.matches) at = job.rest; else requestAnimationFrame(tick);
  let wide = 0;
  new ResizeObserver(() => { const w = canvas.clientWidth; if (w !== wide) { wide = w; redo(); } }).observe(canvas); // back from another view as well: the theme may have changed there
  addEventListener('themechange', redo);
  return h('span', { class: 'spray' }, canvas, mist);
}
