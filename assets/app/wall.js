// The wall: a windowed mosaic. Only tiles near the viewport exist in the DOM, so all ~100k scroll smoothly.
import { db, st, photoURL, hashFor, isSaved } from './store.js';
import { h, street, dateShort, lasted, buff, monthLabel, icon } from './ui.js';
import { setPlayhead } from './timeline.js';

const GAP = 4;

/**
 * What became of a request, in the city's own terms. Closing one is not always cleaning a wall: some
 * end with "Unable to find issue at location" or nothing at all, and those are only "Closed".
 */
export function fate(r) {
  const c = db.c[r];
  if (c === -1) return 'Still up';
  const did = db.cleaned[db.o[r]] ? 'Buffed' : 'Closed';
  return c < 0 ? did : c < 10 ? `${did} within a day` : `${did} after ${lasted(c)}`;
}

/** Render a photo tile. Shared by the wall, strips and grids. */
export function tile(r, { size = '', caption = true } = {}) {
  const id = db.id[r], up = db.c[r] === -1, who = db.rowWriters.get(r)?.find((w) => w[1] >= 75);
  const where = street(db.addr[db.a[r]]);
  const state = fate(r);
  const a = h('a', {
    class: `tile ${size}${up ? ' up' : ''}`, href: hashFor({ p: id }), data: { row: r },
    'aria-label': `${where}, ${dateShort(db.t[r])}. ${state}${who ? `. ${db.writers[who[0]].name}` : ''}`,
  });
  const img = h('img', { src: photoURL(r), alt: '', loading: 'lazy', decoding: 'async', referrerpolicy: 'no-referrer' });
  img.addEventListener('load', () => a.classList.add('in'));
  img.addEventListener('error', () => { img.remove(); a.classList.add('gone'); a.prepend(h('span', { class: 'lost' }, 'No photo')); });
  a.append(img);
  if (who) a.append(h('span', { class: 'nametag' }, db.writers[who[0]].name));
  if (isSaved(id)) a.append(h('span', { class: 'kept' }, icon('save', true)));
  if (caption) a.append(h('span', { class: 'cap', style: { '--paint': up ? 'var(--ink)' : buff(id) } },
    h('b', null, where), h('span', null, `${dateShort(db.t[r])}. ${state}`)));
  return a;
}

/** Repeating mosaic: every block is `cols` wide with a few double-size tiles, optionally with a reserved intro area. */
export function mosaic(cols, count, reserve) {
  const cells = [], block = [];
  const place = (into, C, rows, bigs, hole) => {
    const used = new Set(), key = (x, y) => y * C + x;
    if (hole) for (let y = 0; y < hole.rows; y++) for (let x = 0; x < hole.cols; x++) used.add(key(x, y));
    const at = new Map(bigs.map(([x, y]) => [key(x, y), 1]));
    for (const [x, y] of bigs) for (const [i, j] of [[0, 0], [1, 0], [0, 1], [1, 1]]) if (i || j) used.add(key(x + i, y + j));
    for (let y = 0; y < rows; y++) for (let x = 0; x < C; x++) {
      const k = key(x, y);
      if (!used.has(k)) into.push([x, y, at.has(k) ? 2 : 1]);
    }
  };
  let top = 0;
  if (reserve) { place(cells, cols, reserve.rows, [], reserve); top = reserve.rows; }
  const R = cols < 3 ? 3 : 4;
  const bigs = cols < 3 ? [[0, 0]] : cols < 5 ? [[cols - 2, 0], [0, 2]] : cols < 8 ? [[1, 0], [cols - 2, 2]] : [[1, 0], [cols - 3, 1], [Math.floor(cols / 2) - 1, 2]];
  place(block, cols, R, bigs);
  const lead = cells.length, P = block.length;
  const rows = top + (count > lead ? Math.ceil((count - lead) / P) * R : 0);
  return {
    pos: (i) => { if (i < lead) return cells[i]; const j = i - lead, [x, y, z] = block[j % P]; return [x, top + Math.floor(j / P) * R + y, z]; },
    /** Index range that can touch rows [y0, y1]. */
    range: (y0, y1) => {
      const a = y0 < top ? 0 : lead + Math.max(0, Math.floor((y0 - top) / R)) * P;
      const b = y1 < top ? lead : lead + (Math.floor((y1 - top) / R) + 1) * P;
      return [a, Math.min(count, b)];
    },
    height: (unit) => {
      if (count <= lead) return top * unit;
      // Trim the last block to the tiles it really holds.
      const left = (count - lead - 1) % P;
      let used = 0;
      for (let i = 0; i <= left; i++) used = Math.max(used, block[i][1] + block[i][2]);
      return (rows - R + used) * unit;
    },
  };
}

