// Who's up: the All-City ranking. With no filters it is the full-history score;
// with filters it becomes "who's up here, then", ranked by photos.
import { db, st, go, linkTo, rowAt, hasFilters } from './store.js';
import { h, num, plural, dateShort, photoAlt } from './ui.js';
import { sticker, topWriters } from './context.js';
import { photoURL } from './store.js';
import { street, showTip, hideTip } from './ui.js';

const KEYS = [['score', 'All-City score'], ['ups', 'Ups'], ['spread', 'Spread'], ['run', 'Run'], ['fresh', 'Fresh']];
const WHY = {
  score: 'All-City score weighs how often, how widely, how long and how recently a name turns up.',
  ups: 'Ups: the most photos with the name in them.',
  spread: 'Spread: the most neighborhoods.',
  run: 'Run: the most months with at least one new photo.',
  fresh: 'Fresh: seen most recently.',
};

export function mount(root) {
  let by = 'score', limit = 60, rows = [];
  const paint = () => {
    const c = db.man.coverage, filtered = hasFilters();
    let list;
    if (filtered) list = topWriters(rows, 5000).map(([i, n]) => ({ w: db.writers[i], n }));
    else list = db.writers.map((w) => ({ w, n: w.n })).sort((a, b) => (by === 'score' ? a.w.rank - b.w.rank : b.w.parts[by] - a.w.parts[by] || a.w.rank - b.w.rank));
    const scope = [st.hood || st.area || (st.zip && `ZIP ${st.zip}`) || (st.at && street(st.at))].filter(Boolean).join('');
    root.replaceChildren(
      h('section', { class: 'page-head' },
        h('h1', { class: 'tall' }, scope ? `Who's up in ${scope}` : filtered ? "Who's up in this selection" : "Who's up"),
        h('div', null, h('p', null, 'phiti reads the names on the wall out of every photo it can, then groups the ones that keep coming back. ',
          filtered ? 'Ranked by photos inside your filters.' : WHY[by]),
        c.scanned < c.photos && h('p', { class: 'fine' }, `So far ${num(c.scanned)} of ${num(c.photos)} photos have been scanned and ${num(c.attributed)} carry a name we can read. Ranks will move as the rest are read.`),
        !filtered && h('div', { class: 'seg', role: 'radiogroup', 'aria-label': 'Rank by' }, KEYS.map(([k, t]) =>
          h('button', { type: 'button', role: 'radio', 'aria-checked': String(k === by), onclick: () => { by = k; paint(); } }, t))))),
      list.length ? h('section', { class: 'podium' }, list.slice(0, 5).map(({ w, n }, i) => slap(w, n, i))) : h('div', { class: 'empty' }, h('h2', { class: 'tall' }, 'No names yet'),
        h('p', null, 'None of the photos in this selection carry a name we could read.'),
        h('button', { class: 'btn', type: 'button', onclick: () => go({ hood: '', area: '', zip: '', at: '', q: '', from: null, to: null, theme: [], status: '', writer: '' }) }, 'Show everyone')),
      list.length > 5 && table(list.slice(5, limit), 6, by, filtered),
      list.length > limit && h('p', { class: 'cta' }, h('button', { class: 'btn', type: 'button', onclick: () => { limit += 100; paint(); } }, `Show more of ${num(list.length)}`)),
    );
  };
  return { update(x) { rows = x; paint(); } };
}

/** A sticker slapped on that writer's best photo. */
function slap(w, n, i) {
  const top = (w.top || []).map(([y, r]) => rowAt(y, r)).filter((r) => db.media[r]);
  return h('article', { class: `slap s${i}` },
    top.length > 0 && h('div', { class: 'flicks' }, top.slice(0, i ? 1 : 3).map((r) => h('img', { src: photoURL(r), alt: photoAlt(w.name, street(db.addr[db.a[r]])), loading: 'lazy', referrerpolicy: 'no-referrer', onerror: (e) => e.target.remove() }))),
    sticker(w.name, { href: linkTo({ writer: w.slug }), tilt: [-3, 2, -1.5, 2.5, -2][i], tone: db.writers.indexOf(w) % 3 === 1 ? 'blue' : 'red' }),
    h('p', null, h('b', null, i + 1), ` ${plural(n, 'photo')}, ${plural(w.hoods_n ?? w.hoods.length, 'neighborhood')}`));
}

function table(list, start, by, filtered) {
  const max = Math.max(...list.map((x) => x.n), 1);
  return h('div', { class: 'scroll' }, h('table', { class: 'board' },
    h('thead', null, h('tr', null, ['#', 'Name', 'Year by year', 'Photos', 'Hoods', 'First to last seen', filtered ? null : 'Score'].filter(Boolean).map((t, i) => h('th', { scope: 'col', class: `c${i}` }, t)))),
    h('tbody', null, list.map(({ w, n }, i) => h('tr', null,
      h('td', { class: 'c0' }, start + i),
      h('td', { class: 'c1' }, h('a', { class: 'hand', href: linkTo({ writer: w.slug }) }, w.name)),
      h('td', { class: 'c2' }, spark(w.years)),
      h('td', { class: 'c3' }, h('span', { class: 'inbar' }, h('i', { style: { width: `${(n / max) * 100}%` } }), h('b', null, num(n)))),
      h('td', { class: 'c4' }, w.hoods_n ?? w.hoods.length),
      h('td', { class: 'c5' }, `${w.first.slice(0, 4)} to ${w.last.slice(0, 4)}`),
      !filtered && h('td', { class: 'c6' }, Math.round(by === 'score' ? w.score : w.parts[by] * 100)))))));
}
function spark(years) {
  const max = Math.max(1, ...years);
  return h('span', { class: 'spark', onpointerleave: hideTip }, years.map((n, i) => h('i', { style: { height: `${n ? Math.max(8, (n / max) * 100) : 0}%` }, onpointerenter: (e) => showTip(e.clientX, e.clientY, h('strong', null, 2014 + i), plural(n, 'photo')) })));
}
export { dateShort };
