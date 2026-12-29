// The photo view: one piece, everything known about it, and ways to keep walking.
import { db, st, res, on, go, closePhoto, rowOf, photoRow, photoURL, rowsAtAddress, nearby, similar, linkTo, hashFor, hoodName, isSaved, toggleSaved, median } from './store.js';
import { h, icon, street, dateLong, timeOf, plural, toast, buff, isoDay } from './ui.js';
import { strip, fate } from './wall.js';
import { sticker, wallLife } from './context.js';
import { themeLabel } from './filters.js';
import { reportPhoto } from './slip.js';

const dlg = document.getElementById('piece');
let current = null, timer = null, cityMedian = null;

export function initPiece() {
  on('route', ({ before }) => { if (before.p !== st.p) show(); });
  on('complete', () => {
    if (!st.p) return;
    if (current == null || !dlg.open) return show();
    // Older years are in now: the wall's history and the comparisons change, the reader's place does not.
    const y = dlg.scrollTop, back = keepFocus();
    render(current);
    dlg.scrollTop = y; back();
  });
  dlg.addEventListener('cancel', (e) => { e.preventDefault(); close(); });
  dlg.addEventListener('click', (e) => { if (e.target === dlg) close(); });
  dlg.addEventListener('keydown', (e) => {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.target.closest?.('.row') && e.key.startsWith('Arrow')) return;
    if (e.key === 'ArrowRight') step(1);
    else if (e.key === 'ArrowLeft') step(-1);
    else if (e.key === 's') save();
    else if (e.key === ' ' && e.target.tagName !== 'BUTTON' && e.target.tagName !== 'A') { e.preventDefault(); play(); }
  });
  let x0 = null;
  dlg.addEventListener('touchstart', (e) => { x0 = e.target.closest('.photo') && e.touches.length === 1 ? e.touches[0].clientX : null; }, { passive: true });
  dlg.addEventListener('touchend', (e) => {
    if (x0 == null) return;
    const dx = e.changedTouches[0].clientX - x0;
    if (Math.abs(dx) > 60) step(dx < 0 ? 1 : -1);
    x0 = null;
  });
  if (st.p) show();
}

const close = () => { stop(); closePhoto(); };
/** Remember which control has focus, by position, and give it back after a redraw. */
function keepFocus() {
  const all = () => [...dlg.querySelectorAll('button, a, [tabindex]')], i = all().indexOf(document.activeElement);
  return () => (all()[i] || dlg.querySelector('.photo')).focus({ preventScroll: true });
}
const step = (d, auto) => {
  if (!auto) stop();
  const i = res.rows.indexOf(current);
  const next = res.rows[i < 0 ? 0 : i + d];
  if (next !== undefined) go({ p: db.id[next] }, { replace: true });
  else stop();
};
export function shuffle() {
  const pool = res.rows;
  if (pool.length) go({ p: db.id[pool[Math.floor(Math.random() * pool.length)]] }, { replace: st.p != null });
}
function play() {
  if (timer) return stop();
  timer = setInterval(() => step(1, true), 3500);
  toast('Playing. Press space to stop.');
  dlg.querySelector('.play')?.replaceChildren(icon('pause'));
}
function stop() {
  clearInterval(timer); timer = null;
  dlg.querySelector('.play')?.replaceChildren(icon('play', true));
}
function save() {
  const kept = toggleSaved(db.id[current]);
  toast(kept ? 'Saved to your blackbook' : 'Removed from your blackbook');
  const b = dlg.querySelector('.save');
  b.setAttribute('aria-pressed', String(kept));
  b.replaceChildren(icon('save', kept), kept ? 'Saved' : 'Save');
}

function show() {
  if (!st.p) { stop(); current = null; if (dlg.open) dlg.close(); document.documentElement.classList.remove('modal'); return; }
  const r = rowOf(st.p);
  if (r === undefined) {
    if (!db.complete) return; // its year is still loading
    if (db.failed) return toast('That photo did not load. Reload to try again.'); // keep the link
    toast('That photo is no longer on phiti.');
    go({ p: null }, { replace: true });
    return;
  }
  // Stepping through photos keeps the finger on Next; arriving on a photo starts at the photo.
  const back = dlg.open && document.activeElement?.closest('.photo') ? keepFocus() : null;
  current = r;
  render(r);
  if (!dlg.open) { dlg.showModal(); document.documentElement.classList.add('modal'); }
  dlg.scrollTop = 0;
  if (back) back(); else dlg.querySelector('.photo').focus({ preventScroll: true });
}