let live = null;
/** Mount the mosaic into `root`. `intro` (optional) is an element that sits inside the first rows. */
export function mountWall(root, intro) {
  const grid = h('div', { class: 'wall' });
  const pill = h('div', { class: 'month-pill', 'aria-hidden': 'true' });
  root.append(grid, pill);
  const w = live = { grid, intro, tiles: new Map(), rows: [], m: null, unit: 0, cols: 0, pillTimer: 0 };
  if (intro) grid.append(intro);

  const layout = () => {
    const W = grid.clientWidth;
    if (!W) return;
    w.cols = W < 520 ? 3 : Math.max(3, Math.round(W / (W < 900 ? 170 : 196)));
    w.unit = (W + GAP) / w.cols;
    let reserve = null;
    // On a phone the intro sits above the photos; on wider screens it takes a corner of the mosaic.
    if (intro && W < 700) { intro.removeAttribute('style'); grid.before(intro); intro.classList.add('flat'); }
    else if (intro) {
      intro.classList.remove('flat');
      if (intro.parentNode !== grid) grid.append(intro);
      const c = Math.max(4, Math.min(w.cols - 2, Math.round(w.cols * 0.58)));
      intro.style.width = `${c * w.unit - GAP}px`;
      intro.style.height = 'auto';
      intro.style.setProperty('--fit', 1);
      // Where a slightly smaller number saves a whole row of the mosaic, take it.
      const number = intro.querySelector('.spray')?.offsetHeight, over = (intro.offsetHeight + GAP) % w.unit;
      if (over < number * 0.18) intro.style.setProperty('--fit', 1 - (over + 1) / number);
      const need = Math.max(2, Math.ceil((intro.offsetHeight + GAP) / w.unit));
      intro.style.height = `${need * w.unit - GAP}px`;
      reserve = { cols: c, rows: need };
    }
    w.m = mosaic(w.cols, w.rows.length, reserve);
    grid.style.height = `${w.m.height(w.unit)}px`;
    for (const t of w.tiles.values()) t.remove();
    w.tiles.clear();
    paint();
  };
  const paint = () => {
    if (!w.m) return;
    const box = grid.getBoundingClientRect(), over = innerHeight * 0.8;
    const y0 = Math.max(0, Math.floor((-box.top - over) / w.unit)), y1 = Math.floor((-box.top + innerHeight + over) / w.unit);
    const [a, b] = w.m.range(y0, y1);
    const keep = new Set();
    let firstSeen = null;
    for (let i = a; i < b; i++) {
      const [x, y, z] = w.m.pos(i);
      if (y + z < y0 || y > y1) continue;
      keep.add(i);
      if (firstSeen == null && box.top + (y + z) * w.unit > 260) firstSeen = i;
      if (w.tiles.has(i)) continue;
      const el = tile(w.rows[i], { size: z === 2 ? 'big' : '' });
      const px = z * w.unit - GAP;
      el.style.cssText = `width:${px}px;height:${px}px;transform:translate(${x * w.unit}px,${y * w.unit}px)`;
      w.tiles.set(i, el);
      // Keep document order the same as reading order, so Tab and Shift+Tab walk the wall.
      let next = null;
      for (let j = i + 1; j < b && !next; j++) next = w.tiles.get(j);
      grid.insertBefore(el, next);
    }
    for (const [i, el] of w.tiles) if (!keep.has(i)) { el.remove(); w.tiles.delete(i); }
    const dated = st.sort === 'new' || st.sort === 'old';
    if (dated && firstSeen != null && scrollY > 200) {
      const m = db.mo[w.rows[firstSeen]];
      setPlayhead(m);
      pill.textContent = monthLabel(m);
      pill.classList.add('on');
      clearTimeout(w.pillTimer);
      w.pillTimer = setTimeout(() => pill.classList.remove('on'), 900);
    } else { setPlayhead(null); pill.classList.remove('on'); }
  };
  let tick = false;
  const onScroll = () => { if (!tick) { tick = true; requestAnimationFrame(() => { tick = false; if (live === w) paint(); }); } };
  addEventListener('scroll', onScroll, { passive: true });
  const ro = new ResizeObserver(() => { if (grid.clientWidth !== w.w) { w.w = grid.clientWidth; layout(); } });
  ro.observe(grid);
  w.update = (rows) => { w.rows = rows; layout(); };
  w.destroy = () => { removeEventListener('scroll', onScroll); ro.disconnect(); clearTimeout(w.pillTimer); setPlayhead(null); if (live === w) live = null; };
  document.fonts?.ready.then(() => { if (live === w) layout(); });
  return w;
}

/** Horizontal strip of tiles for "same wall", "around the corner" and friends. */
export function strip(title, rows, { note, more, max = 24 } = {}) {
  if (!rows.length) return null;
  return h('section', { class: 'strip' },
    h('h3', null, title, note && h('small', null, note), more),
    h('div', { class: 'row', tabindex: 0, role: 'group', 'aria-label': title }, rows.slice(0, max).map((r) => tile(r, { caption: false }))));
}
