// Data + filter state. Decodes the columnar shards described in docs/DATA_CONTRACT.md into flat
// arrays indexed by a global row number, so ~100k rows filter in a few milliseconds.

import { parseMonth, monthKey } from './ui.js';

const BASE = new URL('../../site-data/', import.meta.url);
const listeners = new Map();
export const on = (evt, fn) => { (listeners.get(evt) || listeners.set(evt, []).get(evt)).push(fn); };
const emit = (evt, x) => (listeners.get(evt) || []).forEach((fn) => fn(x));

export const db = {
  man: null, N: 0, off: {}, loaded: new Set(), complete: false,
  writers: [], hoodGeo: null, months: 0,
  writerRows: new Map(), // writer index → [row, confidence, …]
  rowWriters: new Map(), // row → [[writer index, confidence, box?], …]
  words: new Map(), // row → text read off the wall
  photoOf: new Map(), // first row → later rows re-using its photo
  addr: [], addrRows: null,
};
const addrIdx = new Map();

const getJSON = async (path) => {
  const r = await fetch(new URL(path, BASE));
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
  return r.json();
};

export async function boot() {
  const man = db.man = await getJSON('manifest.json');
  let n = 0;
  for (const y of man.years) { db.off[y.y] = n; n += y.n; }
  db.N = n;
  const last = man.years.at(-1).y;
  const through = new Date(man.data_through);
  db.months = Math.max((last - 2014) * 12 + 1, (through.getUTCFullYear() - 2014) * 12 + through.getUTCMonth() + 1);
  Object.assign(db, {
    id: new Int32Array(n), t: new Int32Array(n), c: new Int32Array(n), o: new Uint8Array(n),
    z: new Int16Array(n).fill(-1), h: new Int16Array(n).fill(-1), a: new Int32Array(n),
    lat: new Float64Array(n).fill(NaN), lon: new Float64Array(n).fill(NaN),
    mo: new Int16Array(n).fill(-1), first: new Int32Array(n).fill(-1),
    q: new Int8Array(n).fill(-1), th: new Uint32Array(n), scan: new Uint8Array(n),
    media: new Array(n),
  });
  readHash();

  const wantWriters = (man.coverage?.attributed || 0) > 0;
  const writers = wantWriters ? getJSON(man.files?.writers || 'writers.json').then((w) => { db.writers = w.writers; }) : null;
  const years = [...man.years].reverse();
  // Newest years first so there is something on the wall almost immediately.
  await Promise.all([writers, ...years.slice(0, 2).map(loadYear)]);
  recompute();
  emit('ready');
  const rest = years.slice(2);
  let failed = 0;
  const worker = async () => {
    for (let y; (y = rest.shift());) {
      try { await loadYear(y); } catch (e) { console.error(e); failed++; }
      emit('progress', db.loaded.size / man.years.length);
    }
  };
  await Promise.all([worker(), worker(), worker(), worker()]);
  db.complete = true;
  linkPhotos();
  recompute();
  emit('complete', failed);
}

async function loadYear(y) {
  const [s, v] = await Promise.all([getJSON(y.requests), y.vision ? getJSON(y.vision).catch(() => null) : null]);
  const o = db.off[y.y];
  let id = 0, t = 0;
  for (let i = 0; i < s.n; i++) {
    const r = o + i;
    db.id[r] = id += s.id[i];
    db.t[r] = t += s.t[i];
    db.c[r] = s.c[i]; db.o[r] = s.o[i]; db.z[r] = s.z[i]; db.h[r] = s.h[i];
    if (s.y[i] !== -1) { db.lat[r] = 39.8 + s.y[i] / 1e5; db.lon[r] = -75.3 + s.x[i] / 1e5; }
    db.media[r] = s.m[i];
    const dt = new Date(Date.UTC(2014, 0, 1) + t * 60000);
    db.mo[r] = (dt.getUTCFullYear() - 2014) * 12 + dt.getUTCMonth();
    const name = s.addr[s.a[i]];
    let k = addrIdx.get(name);
    if (k === undefined) { k = db.addr.length; addrIdx.set(name, k); db.addr.push(name); }
    db.a[r] = k;
  }
  for (const [row, firstId] of s.g) db.first[o + row] = -2 - firstId; // resolved once every year is in
  if (v) {
    for (let i = 0; i < v.s.length; i++) {
      db.scan[o + i] = +v.s[i];
      const q = v.q[i];
      db.q[o + i] = q === '-' ? -1 : parseInt(q, 36);
    }
    for (let i = 0; i < v.k.length; i += 2) db.th[o + v.k[i]] = v.k[i + 1];
    for (let i = 0; i < v.r.length; i += 2) db.words.set(o + v.r[i], v.r[i + 1]);
    for (let i = 0, j = 0; i < v.w.length; i += 3, j += 4) {
      const r = o + v.w[i], w = v.w[i + 1], conf = v.w[i + 2];
      const box = v.b ? v.b.slice(j, j + 4) : null;
      (db.rowWriters.get(r) || db.rowWriters.set(r, []).get(r)).push([w, conf, box]);
      if (db.first[r] === -1) (db.writerRows.get(w) || db.writerRows.set(w, []).get(w)).push(r); // count a reused photo once
    }
  }
  db.loaded.add(y.y);
}

