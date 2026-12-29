// Boot, routing between views, header behaviour, keyboard shortcuts.
import { boot, on, st, res, db, go, visit, sync, hashFor, hasFilters, linkTo, saved, CLEAR } from './store.js';
import { h, icon, num, plural, toast, closeMenu } from './ui.js';
import { initTimeline } from './timeline.js';
import { initFilters } from './filters.js';
import { mountWall } from './wall.js';
import { intro, profile } from './context.js';
import { initPiece, shuffle } from './piece.js';
import { initSearch } from './search.js';

const view = document.getElementById('view'), top = document.getElementById('top');
let mounted = null; // { name, update(rows), destroy() }

// ---- views ----
const views = {
  wall(root) {
    let wall, key;
    return {
      update(rows) {
        const k = [st.hood, st.at, st.writer, hasFilters(), st.from, st.to, st.theme.join(), st.status, st.q, st.junk, db.complete].join('|');
        if (wall && k === key) { wall.update(rows); return; }
        const had = root.contains(document.activeElement) ? document.activeElement.dataset.row : null;
        key = k;
        wall?.destroy();
        root.replaceChildren();
        const p = profile();
        if (p) root.append(p);
        if (!rows.length) {
          root.append(h('div', { class: 'empty' }, h('h2', { class: 'tall' }, 'Clean wall'),
            h('p', null, db.complete ? 'No photos match all of those filters.' : 'Nothing yet. Older years are still loading.'),
            hasFilters() && h('button', { class: 'btn', type: 'button', onclick: () => go(CLEAR) }, 'Clear filters')));
          wall = null;
          return;
        }
        wall = mountWall(root, !p && !hasFilters() ? intro() : null);
        wall.update(rows);
        if (had) root.querySelector(`.wall [data-row="${had}"]`)?.focus({ preventScroll: true });
      },
      destroy() { wall?.destroy(); },
    };
  },
  blackbook(root) {
    let wall;
    return {
      update(rows) {
        wall?.destroy(); wall = null;
        const some = saved().length > 0;
        root.replaceChildren(h('section', { class: 'page-head' }, h('h1', { class: 'tall' }, 'Your blackbook'),
          h('p', null, rows.length ? 'Photos you saved. They live in this browser only.' : !db.complete ? 'Opening your blackbook…'
            : some ? 'None of your saved photos match those filters.'
              : 'Writers keep a blackbook of sketches and flicks. Open any photo and press Save to start yours.')));
        if (rows.length) { wall = mountWall(root); wall.update(rows); }
        else if (db.complete) root.append(h('p', { class: 'cta' }, some ? h('button', { class: 'btn', type: 'button', onclick: () => go(CLEAR) }, 'Clear filters')
          : h('a', { class: 'btn', href: linkTo({}) }, 'Go to the wall')));
      },
      destroy() { wall?.destroy(); },
    };
  },
  map: lazy(() => import('./map.js')),
  writers: lazy(() => import('./writers.js')),
  trends: lazy(() => import('./trends.js')),
  about: lazy(() => import('./about.js')),
};
function lazy(load) {
  return (root) => {
    let inner, dead = false, rows;
    root.append(h('p', { class: 'boot' }, 'One moment…'));
    load().then((m) => {
      if (dead) return;
      root.replaceChildren();
      inner = m.mount(root);
      if (rows) inner.update(rows);
    }).catch((e) => {
      if (dead) return;
      if (e.plain) root.replaceChildren(h('div', { class: 'empty' }, h('p', null, e.plain), h('a', { class: 'btn', href: hashFor({ view: 'wall' }) }, 'See the photos on the wall')));
      else { console.error(e); root.replaceChildren(h('p', { class: 'boot' }, 'This view failed to load. Check your connection and reload.')); }
    });
    return { update(x) { rows = x; inner?.update(x); }, destroy() { dead = true; inner?.destroy?.(); } };
  };
}

function mount() {
  if (mounted?.name !== st.view) {
    mounted?.destroy();
    view.replaceChildren();
    document.body.dataset.view = st.view;
    mounted = { name: st.view, ...views[st.view](view) };
  }
  mounted.update(res.rows);
}