function render(r) {
  const id = db.id[r], where = db.addr[db.a[r]], up = db.c[r] === -1;
  const hood = hoodName(db.h[r]), names = db.rowWriters.get(r) || [];
  const history = rowsAtAddress(db.a[r]), reports = 1 + (db.photoOf.get(r)?.length || 0);
  const img = h('img', { src: photoURL(r), alt: `Graffiti reported at ${street(where)}`, referrerpolicy: 'no-referrer' });
  const frame = h('div', { class: 'frame' }, img);
  // Outline where each name was read. Boxes are in thousandths of the photo.
  names.forEach(([w, , box]) => {
    if (!box) return;
    frame.append(h('span', { class: 'ring', style: { left: `${box[0] / 10}%`, top: `${box[1] / 10}%`, width: `${box[2] / 10}%`, height: `${box[3] / 10}%` } },
      h('b', null, db.writers[w].name)));
  });
  img.addEventListener('error', () => {
    frame.replaceChildren(h('p', { class: 'lost' }, navigator.onLine === false ? 'You are offline, so this photo cannot load.' : 'This photo did not load. The city may have taken it down.'));
  });
  const photo = h('div', { class: 'photo', tabindex: -1 }, frame,
    h('button', { class: 'nav prev', type: 'button', 'aria-label': 'Previous photo', onclick: () => step(-1) }, icon('prev')),
    h('button', { class: 'nav next', type: 'button', 'aria-label': 'Next photo', onclick: () => step(1) }, icon('next')),
    h('button', { class: 'nav play', type: 'button', 'aria-label': 'Play or pause slideshow', onclick: play }, icon(timer ? 'pause' : 'play', !timer)));
  frame.addEventListener('click', (e) => {
    if (!img.isConnected) return;
    const z = frame.classList.toggle('zoom'), b = img.getBoundingClientRect();
    frame.style.transformOrigin = z ? `${((e.clientX - b.left) / b.width) * 100}% ${((e.clientY - b.top) / b.height) * 100}%` : '';
  });

  const themes = db.man.themes.filter((_, i) => db.th[r] & (1 << i));
  const la = db.lat[r], lo = db.lon[r];
  const kept = isSaved(id);
  const info = h('div', { class: 'info' },
    h('h2', { class: 'tall' }, h('a', { href: linkTo({ at: where }) }, street(where))),
    h('p', { class: 'place' }, hood && h('a', { href: linkTo({ hood }) }, hood), db.z[r] >= 0 && `${hood ? ', ' : ''}${db.man.zips[db.z[r]]}`),
    names.length > 0 && h('div', { class: 'who-row' }, h('h3', null, names.length > 1 ? 'Detected inscriptions' : 'Detected inscription'), names.map(([w, conf], i) => {
      const x = db.writers[w];
      return sticker(x.name, { href: linkTo({ writer: x.slug }), tilt: i % 2 ? 1.5 : -1.5, tone: w % 3 === 1 ? 'blue' : 'red', sub: conf >= 75 ? `${conf}% sure` : `Maybe. ${conf}% sure` });
    })),
    h('div', { class: `fate${up ? ' up' : ''}`, style: { '--paint': buff(id) } }, outcome(r)),
    h('dl', { class: 'ticket' },
      h('dt', null, 'Reported'), h('dd', null, `${dateLong(db.t[r])}, ${timeOf(db.t[r])}`),
      db.man.outcomes[db.o[r]] && [h('dt', null, 'City says'), h('dd', null, db.man.outcomes[db.o[r]])],
      reports > 1 && [h('dt', null, 'Same photo'), h('dd', null, `Sent in ${reports} times`)],
      h('dt', null, 'Request'), h('dd', null, `No. ${id}`),
      db.words.get(r) && [h('dt', null, 'Words seen'), h('dd', null, db.words.get(r))]),
    themes.length > 0 && h('p', { class: 'chips' }, themes.map((t) => h('a', { class: 'pill', href: linkTo({ theme: [t.id] }) }, themeLabel(t.id)))),
    h('div', { class: 'actions' },
      h('button', { class: 'btn save', type: 'button', 'aria-pressed': String(kept), onclick: save }, icon('save', kept), kept ? 'Saved' : 'Save'),
      h('button', { class: 'btn', type: 'button', onclick: share }, 'Copy link'),
      !Number.isNaN(la) && h('a', { class: 'btn', href: hashFor({ view: 'map', p: null, at: where, hood: '', q: '' }) }, 'On the map'),
      !Number.isNaN(la) && h('a', { class: 'btn', target: '_blank', rel: 'noopener', href: `https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=${la.toFixed(6)},${lo.toFixed(6)}` }, 'Street View'),
      h('a', { class: 'btn', href: '#/about/approach' }, 'Approach'),
      h('button', { class: 'btn', type: 'button', onclick: () => reportPhoto(id) }, 'Report')));

  // One tile per photo: a photo sent in four times is still one photo.
  const others = history.filter((x) => photoRow(x) === x && x !== photoRow(r)).reverse();
  const more = h('div', { class: 'more' },
    history.length > 1 && h('section', { class: 'lifeline' }, h('h3', null, 'Life of this wall', h('small', null, `${plural(history.length, 'report')} here since ${isoDay(db.t[history[0]]).slice(0, 4)}`)), wallLife(history, r)),
    strip('Same wall', others),
    names.slice(0, 2).map(([w]) => strip(`More ${db.writers[w].name}`, (db.writerRows.get(w) || []).filter((x) => x !== photoRow(r)).reverse(), { note: plural(db.writers[w].n, 'photo') })));
  dlg.replaceChildren(h('button', { class: 'shut', type: 'button', 'aria-label': 'Close', onclick: close }, icon('close')), h('div', { class: 'sheet' }, photo, info, more));

  similar(r).then((x) => { if (current === r && x.length) more.append(strip('Looks like this', x)); }).catch(() => {})
    .finally(() => { if (current === r) { const n = nearby(r).map((x) => x[0]); if (n.length) more.append(strip('Around the corner', n, { note: 'within two blocks' })); } });
}

function outcome(r) {
  const c = db.c[r], line = (note) => [h('b', null, fate(r)), note && h('span', null, note)];
  if (c === -1) return line('as far as the city knows: the request is open');
  if (!db.cleaned[db.o[r]]) return line('the city closed this request without saying the wall was cleaned');
  if (c === -2) return line('the city never published when');
  if (!db.complete) return line(''); // what is usual is only known once every year is in
  cityMedian ??= median(Array.from(db.c).filter((x, i) => x >= 0 && db.mo[i] >= 0));
  const x = c / cityMedian;
  return line(`${x < 0.6 ? 'faster than most' : x > 1.7 ? 'slower than most' : 'about average'} for Philly`);
}
async function share() {
  try { await navigator.clipboard.writeText(location.href); toast('Link copied'); }
  catch { toast('Copy the address bar to share this photo'); }
}
