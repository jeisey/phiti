// Most observed tags: the All-City ranking. With no filters it is the full-history score;
// with filters it becomes "most observed here, then", ranked by photos.
import { db, st, go, linkTo, rowAt, hasFilters, photoURL, select, writerStats } from './store.js';
import { h, num, plural, photoAlt, street, showTip, hideTip, toDate } from './ui.js';
import { sticker, yearAt } from './context.js';

const KEYS = [['score', 'All-City score'], ['ups', 'Most observed'], ['spread', 'Spread'], ['run', 'Run'], ['fresh', 'Fresh'], ['lore', 'Lore']];
const WHY = {
  score: 'All-City score weighs how often, how widely, how long and how recently a tag was reported.',
  ups: 'Most observed: tags detected in the most photos.',
  spread: 'Spread: reported in the most neighborhoods.',
  run: 'Run: the most months with at least one new report.',
  fresh: 'Fresh: reported most recently.',
  lore: 'Lore: names with a story behind them. Open one to read it.',
};

export function mount(root) {
  let by = 'score', limit = 60, rows = [];
  // Every number in a row describes the same photos: all of the writer's, or those inside the filters.
  const RANK = { ups: (x) => x.n, spread: (x) => x.hoods.size, run: (x) => x.months.size, fresh: (x) => x.last };
  const paint = () => {
    const c = db.man.coverage, filtered = hasFilters();
    const list = [...writerStats(filtered ? rows : select())].map(([i, x]) => ({ w: db.writers[i], x })).filter(({ w }) => filtered || by !== 'lore' || w.lore);
    list.sort((a, b) => (filtered ? b.x.n - a.x.n : RANK[by] ? RANK[by](b.x) - RANK[by](a.x) : 0) || a.w.rank - b.w.rank);
    const focus = root.contains(document.activeElement) ? document.activeElement.dataset.k : null;
    const scope = [st.hood || st.area || (st.zip && `ZIP ${st.zip}`) || (st.at && street(st.at))].filter(Boolean).join('');
    root.replaceChildren(
      h('section', { class: 'page-head' },
        h('h1', { class: 'tall' }, scope ? `Most observed tags in ${scope}` : filtered ? 'Most observed tags in this selection' : 'Most observed tags'),
        h('div', null, h('p', null, 'Software detects names in the photos and groups the ones that keep coming back. Each observation is one photo of a name, not proof of who wrote it. ',
          filtered ? 'Ranked by observations inside your filters.' : WHY[by]),
        // A few photos can never be downloaded, so "done" is 99%.
        h('p', { class: 'fine' }, c.scanned < c.photos * 0.99
          ? `So far ${num(c.scanned)} of ${num(c.photos)} photos have been scanned and ${num(c.attributed)} carry a name we can read. Ranks will move as the rest are read.`
          : `${num(c.attributed)} of ${num(c.photos)} photos carry a name we are sure enough of. Most tags are too wild to read, so every count is a minimum.`),
        !filtered && h('div', { class: 'seg', role: 'group', 'aria-label': 'Rank by' }, KEYS.filter(([k]) => k !== 'lore' || db.writers.some((w) => w.lore)).map(([k, t]) =>
          h('button', { type: 'button', data: { k }, 'aria-pressed': String(k === by), onclick: () => { by = k; paint(); } }, t))))),
      list.length ? h('section', { class: 'podium' }, list.slice(0, 5).map(({ w, x }, i) => slap(w, x, i))) : h('div', { class: 'empty' }, h('h2', { class: 'tall' }, 'No names yet'),
        h('p', null, 'None of the photos in this selection carry a name we could read.'),
        h('button', { class: 'btn', type: 'button', onclick: () => go({ hood: '', area: '', zip: '', at: '', q: '', from: null, to: null, theme: [], status: '', writer: '' }) }, 'Show all tags')),
      list.length > 5 && table(list.slice(5, limit), 6, by, filtered),
      list.length > limit && h('p', { class: 'cta' }, h('button', { class: 'btn', type: 'button', onclick: () => { const from = limit - 5; limit += 100; paint(); root.querySelectorAll('.board tbody a')[from]?.focus(); } }, `Show more of ${num(list.length)}`)),
    );
    if (focus) root.querySelector(`[data-k="${focus}"]`)?.focus({ preventScroll: true });
  };
  return { update(x) { rows = x; paint(); } };
}

/** A sticker slapped on the best photo of that tag. */
function slap(w, x, i) {
  const top = (w.top || []).map(([y, r]) => rowAt(y, r)).filter((r) => db.media[r]);
  return h('article', { class: `slap s${i}` },
    top.length > 0 && h('div', { class: 'flicks' }, top.slice(0, i ? 1 : 3).map((r) => h('img', { src: photoURL(r), alt: photoAlt(w.name, street(db.addr[db.a[r]])), loading: 'lazy', referrerpolicy: 'no-referrer', onerror: (e) => e.target.remove() }))),
    sticker(w.name, { href: linkTo({ writer: w.slug }), tilt: [-3, 2, -1.5, 2.5, -2][i], tone: db.writers.indexOf(w) % 3 === 1 ? 'blue' : 'red' }),
    h('p', null, h('b', null, i + 1), ` ${plural(x.n, 'photo')}, ${plural(x.hoods.size, 'neighborhood')}`));
}

function table(list, start, by, filtered) {
  const max = Math.max(...list.map(({ x }) => x.n), 1), year = (t) => toDate(t).getUTCFullYear();
  return h('div', { class: 'scroll' }, h('table', { class: 'board' },
    h('thead', null, h('tr', null, ['#', 'Name', 'Year by year', 'Photos', 'Hoods', 'First to last reported', filtered ? null : 'Score'].filter(Boolean).map((t, i) => h('th', { scope: 'col', class: `c${i}` }, t)))),
    h('tbody', null, list.map(({ w, x }, i) => h('tr', null,
      h('td', { class: 'c0' }, start + i),
      h('td', { class: 'c1' }, h('a', { class: 'hand', href: linkTo({ writer: w.slug }) }, w.name), w.lore && by !== 'lore' && h('small', { class: 'has-lore' }, 'Lore')),
      h('td', { class: 'c2' }, spark(x.years)),
      h('td', { class: 'c3' }, h('span', { class: 'inbar' }, h('i', { style: { width: `${(x.n / max) * 100}%` } }), h('b', null, num(x.n)))),
      h('td', { class: 'c4' }, x.hoods.size),
      h('td', { class: 'c5' }, year(x.first) === year(x.last) ? year(x.last) : `${year(x.first)} to ${year(x.last)}`),
      !filtered && h('td', { class: 'c6' }, Math.round(by in w.parts ? w.parts[by] * 100 : w.score)))))));
}
function spark(years) {
  const max = Math.max(1, ...years);
  return h('span', { class: 'spark', onpointerleave: hideTip }, years.map((n, i) => h('i', { style: { height: `${n ? Math.max(8, (n / max) * 100) : 0}%` }, onpointerenter: (e) => showTip(e.clientX, e.clientY, h('strong', null, yearAt(i)), plural(n, 'photo')) })));
}