const idRow = new Map();
/** Request number → row. Built once, after all shards are in. */
export function rowOf(id) {
  if (idRow.size !== db.N) { idRow.clear(); for (let r = 0; r < db.N; r++) if (db.mo[r] >= 0) idRow.set(db.id[r], r); }
  return idRow.get(id);
}
function linkPhotos() {
  for (let r = 0; r < db.N; r++) {
    if (db.first[r] > -2) continue;
    const f = rowOf(-2 - db.first[r]);
    db.first[r] = f ?? -1;
    if (f !== undefined) (db.photoOf.get(f) || db.photoOf.set(f, []).get(f)).push(r);
  }
}

export const rowAt = (year, row) => db.off[year] + row;
export const hoodName = (i) => db.man.hoods[i] || '';
export const isDup = (r) => db.first[r] !== -1;

const CDN = 'https://d17aqltn7cihbm.cloudfront.net/uploads/large_';
export function photoURL(r) {
  const m = db.media[r];
  if (m.startsWith('s:')) return `https://d21tc4b3k3r3vo.cloudfront.net/uploads/27412/requests/${encodeURIComponent(m.slice(2))}`;
  if (m.startsWith('u:')) return m.slice(2).startsWith('https://') ? m.slice(2) : '';
  const bin = atob(m.replace(/-/g, '+').replace(/_/g, '/'));
  let hex = '';
  for (let i = 0; i < bin.length; i++) hex += bin.charCodeAt(i).toString(16).padStart(2, '0');
  return CDN + hex;
}

// ---- filter + route state, mirrored in the URL hash so every view can be linked ----

const EMPTY = { hood: '', area: '', zip: '', at: '', writer: '', theme: [], status: '', q: '', from: null, to: null, sort: 'new', junk: false, p: null };
export const st = { view: 'wall', ...EMPTY };
const VIEWS = new Set(['wall', 'map', 'writers', 'trends', 'blackbook']);