function chrome() {
  for (const a of document.querySelectorAll('#nav a')) {
    const on_ = a.dataset.view === st.view;
    on_ ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current');
    // Filters follow you between views; sort and open photo do not.
    a.href = a.dataset.view === 'blackbook' ? '#/blackbook' : hashFor({ view: a.dataset.view, p: null });
    if (a.dataset.view === 'writers') a.hidden = !db.writers.length;
  }
  const n = saved().length, c = document.getElementById('book-count');
  c.textContent = num(n); c.hidden = !n;
  document.getElementById('search').placeholder = `Search a street, neighborhood or ${db.writers.length ? 'tag' : 'ZIP code'}`;
  const names = { wall: st.hood || st.writer || '', map: 'Map', writers: 'Tags', trends: 'Trends', blackbook: 'Blackbook', about: 'About' };
  document.title = names[st.view] ? `${names[st.view]} | phiti` : 'phiti: Philadelphia graffiti explorer';
}

// ---- header folds away on the way down, returns on the way up ----
let lastY = 0;
addEventListener('scroll', () => {
  const y = scrollY, d = y - lastY;
  if (Math.abs(d) < 6) return;
  top.classList.toggle('fold', d > 0 && y > 260);
  lastY = y;
}, { passive: true });
top.addEventListener('focusin', () => top.classList.remove('fold'));
/** The page starts below the whole header. While it folds or unfolds its height is not the answer: the page would jump under the finger. */
const fit = () => {
  if (top.classList.contains('fold') || top.getAnimations({ subtree: true }).some((a) => a.transitionProperty === 'height')) return;
  document.documentElement.style.setProperty('--top', `${top.offsetHeight}px`);
};
new ResizeObserver(fit).observe(top);
top.addEventListener('transitionend', fit);

// ---- theme ----
const themeBtn = document.getElementById('theme'), themeLink = document.getElementById('theme-link'), osDark = matchMedia('(prefers-color-scheme: dark)');
const dark = () => (document.documentElement.dataset.theme || (osDark.matches ? 'dark' : 'light')) === 'dark';
const themed = () => { themeLink.textContent = `Switch to ${dark() ? 'light' : 'dark'}`; dispatchEvent(new Event('themechange')); };
const flip = () => {
  const t = dark() ? 'light' : 'dark';
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem('phiti-theme', t); } catch { /* not remembered in private mode */ }
  themed();
};
themeBtn.append(icon('sun'));
themeBtn.addEventListener('click', flip);
themeLink.addEventListener('click', flip);
osDark.addEventListener('change', () => { if (!document.documentElement.dataset.theme) themed(); });
themed();

document.getElementById('shuffle').addEventListener('click', shuffle);
addEventListener('keydown', (e) => {
  if (e.metaKey || e.ctrlKey || e.altKey || /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
  if (e.key === 'r') shuffle();
});
addEventListener('popstate', sync);
addEventListener('hashchange', sync);
document.querySelector('.skip').addEventListener('click', (e) => { e.preventDefault(); view.focus(); });
// Links inside the site go through the same door as buttons, so scrolling and history behave alike.
document.addEventListener('click', (e) => {
  const a = e.target.closest?.('a[href^="#/"]');
  if (!a || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  e.preventDefault();
  if (db.man) visit(a.getAttribute('href')); else location.hash = a.getAttribute('href');
});

on('ready', () => {
  document.getElementById('boot')?.remove();
  initTimeline(); initFilters(); initSearch(); initPiece();
  chrome(); mount(); foot();
});
on('results', () => { if (mounted) { chrome(); if (mounted.name === st.view) mounted.update(res.rows); say(); } });
on('route', ({ view: changed }) => { closeMenu(); chrome(); if (changed || st.view === 'about') mount(); });
on('book', chrome);
on('complete', () => { if (db.failed) toast('Some years did not load. Reload to try again.'); foot(); });

/** Tell screen readers the new count, once things settle. */
let sayTimer;
function say() {
  clearTimeout(sayTimer);
  sayTimer = setTimeout(() => { document.getElementById('live').textContent = db.complete ? plural(res.rows.length, 'photo') : ''; }, 700);
}

function foot() {
  const d = new Date(db.man.data_through), days = Math.round((Date.now() - d) / 864e5);
  const c = db.man.coverage || {};
  document.getElementById('foot-data').textContent =
    `${num(db.man.total)} requests through ${d.toLocaleDateString('en-US', { month: 'long', day: 'numeric', year: 'numeric', timeZone: 'America/New_York' })}`
    + (days > 30 ? ` (${num(days)} days ago)` : '')
    + (c.scanned ? `. ${num(c.scanned)} of ${num(c.photos)} photos scanned for names.` : '.');
}

boot().catch((e) => {
  console.error(e);
  view.replaceChildren(h('div', { class: 'empty' }, h('h2', { class: 'tall' }, 'The wall did not load'), h('p', null, 'Check your connection, then reload the page.'),
    h('button', { class: 'btn', type: 'button', onclick: () => location.reload() }, 'Reload')));
});
