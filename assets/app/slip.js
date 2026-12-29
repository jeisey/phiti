// The slip people fill in to report a photo or to add to what we say about a tag. This site has no server,
// so the slip becomes a filled-in GitHub issue that its author sends from their own account. Spam has to
// get past three things: that account, the limit below, and .github/workflows/reports.yml, which closes
// repeats and floods whatever a browser claims.
import { on, linkTo } from './store.js';
import { h, icon, num } from './ui.js';

const REPO = 'https://github.com/jeisey/phiti', DAY = 864e5, LIMIT = 5, LEAST = 10, MOST = 600;
const PHOTO = ['Personal or health information', 'Someone can be recognized', 'Hateful or explicit', 'The detected name is wrong', 'Something else'];
const TAG = { add: 'Add context or a story', fix: 'Correct something', remove: 'Remove something', misread: 'The name was misread' };

/** What this browser has started in the last 30 days: [[key, time], …]. */
let started = [];
const LOG = 'phiti-reports';
const recent = () => {
  try { started = JSON.parse(localStorage.getItem(LOG) || '[]'); } catch { /* private mode: this visit only */ }
  return started = (Array.isArray(started) ? started : []).filter((x) => Date.now() - x[1] < 30 * DAY);
};
const note = (key) => {
  started = [...recent().filter((x) => x[0] !== key || Date.now() - x[1] < DAY), [key, Date.now()]];
  try { localStorage.setItem(LOG, JSON.stringify(started)); } catch { /* as above */ }
};

const here = (hash) => `${location.origin}${location.pathname}${hash}`;
const issue = (title, lines, words) => `${REPO}/issues/new?${new URLSearchParams({ title, body: `${lines.map(([k, v]) => `- **${k}:** ${v}`).join('\n')}\n\n${words}` })}`;

export function reportPhoto(id) {
  slip({
    key: `photo ${id}`, look: `Photo report ${id}`, heading: 'Report this photo', ask: 'What’s wrong with it?', choices: PHOTO, freely: PHOTO.at(-1),
    label: 'Tell us more', small: 'if it helps', hint: 'Reports are public. Say what the problem is, but don’t repeat private details.',
    after: h('p', { class: 'fine' }, `We can take a photo off phiti. The original stays with the city, so also ask `,
      h('a', { href: 'https://www.phila.gov/departments/philly311/', target: '_blank', rel: 'noopener' }, 'Philly311'), ` about request No. ${id}.`),
    write: ({ choice, words }) => issue(`Photo report ${id}: ${choice}`, [['Photo', here(linkTo({ p: id }))], ['Reason', choice]], words),
  });
}

export function suggestLore(w, choice) {
  slip({
    key: `tag ${w.slug}`, look: `Tag feedback ${w.name}`, heading: `About ${w.name}`, ask: 'What would you like to do?', choices: Object.values(TAG), freely: 'always', chosen: TAG[choice],
    label: 'What should we know?', hint: 'Suggestions are public. Please leave out real names and anything private.', source: true,
    write: ({ choice: c, words, source }) => issue(`Tag feedback ${w.name}: ${c}`, [['Tag', here(linkTo({ writer: w.slug }))], ['Request', c], ...(source ? [['Source', source]] : [])], words),
  });
}

on('route', () => document.querySelector('.slip')?.close()); // Back leaves the slip as well

function slip(o) {
  const dlg = h('dialog', { class: 'slip', 'aria-labelledby': 'slip-title' });
  const show = (...kids) => dlg.replaceChildren(
    h('button', { class: 'shut', type: 'button', 'aria-label': 'Close', onclick: () => dlg.close() }, icon('close')),
    h('h2', { class: 'tall', id: 'slip-title', tabindex: -1 }, o.heading), ...kids.filter(Boolean));
  const buttons = (...b) => h('p', { class: 'actions' }, b);
  const close = (text) => h('button', { class: 'btn', type: 'button', onclick: () => dlg.close() }, text);
  const find = () => h('a', { href: `${REPO}/issues?${new URLSearchParams({ q: `is:issue "${o.look}"` })}`, target: '_blank', rel: 'noopener' }, 'See what was sent');

  const fill = () => {
    const words = h('textarea', { name: 'words', rows: 4, maxlength: MOST, 'aria-describedby': 'slip-hint', required: o.freely === 'always' });
    // A reason of its own says enough. "Something else" and suggestions need words.
    const check = () => { words.required = o.freely === 'always' || form.elements.choice.value === o.freely; words.setCustomValidity(words.required && words.value.trim().length < LEAST ? 'Please say a little more.' : ''); };
    const form = h('form', { onsubmit: send, oninput: check },
      h('fieldset', null, h('legend', null, o.ask), o.choices.map((c) => h('label', null, h('input', { type: 'radio', name: 'choice', value: c, required: true, checked: c === o.chosen }), c))),
      h('label', { class: 'field' }, h('span', null, `${o.label} `, o.small && h('small', null, o.small)), words),
      h('p', { class: 'fine', id: 'slip-hint' }, o.hint),
      o.source && h('label', { class: 'field' }, h('span', null, 'Link to a source ', h('small', null, 'if you have one')), h('input', { type: 'url', name: 'source', maxlength: 300, placeholder: 'https://' })),
      h('p', { class: 'fine' }, 'Next, GitHub opens with this filled in. Sending it takes a free GitHub account.'),
      buttons(h('button', { class: 'btn go', type: 'submit' }, 'Continue to GitHub'), close('Cancel')), o.after);
    show(form);
    check();
  };
  function send(e) {
    e.preventDefault();
    if (full()) return;
    const f = e.target.elements, url = o.write({ choice: f.choice.value, words: f.words.value.trim(), source: f.source?.value.trim() });
    note(o.key);
    open(url, '_blank', 'noopener');
    show(h('p', null, 'One step left: send it from the GitHub tab that just opened. Nothing reaches us until you do.'),
      buttons(h('a', { class: 'btn go', href: url, target: '_blank', rel: 'noopener' }, 'Open GitHub again'), close('Done')));
    dlg.querySelector('h2').focus();
  }
  /** Too many in one day: say so instead. */
  function full() {
    if (recent().filter((x) => Date.now() - x[1] < DAY).length < LIMIT) return false;
    show(h('p', null, `You have started ${num(LIMIT)} of these in the last day, which is the limit. It keeps spam out. Please come back tomorrow.`), buttons(close('Close')));
    return true;
  }

  const before = recent().findLast((x) => x[0] === o.key);
  if (!full()) {
    if (before) show(h('p', null, `You already started one on ${new Date(before[1]).toLocaleDateString('en-US', { month: 'long', day: 'numeric' })}. `, find(), '.'), buttons(h('button', { class: 'btn go', type: 'button', onclick: fill }, 'Start another'), close('Close')));
    else fill();
  }
  const page = document.documentElement, locked = page.classList.contains('modal');
  dlg.addEventListener('keydown', (e) => e.stopPropagation()); // R and the arrows belong to the page behind
  dlg.addEventListener('click', (e) => { if (e.target === dlg && !dlg.querySelector('textarea')?.value) dlg.close(); });
  dlg.addEventListener('close', () => { dlg.remove(); if (!locked) page.classList.remove('modal'); });
  document.body.append(dlg);
  page.classList.add('modal');
  dlg.showModal();
}