export function readHash() {
  const [path, query = ''] = location.hash.replace(/^#\/?/, '').split('?');
  const p = new URLSearchParams(query);
  st.view = VIEWS.has(path) ? path : 'wall';
  Object.assign(st, EMPTY, {
    hood: p.get('hood') || '', area: p.get('area') || '', zip: p.get('zip') || '', at: p.get('at') || '',
    writer: p.get('writer') || '', theme: (p.get('theme') || '').split(',').filter(Boolean),
    status: ['open', 'closed'].includes(p.get('status')) ? p.get('status') : '', q: p.get('q') || '',
    from: parseMonth(p.get('from')), to: parseMonth(p.get('to')),
    sort: ['new', 'old', 'best', 'slow'].includes(p.get('sort')) ? p.get('sort') : 'new',
    junk: p.get('junk') === 'hide', p: p.has('p') ? +p.get('p') || null : null,
  });
}

export function hashFor(patch = {}) {
  const x = { ...st, ...patch };
  const p = new URLSearchParams();
  for (const k of ['hood', 'area', 'zip', 'at', 'writer', 'status', 'q']) if (x[k]) p.set(k, x[k]);
  if (x.theme.length) p.set('theme', x.theme.join(','));
  if (x.from != null) p.set('from', monthKey(x.from));
  if (x.to != null) p.set('to', monthKey(x.to));
  if (x.sort !== 'new') p.set('sort', x.sort);
  if (x.junk) p.set('junk', 'hide');
  if (x.p) p.set('p', x.p);
  const qs = p.toString();
  return `#/${x.view}${qs ? `?${qs}` : ''}`;
}

export const CLEAR = { hood: '', area: '', zip: '', at: '', writer: '', theme: [], status: '', q: '', from: null, to: null, junk: false };
/** A link that opens one thing cleanly, dropping other filters. */
export const linkTo = (patch) => hashFor({ ...CLEAR, sort: 'new', p: null, view: 'wall', ...patch });

export function go(patch, { replace = false } = {}) {
  const next = hashFor(patch);
  if (next === location.hash) return;
  history[replace ? 'replaceState' : 'pushState'](null, '', next);
  sync();
}
export function sync() {
  const before = { ...st };
  readHash();
  const keys = ['hood', 'area', 'zip', 'at', 'writer', 'status', 'q', 'from', 'to', 'sort', 'junk'];
  const filters = keys.some((k) => before[k] !== st[k]) || before.theme.join() !== st.theme.join();
  if (filters) recompute();
  emit('route', { before, filters, view: before.view !== st.view, piece: before.p !== st.p });
}

export const hasFilters = () => Object.keys(CLEAR).some((k) => (Array.isArray(CLEAR[k]) ? st[k].length : st[k] !== CLEAR[k]));

/** Build row predicates for the current filters, optionally ignoring some (for facet counts). */
function predicates(skip = []) {
  const f = [], use = (k) => !skip.includes(k);
  // -1 means "none" in the data, so a name we do not know must match nothing rather than the unplaced rows.
  const is = (col, i) => f.push(i < 0 ? () => false : (r) => col[r] === i);
  if (st.hood && use('hood')) { is(db.h, db.man.hoods.indexOf(st.hood)); }
  if (st.area && use('area')) {
    const a = db.man.areas.indexOf(st.area);
    f.push((r) => db.z[r] >= 0 && db.man.zip_area[db.z[r]] === a);
  }
  if (st.zip && use('zip')) { is(db.z, db.man.zips.indexOf(st.zip)); }
  if (st.at && use('at')) { is(db.a, addrIdx.get(st.at) ?? -1); }
  if (st.writer && use('writer')) {
    const i = db.writers.findIndex((w) => w.slug === st.writer);
    const set = new Set(db.writerRows.get(i) || []);
    f.push((r) => set.has(r));
  }
  if (st.theme.length && use('theme')) {
    let mask = 0;
    for (const id of st.theme) { const i = db.man.themes.findIndex((t) => t.id === id); if (i >= 0) mask |= 1 << i; }
    mask >>>= 0;
    f.push((r) => ((db.th[r] & mask) >>> 0) === mask);
  }
  if (st.status && use('status')) f.push(st.status === 'open' ? (r) => db.c[r] === -1 : (r) => db.c[r] !== -1);
  if (st.junk && use('junk')) f.push((r) => db.q[r] === -1 || db.q[r] >= JUNK);
  if (st.q && use('q')) {
    const terms = st.q.toLowerCase().split(/\s+/).filter(Boolean);
    const hit = new Uint8Array(db.addr.length);
    db.addr.forEach((a, i) => { const x = a.toLowerCase(); if (terms.every((w) => x.includes(w))) hit[i] = 1; });
    f.push((r) => {
      if (hit[db.a[r]]) return true;
      const w = db.words.get(r);
      return w ? terms.every((x) => w.includes(x)) : false;
    });
  }
  return f;
}
export const JUNK = 9; // interest digit (0–35) below which a photo counts as junk

/** Rows matching the current filters. `dups` keeps repeat reports that re-use a photo. */
export function select({ skip = [], dups = false } = {}) {
  const f = predicates(skip), out = [];
  const from = skip.includes('time') ? -1 : st.from ?? -1, to = skip.includes('time') ? 1e6 : st.to ?? 1e6;
  outer: for (let r = 0; r < db.N; r++) {
    const m = db.mo[r];
    if (m < 0 || m < from || m > to) continue;
    if (!dups && db.first[r] !== -1) continue;
    for (let i = 0; i < f.length; i++) if (!f[i](r)) continue outer;
    out.push(r);
  }
  return out;
}

export const res = { rows: [], byMonth: null, total: 0 };
export function recompute() {
  const byMonth = new Uint32Array(db.months);
  const all = select({ skip: ['time'] });
  const from = st.from ?? -1, to = st.to ?? 1e6;
  const rows = [];
  for (const r of all) {
    const m = db.mo[r];
    byMonth[m]++;
    if (m >= from && m <= to) rows.push(r);
  }
  sortRows(rows);
  Object.assign(res, { rows, byMonth, total: all.length });
  emit('results', res);
}
export function sortRows(rows, how = st.sort) {
  // Shards are already oldest → newest.
  if (how === 'new') rows.reverse();
  else if (how === 'best') rows.sort((a, b) => db.q[b] - db.q[a] || b - a);
  else if (how === 'slow') rows.sort((a, b) => db.c[b] - db.c[a] || b - a);
  return rows;
}

/** Count matches per value of one dimension, ignoring that dimension's own filter. */
export function facet(dim) {
  const m = new Map(), bump = (k) => m.set(k, (m.get(k) || 0) + 1);
  const skip = dim === 'where' ? ['hood', 'area', 'zip', 'at'] : [dim];
  for (const r of select({ skip })) {
    if (dim === 'where') bump(db.h[r]);
    else if (dim === 'status') bump(db.c[r] === -1 ? 'open' : 'closed');
    else if (dim === 'theme') { const t = db.th[r]; if (t) for (let i = 0; i < db.man.themes.length; i++) if (t & (1 << i)) bump(i); }
    else if (dim === 'writer') for (const [w] of db.rowWriters.get(r) || []) bump(w);
  }
  return m;
}

export function rowsAtAddress(a) {
  if (!db.addrRows || db.addrRows.size !== db.loaded.size) {
    const idx = new Map();
    for (let r = 0; r < db.N; r++) if (db.mo[r] >= 0) (idx.get(db.a[r]) || idx.set(db.a[r], []).get(db.a[r])).push(r);
    db.addrRows = { size: db.loaded.size, idx };
  }
  return db.addrRows.idx.get(a) || [];
}

/** Nearest other photos on the ground, as [row, metres]. */
export function nearby(r, limit = 12, radius = 200) {
  const la = db.lat[r], lo = db.lon[r];
  if (Number.isNaN(la)) return [];
  const kx = 111320 * Math.cos((la * Math.PI) / 180), ky = 110574, out = [];
  for (let i = 0; i < db.N; i++) {
    if (db.first[i] !== -1 || db.a[i] === db.a[r]) continue;
    const dy = (db.lat[i] - la) * ky;
    if (!(dy < radius && dy > -radius)) continue;
    const d = Math.hypot(dy, (db.lon[i] - lo) * kx);
    if (d <= radius) out.push([i, d]);
  }
  return out.sort((a, b) => a[1] - b[1] || b[0] - a[0]).slice(0, limit);
}

const simCache = new Map();
export async function similar(r) {
  const y = db.man.years.findLast((x) => db.off[x.y] <= r);
  if (!y?.similar) return [];
  if (!simCache.has(y.y)) simCache.set(y.y, getJSON(y.similar).then((s) => new Map(s.s.map(([row, ...n]) => [row, n]))));
  const n = (await simCache.get(y.y)).get(r - db.off[y.y]) || [];
  return n.map(([yy, row]) => rowAt(yy, row));
}

export const loadHoods = async () => (db.hoodGeo ||= await getJSON(db.man.files?.neighborhoods || 'neighborhoods.json'));

/**
 * The last month whose volume looks normal. The feed thins out before it stops, and a gap in the
 * records must not read as a drop in graffiti.
 */
export function lastSolidMonth() {
  const n = new Uint32Array(db.months);
  for (let r = 0; r < db.N; r++) if (db.mo[r] >= 0 && db.first[r] === -1) n[db.mo[r]]++;
  for (let m = db.months - 2; m > 24; m--) if (n[m] >= 0.5 * median(n.slice(m - 24, m))) return m;
  return db.months - 2;
}

export const median = (arr) => {
  if (!arr.length) return null;
  const a = Float64Array.from(arr).sort(), m = a.length >> 1;
  return a.length % 2 ? a[m] : (a[m - 1] + a[m]) / 2;
};

// ---- blackbook (saved photos), kept in this browser ----
const BOOK = 'phiti-blackbook';
let book;
try { book = new Set(JSON.parse(localStorage.getItem(BOOK) || '[]')); } catch { book = new Set(); }
export const saved = () => [...book];
export const isSaved = (id) => book.has(id);
export function toggleSaved(id) {
  book.has(id) ? book.delete(id) : book.add(id);
  try { localStorage.setItem(BOOK, JSON.stringify([...book])); } catch { /* private mode: keep it for this visit */ }
  emit('book');
  return book.has(id);
}
