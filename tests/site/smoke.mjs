// Browser smoke test for the static site. Serves the repo, stubs every outside request (photos,
// map tiles) and walks the main flows on desktop and phone sizes.
//   node tests/site/smoke.mjs [path/to/site-data] [part of a test's name]
import { createRequire } from 'node:module';
import http from 'node:http';
import os from 'node:os';
import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const { chromium } = createRequire(import.meta.url)('playwright');
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const DATA = path.resolve(process.argv[2] || path.join(ROOT, 'site-data'));
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.woff2': 'font/woff2', '.png': 'image/png' };
const server = http.createServer(async (req, res) => {
  const p = decodeURIComponent(new URL(req.url, 'http://x').pathname);
  const file = p.startsWith('/site-data/') ? path.join(DATA, p.slice(11)) : path.join(ROOT, p === '/' ? 'index.html' : p);
  try { const b = await fs.readFile(file); res.writeHead(200, { 'content-type': TYPES[path.extname(file)] || 'application/octet-stream' }); res.end(b); }
  catch { res.writeHead(404); res.end(); }
});
await new Promise((r) => server.listen(0, r));
const URL_ = `http://127.0.0.1:${server.address().port}/`;
const PHOTO = '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="800"><rect width="600" height="800" fill="#987"/></svg>';
const man = JSON.parse(await fs.readFile(path.join(DATA, 'manifest.json'), 'utf8'));
const hasWriters = (man.coverage?.attributed || 0) > 0;

const browser = await chromium.launch({ args: ['--use-gl=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] });
let failed = 0;
// One page per core. All of them at once starves each of drawing time, and a click waits for two drawn frames.
let free = Math.max(1, os.availableParallelism());
const waiting = [];
const turn = () => (free > 0 ? (free--, null) : new Promise((go) => waiting.push(go)));
const done = () => { const next = waiting.shift(); if (next) next(); else free++; };
async function run(name, opts, fn) {
  if (process.argv[3] && !name.includes(process.argv[3])) return;
  await turn();
  try { await attempt(name, opts, fn); } finally { done(); }
}
async function attempt(name, opts, fn) {
  const ctx = await browser.newContext(opts), page = await ctx.newPage(), errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource|ERR_/.test(m.text())) errors.push(m.text()); });
  await page.route((u) => u.hostname !== '127.0.0.1', (r) => (/cloudfront|force\.com/.test(r.request().url()) ? r.fulfill({ contentType: 'image/svg+xml', body: PHOTO }) : r.abort()));
  const t = Date.now();
  try {
    await fn(page);
    if (errors.length) throw new Error(`page errors: ${errors.slice(0, 3).join(' | ')}`);
    const over = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    if (over > 0) throw new Error(`page scrolls sideways by ${over}px`);
    console.log(`ok    ${name} (${Date.now() - t} ms)`);
  } catch (e) { failed++; console.log(`FAIL  ${name}: ${e.message}${errors.length ? ` [${errors.slice(0, 2).join(' | ')}]` : ''}`); }
  await ctx.close();
}
const open = async (page, hash = '#/wall') => { await page.goto(URL_ + hash); await page.waitForFunction(() => !document.querySelector('.tally')?.textContent.includes('so far') && document.querySelector('.tally')?.textContent, null, { timeout: 30000 }); };
const tally = async (page) => Number((await page.locator('.tally').textContent()).replace(/\D/g, ''));
const assert = (x, msg) => { if (!x) throw new Error(msg); };
const desktop = { viewport: { width: 1360, height: 860 } }, phone = { viewport: { width: 375, height: 760 }, hasTouch: true, isMobile: true };

