// Browser smoke test for the static site. Serves the repo, stubs every outside request (photos,
// map tiles) and walks the main flows on desktop and phone sizes.
//   node tests/site/smoke.mjs [path/to/site-data]
import { createRequire } from 'node:module';
import http from 'node:http';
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
async function run(name, opts, fn) {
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
    await addr.dispatchEvent('pointerdown');
    await p.waitForSelector('.profile.wallp .life :is(.dot, .col)');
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
  hasWriters && run('writers: ranking, profile, filtered ranking', desktop, async (p) => {
    await open(p, '#/writers');
    await p.locator('.podium a.sticker').first().click();
    await p.waitForSelector('.profile.writer .meters');
    assert(await tally(p) > 0, 'a ranked writer has photos');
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
].filter(Boolean));
await browser.close();
server.close();
console.log(failed ? `${failed} failed` : 'all passed');
process.exit(failed ? 1 : 0);