await Promise.all([
  run('wall loads every photo and windows the DOM', desktop, async (p) => {
    await open(p);
    assert(await tally(p) === man.photos, `tally ${await tally(p)} != manifest photos ${man.photos}`);
    await p.waitForSelector('.wall .tile.in');
    assert(await p.locator('.tile').count() < 300, 'too many tiles in the DOM');
    await p.evaluate(() => scrollTo(0, document.body.scrollHeight));
    await p.waitForTimeout(400);
    const last = await p.locator('.wall .tile').count();
    assert(last > 3, 'no tiles at the end of the wall');
  }),
  run('opening: the number is sprayed on once, then says what it counts', desktop, async (p) => {
    const ink = () => p.evaluate(() => { const c = document.querySelector('.spray canvas'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; let n = 0; for (let i = 3; i < d.length; i += 4) n += d[i] > 200; return n / (d.length / 4); });
    await p.goto(`${URL_}#/wall`); await p.waitForSelector('.intro canvas');
    assert(await p.locator('h1.told').count() === 0, 'the words come after the number');
    const some = await ink();
    await open(p); // older years arrive while the can is out, and the wall is laid out again
    await p.waitForSelector('h1.told', { timeout: 15000 });
    const all = await ink();
    assert(all > some && all > 0.1, `paint: ${some} then ${all}`);
    assert(await p.locator('.intro h1 .sr').textContent() === `${man.total.toLocaleString('en-US')} graffiti removal requests`, 'the same for a screen reader');
    await p.setViewportSize({ width: 390, height: 800 }); await p.waitForSelector('.intro.flat');
    await p.waitForFunction(() => document.querySelector('.spray canvas').clientWidth < 420); await p.waitForTimeout(200);
    assert(Math.abs(await ink() - all) < 0.03 && await p.locator('h1.told').count() === 1, 'a new size keeps the paint');
    const paint = () => p.evaluate(() => { const c = document.querySelector('.spray canvas'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; for (let i = 3; i < d.length; i += 4) if (d[i] > 250) return d[i - 3]; });
    const light = await paint();
    await p.locator('#nav [data-view=about]').click(); await p.waitForSelector('.about'); await p.locator('#theme-link').click();
    await p.locator('#nav [data-view=wall]').click(); await p.waitForSelector('.intro');
    await p.waitForFunction((was) => { const c = document.querySelector('.spray canvas'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; for (let i = 3; i < d.length; i += 4) if (d[i] > 250) return Math.abs(d[i - 3] - was) > 150; }, light, { timeout: 3000 });
    await p.goto('about:blank'); await p.emulateMedia({ reducedMotion: 'reduce' }); await p.goto(`${URL_}#/wall`);
    await p.waitForSelector('h1.told', { timeout: 3000 });
  }),
  run('photo view: open, step, save, close, deep link', desktop, async (p) => {
    await open(p);
    await p.locator('.tile').nth(2).click();
    await p.waitForSelector('#piece[open] .info h2');
    const a = p.url();
    await p.keyboard.press('ArrowRight');
    await p.waitForFunction((u) => location.href !== u, a);
    await p.locator('.save').click();
    const kept = p.url();
    await p.keyboard.press('Escape');
    await p.waitForSelector('#piece:not([open])', { state: 'attached' });
    assert(!p.url().includes('p='), 'closing should drop the photo from the link');
    assert((await p.locator('#book-count').textContent()) === '1', 'blackbook count');
    await p.goto('about:blank'); await p.goto(kept);
    await p.waitForSelector('#piece[open] .info h2');
  }),
  run('back button closes the photo and undoes filters', desktop, async (p) => {
    await open(p);
    const all = await tally(p);
    await p.getByRole('button', { name: 'Where' }).click();
    await p.locator('.menu .opts button').first().click();
    await p.waitForSelector('.profile.hood');
    const some = await tally(p);
    assert(some > 0 && some < all, 'neighborhood filter narrows the wall');
    await p.locator('.tile').first().click(); await p.waitForSelector('#piece[open]');
    await p.goBack(); await p.waitForSelector('#piece:not([open])', { state: 'attached' });
    assert(await tally(p) === some, 'filter survives closing a photo');
    await p.goBack(); await p.waitForFunction((n) => document.querySelector('.tally').textContent.replace(/\D/g, '') === String(n), all);
  }),
  run('search finds an address and lists its history', desktop, async (p) => {
    await open(p);
    await p.keyboard.press('/');
    await p.keyboard.type('spruce st');
    await p.waitForSelector('#search-results [role=option]');
    const addr = p.locator('#search-results .group', { hasText: 'Addresses' }).locator('xpath=following-sibling::div[1]');
    await addr.click();
    await p.waitForSelector('.profile.wallp .life :is(.dot, .col)');
  }),
  run('search: every result can be clicked, Enter finds a place by name', desktop, async (p) => {
    await open(p);
    await p.keyboard.press('/'); await p.keyboard.type('s');
    await p.locator('#search-results [role=option]').first().click({ timeout: 3000 }); // a real click: nothing may lie on top
    await p.waitForFunction(() => /[?&](hood|tag)=/.test(location.hash), null, { timeout: 3000 });
    assert(!p.url().includes('from='), 'the click must not reach the timeline');
    await p.keyboard.press('/'); await p.keyboard.type('fishtown'); await p.keyboard.press('Enter');
    await p.waitForSelector('.profile.hood');
    assert(p.url().endsWith('?hood=Fishtown'), `Enter went to ${p.url()}`);
  }),
  run('a filter picked with Enter closes its menu, and starts at the top', desktop, async (p) => {
    await open(p);
    await p.evaluate(() => scrollTo(0, 30000)); await p.waitForSelector('.fold', { state: 'attached' });
    await p.evaluate(() => scrollTo(0, 29000)); // scrolling up brings the filters back
    await p.getByRole('button', { name: 'Where' }).click();
    await p.locator('.menu input').fill('fish'); await p.keyboard.press('Enter');
    await p.waitForSelector('.profile.hood');
    assert(await p.locator('.menu').count() === 0, 'the menu reopened');
    assert(await p.evaluate(() => scrollY) === 0, 'new results should start at the top');
    assert(await p.evaluate(() => document.activeElement.dataset.label) === 'Where', 'focus stays on the chip');
    await p.goBack(); await p.waitForFunction(() => scrollY > 20000, null, { timeout: 3000 });
  }),
  run('scrolling up: the header comes back without moving the page', phone, async (p) => {
    await open(p, `#/wall?hood=${encodeURIComponent('Fishtown')}`); await p.waitForSelector('.profile.hood');
    const tops = await p.evaluate(async () => {
      const frame = () => new Promise((r) => requestAnimationFrame(r)), el = document.querySelector('.profile'), at = async (y) => { scrollTo(0, y); while (scrollY !== y) await frame(); };
      await at(700); while (!document.querySelector('#top.fold')) await frame();
      await new Promise((r) => setTimeout(r, 400));
      await at(600); while (document.querySelector('#top.fold')) await frame();
      const seen = [], end = performance.now() + 500;
      while (performance.now() < end) { seen.push(Math.round(el.getBoundingClientRect().top)); await frame(); }
      return seen;
    });
    assert(Math.max(...tops) - Math.min(...tops) <= 1, `the page moved between ${Math.min(...tops)} and ${Math.max(...tops)}`);
  }),
  run('photo view: messages show inside it, closing leaves no trace in Back', desktop, async (p) => {
    await open(p, '#/trends'); await p.locator('#nav [data-view=wall]').click();
    await p.locator('.wall .tile').nth(1).click(); await p.waitForSelector('#piece[open]');
    await p.keyboard.press('s'); await p.waitForSelector('#piece #toast.on');
    await p.locator('.next').click(); assert(await p.evaluate(() => document.activeElement.classList.contains('next')), 'focus stays on Next');
    await p.keyboard.press('Control+s'); assert(await p.locator('#book-count').textContent() === '1', 'Ctrl+S is not Save');
    await p.keyboard.press('Escape'); await p.waitForSelector('#piece:not([open])', { state: 'attached' });
    await p.goBack(); await p.waitForSelector('.charts');
    assert(await p.locator('#piece[open]').count() === 0, 'Back reopened the photo');
  }),
  run('blackbook holds only what was saved', desktop, async (p) => {
    await open(p);
    for (const i of [1, 3]) { await p.locator('.wall .tile').nth(i).click(); await p.waitForSelector('#piece[open]'); await p.keyboard.press('s'); await p.keyboard.press('Escape'); await p.waitForSelector('#piece:not([open])', { state: 'attached' }); }
    await p.locator('#nav [data-view=blackbook]').click();
    await p.waitForFunction(() => document.querySelector('.tally').textContent === '2 photos');
    await p.locator('.wall .tile').first().click(); await p.waitForSelector('#piece[open]');
    const a = p.url(); await p.keyboard.press('ArrowRight'); await p.waitForFunction((u) => location.href !== u, a);
    const b = p.url(); await p.keyboard.press('ArrowRight'); await p.waitForTimeout(150);
    assert(p.url() === b, 'Next left the blackbook');
    await p.keyboard.press('s'); await p.keyboard.press('Escape');
    await p.waitForFunction(() => document.querySelector('.tally').textContent === '1 photo');
  }),
  run('one year fails to load: the rest still works, without a freeze', desktop, async (p) => {
    await p.route('**/requests/2018.json*', (r) => r.fulfill({ status: 503 }));
    await p.addInitScript(() => { window.longest = 0; new PerformanceObserver((l) => l.getEntries().forEach((e) => { window.longest = Math.max(window.longest, e.duration); })).observe({ type: 'longtask' }); });
    await open(p);
    assert(await tally(p) > man.photos * 0.8 && await tally(p) < man.photos, 'the other years should be there');
    assert(await p.evaluate(() => window.longest) < 5000, 'the page froze');
    assert((await p.locator('#toast').textContent()).includes('did not load'), 'say so');
  }),
  run('a photo opened before loading ends is brought up to date', desktop, async (p) => {
    let slow = true;
    const old = new Set(man.years.slice(0, -2).map((y) => String(y.y)));
    await p.route('**/site-data/requests/*', async (r) => { while (slow && old.has(/(\d{4})\.json/.exec(r.request().url())[1])) await new Promise((ok) => setTimeout(ok, 50)); await r.continue(); });
    await p.goto(`${URL_}#/wall`); await p.waitForSelector('.wall .tile');
    // Find a wall that was also reported in the older years.
    const id = await p.evaluate(async () => { const { db, rowsAtAddress } = await import('./assets/app/store.js'); for (let r = db.N - 1; r > 0; r--) if (db.mo[r] >= 0 && db.first[r] === -1 && rowsAtAddress(db.a[r]).length > 5) return db.id[r]; });
    await p.evaluate((x) => { location.hash = `#/wall?p=${x}`; }, id);
    await p.waitForSelector('#piece[open] .lifeline');
    const count = () => p.locator('.lifeline small').first().textContent();
    const before = await count(); slow = false;
    await p.waitForFunction((x) => document.querySelector('.lifeline small').textContent !== x, before, { timeout: 15000 });
    assert(parseInt(await count(), 10) > parseInt(before, 10), 'older reports should join');
    assert(!(await p.locator('.fate').textContent()).includes('same day'), 'under 24 hours is not the same day');
  }),
  run('trends: choosing dates never invents a rise', desktop, async (p) => {
    const read = async (hash) => { await open(p, hash); await p.waitForSelector('.updown'); return p.locator('.updown').textContent(); };
    const all = await read('#/trends'); await p.goto('about:blank');
    assert(await read('#/trends?from=2025-01') === all, 'the comparison changed with the dates');
    if (man.data_through > '2026-12') {
      assert(/almost no photos from Feb 2026 to Nov 2026/.test(await p.locator('.page-head').first().textContent()), 'say that the city stopped publishing photos');
      assert(!/2026/.test((await p.locator('.card', { hasText: 'Heating up' }).textContent()).replace('Jan 2026', '')), 'compare full years, not the hole in the feed');
    }
  }),
  man.files.weather && run('trends: weather and income sections are drawn, and follow the filters', desktop, async (p) => {
    await open(p, '#/trends'); await p.waitForSelector('.part.weather .swing'); await p.waitForSelector('.part.hood_stats .twins');
    const words = await p.locator('.part').allTextContents();
    assert(words.length === 2 && !/NaN|undefined|Infinity|null/.test(words.join()), 'a figure is missing');
    assert(/How sound is the data/.test(await p.locator('.charts').last().textContent()), 'the checks close the page');
    await p.getByRole('button', { name: 'Neighborhoods' }).click(); // the jump link
    await p.waitForFunction(() => { const t = document.querySelector('.part.hood_stats').getBoundingClientRect().top; return t > -10 && t < innerHeight / 2; }, null, { timeout: 5000 });
    await p.goto('about:blank'); await open(p, '#/trends?hood=Byberry'); await p.waitForSelector('.part.hood_stats .twins');
    assert(await p.locator('.part.weather .swing').count() === 0, 'too few photos to say anything about the weather');
  }),
  man.files.weather && run('trends: the two maps point at the same place, and a click opens it', desktop, async (p) => {
    const { features } = JSON.parse(await fs.readFile(path.join(DATA, 'neighborhoods.json'), 'utf8')), nth = features.findIndex((f) => f.properties.name === 'Fishtown');
    await open(p, '#/trends'); await p.waitForSelector('.twins path');
    const shape = p.locator('.twins svg').first().locator('path').nth(nth);
    await shape.hover(); assert(/Fishtown.*median income/.test(await p.locator('.tip').textContent()), 'figures on hover');
    assert(await p.locator('.twins path.lit').count() === 2, 'found on both maps');
    await shape.click(); await p.waitForSelector('.profile.hood');
    assert(p.url().endsWith('?hood=Fishtown'), p.url());
  }),
  man.files.weather && run('weather or Census figures missing: Trends still works without them', phone, async (p) => {
    await p.route('**/weather.json*', (r) => r.fulfill({ status: 503 })); await p.route('**/hood_stats.json*', (r) => r.fulfill({ status: 503 }));
    await open(p, '#/trends'); await p.waitForSelector('.chart .line');
    assert(await p.locator('.card').count() >= 6 && await p.locator('.part .chart').count() === 0, 'the other charts stay');
  }),
  run('broken links: bad months, unknown styles, script in a field', desktop, async (p) => {
    await open(p, '#/wall?from=2013-05&to=2020-13&theme=nope&q=%3Cimg%20src%3Dx%20onerror%3Dalert(1)%3E');
    assert(!/undefined|NaN/.test(await p.locator('#filters').textContent()), 'nonsense in the filters');
    await p.goto('about:blank'); await open(p, '#/wall?from=2020-05&to=2019-05');
    assert(await tally(p) > 0, 'reversed dates should be read the right way round');
    await p.keyboard.press('Tab'); await p.keyboard.press('Enter'); // the skip link
    assert(p.url().includes('from=2020-05') && await p.evaluate(() => document.activeElement.id) === 'view', 'the skip link lost the page');
  }),
  run('no WebGL: the map says why', desktop, async (p) => {
    await p.addInitScript(() => { const g = HTMLCanvasElement.prototype.getContext; HTMLCanvasElement.prototype.getContext = function (t, ...a) { return /webgl/.test(t) ? null : g.call(this, t, ...a); }; });
    await open(p, '#/map'); await p.getByText('WebGL 2').waitFor();
  }),
  run('system dark mode: readable on red', { ...desktop, colorScheme: 'dark' }, async (p) => {
    await open(p, '#/map');
    assert(await p.locator('.play-btn').evaluate((el) => getComputedStyle(el).color) === 'rgb(19, 20, 21)', 'white on the lighter red is too faint');
  }),
  run('drips: drag to choose dates', desktop, async (p) => {
    await open(p);
    const all = await tally(p), b = await p.locator('#timeline').boundingBox();
    await p.mouse.move(b.x + b.width * 0.4, b.y + 30); await p.mouse.down(); await p.mouse.move(b.x + b.width * 0.6, b.y + 30, { steps: 5 }); await p.mouse.up();
    await p.waitForFunction(() => /from=\d{4}-\d{2}&to=\d{4}-\d{2}/.test(location.hash));
    const some = await tally(p);
    assert(some > 0 && some < all, 'date brush narrows the wall');
  }),
  run('map: dots, neighborhoods, photos up close, replay', desktop, async (p) => {
    await open(p, '#/map');
    await p.waitForFunction(() => window.__phitiMap?.getLayer('dots'));
    await p.getByRole('button', { name: 'Neighborhoods' }).click();
    await p.waitForSelector('.legend li:nth-child(3)');
    await p.getByRole('button', { name: 'Photos', exact: true }).click();
    await p.evaluate(() => { window.__phitiMap.jumpTo({ center: [-75.158, 39.9415], zoom: 17 }); });
    await p.waitForSelector('.pin .tile');
    await p.locator('.play-btn').click();
    await p.waitForSelector('.map-clock b');
    await p.locator('.play-btn').click();
  }),
  run('trends draws its charts', desktop, async (p) => { await open(p, '#/trends'); await p.waitForSelector('.chart .line'); assert(await p.locator('.card').count() >= 6, 'expected at least six cards'); }),
  run('unknown names in a link show an empty wall, not the wrong photos', desktop, async (p) => { await open(p, '#/wall?hood=Nowhere'); assert(await tally(p) === 0, 'should match nothing'); await p.getByRole('button', { name: 'Clear filters' }).click(); await p.waitForSelector('.intro'); }),
  hasWriters && run('writers.json missing: photos still load', desktop, async (p) => { await p.route('**/writers.json*', (r) => r.fulfill({ status: 404 })); await open(p); assert(await tally(p) === man.photos, 'all photos'); }),
  hasWriters && run('writers: ranking, profile, filtered ranking', desktop, async (p) => {
    await open(p, '#/writers');
    await p.locator('.podium a.sticker').first().click();
    await p.waitForSelector('.profile.writer .meters');
    assert(await tally(p) > 0, 'a ranked writer has photos');
    await p.goBack(); await p.waitForSelector('.podium');
    const hoods = await p.locator('.podium p, .board td.c4').evaluateAll((els) => els.map((e) => +(e.textContent.match(/(\d+) neighborhood/) || [0, e.textContent])[1] || 0));
    const list = JSON.parse(await fs.readFile(path.join(DATA, 'writers.json'), 'utf8')).writers;
    if (list.some((w) => w.hoods.length === 8 && w.n > 200)) assert(Math.max(...hoods) > 8, 'neighborhoods are counted, not capped at the list of eight');
  }),
  hasWriters && run('wording: names are observed, never pinned on a writer', desktop, async (p) => {
    const { writers } = JSON.parse(await fs.readFile(path.join(DATA, 'writers.json'), 'utf8')), w = writers.find((x) => !x.lore);
    const says = async (sel) => (await p.locator(sel).allInnerTexts()).join(' ');
    const old = /writer|who.s up|last seen|active month/i;
    await open(p, `#/writers?hood=${encodeURIComponent(man.hoods[writers[0].hoods[0][0]])}`); // an old link
    await p.waitForSelector('.podium');
    assert(/most observed tags in/i.test(await says('.page-head h1')), 'the ranking, from an old link');
    let text = await says('header, main');
    await p.locator('.podium a.sticker').first().click(); await p.waitForSelector('.profile.writer');
    assert(/[?&]tag=/.test(p.url()), `the address says ${p.url()}`);
    await p.goto('about:blank'); await open(p, `#/wall?writer=${w.slug}`); await p.waitForSelector('.profile.writer');
    text += await says('header, main');
    assert(/Observations[^]*last reported/i.test(text), 'observations, last reported');
    await p.locator('.wall .tile').first().click(); await p.waitForSelector('#piece[open] .who-row');
    text += await says('#piece .info');
    assert(/Detected inscription/.test(text), 'detected inscription');
    assert(!old.test(text), `still says "${text.match(old)?.[0]}"`);
  }),
  run('report a photo: a filled-in GitHub issue, five a day, and nothing behind it moves', desktop, async (p) => {
    await p.addInitScript(() => { window.sent = []; window.open = (u) => { window.sent.push(u); }; });
    await open(p); await p.locator('.wall .tile').first().click(); await p.waitForSelector('#piece[open]');
    const id = new URL(p.url().replace('#/', '')).searchParams.get('p'), at = p.url();
    const report = p.locator('#piece').getByRole('button', { name: 'Report', exact: true }), go = p.getByRole('button', { name: 'Continue to GitHub' });
    await report.click(); await p.waitForSelector('.slip[open]');
    await go.click(); assert(await p.evaluate(() => window.sent.length) === 0, 'a reason is needed');
    await p.getByLabel('Something else').check(); await go.click();
    assert(await p.evaluate(() => window.sent.length) === 0, '"Something else" needs words');
    await p.locator('.slip textarea').fill('rrr & a #hash\nsecond line'); await p.keyboard.press('ArrowRight');
    await go.click();
    const url = new URL((await p.evaluate(() => window.sent))[0]);
    assert(url.origin + url.pathname === 'https://github.com/jeisey/phiti/issues/new' && url.searchParams.get('title') === `Photo report ${id}: Something else`, url.href);
    assert(url.searchParams.get('body').includes(`#/wall?p=${id}`) && url.searchParams.get('body').endsWith('rrr & a #hash\nsecond line'), url.searchParams.get('body'));
    await p.keyboard.press('r'); await p.keyboard.press('Escape'); await p.waitForSelector('.slip', { state: 'detached' });
    assert(p.url() === at && await p.locator('#piece[open]').count() === 1, 'the photo behind the slip moved or closed');
    for (let i = 1; i < 5; i++) {
      await report.click(); await p.getByRole('button', { name: 'Start another' }).click();
      await p.getByLabel('Someone can be recognized').check(); await go.click(); await p.getByRole('button', { name: 'Done' }).click();
    }
    await report.click(); await p.locator('.slip', { hasText: 'the limit' }).waitFor();
    assert(await go.count() === 0 && await p.evaluate(() => window.sent.length) === 5, 'five a day');
    await p.goBack(); await p.waitForSelector('.slip', { state: 'detached' });
  }),
  hasWriters && run('add to a tag: a filled-in GitHub issue with a source', phone, async (p) => {
    await p.addInitScript(() => { window.open = (u) => { window.sent = u; }; });
    const { writers } = JSON.parse(await fs.readFile(path.join(DATA, 'writers.json'), 'utf8')), w = writers.find((x) => !x.lore);
    await open(p, `#/wall?tag=${w.slug}`);
    await p.getByRole('button', { name: 'Report a wrong name' }).tap(); assert(await p.getByLabel('The name was misread').isChecked(), 'already chosen');
    await p.getByRole('button', { name: 'Cancel' }).tap(); await p.waitForSelector('.slip', { state: 'detached' });
    await p.getByRole('button', { name: 'Add what you know' }).tap();
    const box = await p.locator('.slip').boundingBox(); assert(box.x >= 0 && box.x + box.width <= 375 && box.y >= 0 && box.y + box.height <= 760, 'the slip fits a phone');
    await p.locator('.slip textarea').fill('It started in 2015.'); await p.locator('.slip input[type=url]').fill('https://example.com/story');
    await p.getByRole('button', { name: 'Continue to GitHub' }).tap(); await p.waitForFunction(() => window.sent);
    const q = new URL(await p.evaluate(() => window.sent)).searchParams;
    assert(q.get('title') === `Tag feedback ${w.name}: Add context or a story` && q.get('body').includes(`tag=${w.slug}`) && q.get('body').includes('https://example.com/story'), `${q}`);
  }),
  run('approach: one step from any photo, and Back returns to it', phone, async (p) => {
    await open(p); await p.locator('.wall .tile').first().tap(); await p.waitForSelector('#piece[open]'); const at = p.url();
    await p.getByRole('link', { name: 'Approach', exact: true }).tap(); await p.waitForSelector('.about');
    const seen = () => p.waitForFunction(() => { const t = document.querySelector('#approach')?.getBoundingClientRect().top; return t > 0 && t < innerHeight / 2; }, null, { timeout: 5000 });
    await seen(); assert(p.url().endsWith('#/about/approach'), p.url());
    await p.goBack(); await p.waitForSelector('#piece[open]'); assert(p.url() === at, 'back to the photo');
    await p.goto('about:blank'); await p.goto(`${URL_}#/about/approach`); await seen();
    await p.locator('#nav [data-view=about]').tap(); await p.waitForFunction(() => scrollY === 0);
  }),
  hasWriters && run('lore: told with its sources, and only where there is some', desktop, async (p) => {
    const { writers } = JSON.parse(await fs.readFile(path.join(DATA, 'writers.json'), 'utf8'));
    const told = writers.find((w) => w.lore?.meaning) || writers.find((w) => w.lore), plain = writers.find((w) => !w.lore);
    await open(p, `#/?writer=${plain.slug}`); await p.waitForSelector('.profile.writer');
    assert(await p.locator('.lore').count() === 0, `${plain.name} has no lore to show`);
    if (!told) return;
    await open(p, '#/writers'); await p.getByRole('button', { name: 'Lore', exact: true }).click();
    assert(await p.locator('.slap, .board tbody tr').count() === Math.min(60, writers.filter((w) => w.lore).length), 'the Lore list has every writer with a story');
    await p.locator(`a[href$="tag=${told.slug}"]`).first().click();
    await p.waitForSelector('.lore .story');
    assert(await p.locator('.lore .story').textContent() === told.lore.story, 'the story');
    assert(await p.locator('.lore .meaning').count() === (told.lore.meaning ? 1 : 0), 'the meaning, if there is one');
    const links = await p.locator('.lore li a').evaluateAll((els) => els.map((a) => a.href));
    assert(links.join() === told.lore.sources.map((x) => new URL(x.u).href).join(), 'every source is linked, in order');
  }),
  man.themes?.length > 0 && man.coverage?.scanned > 0 && run('styles and junk filter use the vision payload', desktop, async (p) => {
    await open(p);
    const all = await tally(p);
    await p.getByLabel('Hide junk').check();
    await p.waitForFunction((n) => document.querySelector('.tally').textContent.replace(/\D/g, '') !== String(n), all, { timeout: 5000 });
    assert(await tally(p) < all, 'hiding junk removes photos');
    await p.getByRole('button', { name: 'Style and subject' }).click();
    await p.locator('.menu .opts button').first().click();
    await p.waitForFunction(() => location.hash.includes('theme='));
    assert(await tally(p) > 0, 'a style with a count has photos');
  }),
  run('phone: wall, photo, map, trends', phone, async (p) => {
    await open(p); await p.waitForSelector('.wall .tile');
    await p.locator('.wall .tile').first().click(); await p.waitForSelector('#piece[open] .info'); await p.locator('.shut').click();
    await p.locator('#nav [data-view=trends]').click(); await p.waitForSelector('.chart');
    await p.locator('#nav [data-view=map]').click(); await p.waitForFunction(() => window.__phitiMap?.getLayer('dots'));
  }),
  run('about: four sections in order, short lines, filters out of the way', phone, async (p) => {
    await open(p); await p.locator('#nav [data-view=about]').tap(); await p.waitForSelector('.about');
    assert((await p.locator('.about h2').allTextContents()).join('|') === 'Why we made this #|How it works #|Our approach to public data #|History #', 'sections');
    for (const line of await p.locator('.how li span').allTextContents()) assert(line.split(/\s+/).length <= 10, `over ten words: ${line}`);
    assert(await p.locator('#filters').isHidden() && await p.locator('#timeline').isHidden(), 'nothing to filter here');
    assert(await p.locator('.about section:last-child .prose a').count() === 8, 'the history keeps its links');
    assert(await p.title() === 'About | phiti', 'title');
    for (const width of [320, 360, 830]) { await p.setViewportSize({ width, height: 760 }); const over = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth); assert(over <= 0, `${over}px too wide at ${width}`);
      const nav = await p.locator('#nav a').evaluateAll((els) => els.map((a) => a.getBoundingClientRect()).every((r, i, all) => r.right <= innerWidth + 1 && (!i || r.left >= all[i - 1].right - 1))); assert(nav, `menu does not fit at ${width}`); }
    await p.locator('#nav [data-view=wall]').tap(); await p.waitForSelector('.wall .tile');
    assert(await p.locator('#filters').isVisible(), 'filters are back');
  }),
  run('phone: every filter menu stays open while the keyboard comes and goes', phone, async (p) => {
    await open(p); await p.waitForSelector('.wall .tile');
    const { width, height } = phone.viewport;
    for (const label of ['Where', 'Dates', 'Tag', 'Style and subject', 'Open or closed']) {
      const chip = p.locator(`#filters [data-label="${label}"]`);
      if (!await chip.count()) continue;
      await chip.tap(); await p.waitForSelector('.menu');
      const typing = () => p.evaluate(() => document.activeElement.matches('input[type=search]'));
      assert(!await typing(), `${label}: opening the menu must not bring up the keyboard`);
      const field = p.locator('.menu input[type=search]');
      if (await field.count()) await field.tap();
      await p.setViewportSize({ width, height: height - 300 }); // what the page sees when a keyboard slides in
      await p.waitForTimeout(150);
      assert(await p.locator('.menu').count() === 1, `${label}: the keyboard closed the menu`);
      const fits = await p.waitForFunction((h) => document.querySelector('.menu')?.getBoundingClientRect().bottom <= h, height - 300, { timeout: 3000 }).catch(() => null);
      assert(fits, `${label}: the menu runs under the keyboard`); // a busy machine may need a moment to move it
      if (await field.count()) assert(await typing(), `${label}: the field lost its focus`);
      await p.setViewportSize({ width, height });
      // Chrome on Android leaves the page its size and only shrinks the part that can be seen.
      await p.evaluate((h) => { Object.defineProperty(visualViewport, 'height', { value: h, configurable: true }); visualViewport.dispatchEvent(new Event('resize')); }, height - 300);
      const seen = await p.locator('.menu').boundingBox();
      assert(seen.y + seen.height <= height - 300, `${label}: the menu runs under a keyboard laid over the page`);
      await p.evaluate(() => { delete visualViewport.height; visualViewport.dispatchEvent(new Event('resize')); });
      await p.waitForTimeout(150);
      assert(await p.locator('.menu').count() === 1, `${label}: hiding the keyboard closed the menu`);
      await chip.tap(); await p.waitForSelector('.menu', { state: 'detached' });
    }
    await p.locator('#filters [data-label=Where]').tap();
    await p.locator('.menu .opts button').first().tap();
    await p.waitForFunction(() => location.hash.includes('hood='));
    assert(await p.locator('.menu').count() === 0, 'choosing closes the menu');
  }),
].filter(Boolean));
await browser.close();
server.close();
console.log(failed ? `${failed} failed` : 'all passed');
process.exit(failed ? 1 : 0);
