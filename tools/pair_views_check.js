// SPDX-License-Identifier: AGPL-3.0-or-later
// End-to-end, the PC's pairing views (Part D): setup's Pair step (/setup#pair) and the app's Pair page
// (/app, view=pair) open side by side in headless Chromium.
//  1. both show the same link and code (opening one doesn't cancel the other's QR)
//  2. "New link" in the app: setup moves to the new code by itself
//  3. the app leaves its Pair page: the offer stays live for setup; setup's page closes: the offer ends at once
//  4. the app's window is closed to the tray (desktop/ calls window.statspadHide) or hidden: the offer ends at once;
//     shown again, the page shows a live code again
// A temp data folder, the keychain off, its own port (18796), a stand-in tray app for the owner token. Headless only;
// the user's own Statspad (8790) and iPad Control Deck v2 (8765) are never asked.
// Usage (from the repo): NODE_PATH=<folder with playwright-core> node tools/pair_views_check.js [python]
const { chromium } = require('playwright-core');
const fs = require('fs'), os = require('os'), path = require('path'), cp = require('child_process');
const http = require('http'), crypto = require('crypto');

const REPO = path.join(__dirname, '..');
const PY = process.argv[2] || path.join(REPO, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const PORT = 18796, BASE = 'http://127.0.0.1:' + PORT;
const LINK_TOKEN = crypto.randomBytes(32).toString('hex');
let failed = 0, srv = null, link = null, data = null;
function check(ok, what) { console.log((ok ? 'PASS ' : 'FAIL ') + what); if (!ok) { failed++; } }
const sleep = ms => new Promise(r => setTimeout(r, ms));

function startLink() {   // the stand-in tray app: answers /hello, remembers the owner token
  return new Promise((res, rej) => {
    const got = { hello: null };
    const s = http.createServer((req, resp) => {
      let body = '';
      req.on('data', d => { body += d; });
      req.on('end', () => {
        const ok = req.headers['x-statspad-shell'] === LINK_TOKEN;
        if (ok && req.method === 'POST' && req.url === '/hello') { try { got.hello = JSON.parse(body); } catch (e) {} }
        resp.writeHead(ok ? 200 : 401, { 'Content-Type': 'application/json' });
        resp.end(JSON.stringify(ok ? { ok: true } : { error: 'bad_token' }));
      });
    });
    s.on('error', rej);
    s.listen(0, '127.0.0.1', () => { s.got = got; res(s); });
  });
}
function startServer() {
  const env = Object.assign({}, process.env, { STATSPAD_DATA: data, STATSPAD_FAKE_PC: '1', STATSPAD_NO_BROWSER: '1',
    STATSPAD_KEYRING: 'off', STATSPAD_PORT: String(PORT), PYTHONUNBUFFERED: '1', PYTHONIOENCODING: 'utf-8',
    STATSPAD_SHELL_URL: 'http://127.0.0.1:' + link.address().port, STATSPAD_SHELL_TOKEN: LINK_TOKEN });
  delete env.DECK_PORT; delete env.STATSPAD_CONFIG;
  return new Promise((res, rej) => {
    const p = cp.spawn(PY, ['-m', 'statspad', 'run'], { cwd: REPO, env, windowsHide: true });
    let out = '';
    const tm = setTimeout(() => rej(new Error('server did not start:\n' + out)), 40000);
    function on(d) {
      out += d.toString();
      if (/Statspad on port (\d+)/.test(out)) { clearTimeout(tm); setTimeout(() => res(p), 800); }
    }
    p.stdout.on('data', on); p.stderr.on('data', on);
    p.on('exit', c => { clearTimeout(tm); rej(new Error('server exited ' + c + ':\n' + out)); });
  });
}
function kill(p) {
  if (!p || p.exitCode !== null) { return; }
  p.removeAllListeners('exit');
  if (process.platform === 'win32') { cp.spawnSync('taskkill', ['/PID', String(p.pid), '/T', '/F'], { windowsHide: true }); }
  else { p.kill(); }
}
async function live(adm) {
  const r = await fetch(BASE + '/pc/api/pair/pending', { headers: adm });
  return (await r.json()).live;
}
async function until(fn, ms) {
  for (let t = 0; t < ms; t += 200) { if (await fn()) { return true; } await sleep(200); }
  return false;
}
async function newPage(browser) {
  const ctx = await browser.newContext({ viewport: { width: 1100, height: 900 } });
  await ctx.route('**/*', r => {
    const u = new URL(r.request().url()), p = +u.port || 80;
    if (p === 8765 || (p >= 8790 && p <= 8799) || /\.local$/i.test(u.hostname)) { return r.abort(); }
    return r.continue();
  });
  const page = await ctx.newPage();
  page.errs = [];
  page.on('pageerror', e => page.errs.push(e.message));
  return page;
}
const code = (page, id) => page.evaluate(i => { const e = document.getElementById(i); return e ? (e.textContent || '').replace(/\D/g, '') : ''; }, id);
const setupCode = page => code(page, 'code');
const appCode = page => code(page, 'pr-code');
const six = s => /^\d{6}$/.test(s);

(async () => {
  data = fs.mkdtempSync(path.join(os.tmpdir(), 'statspad-views-'));
  link = await startLink();
  srv = await startServer();
  const adm = { 'X-Statspad-Admin': JSON.parse(fs.readFileSync(path.join(data, '.secrets.json'), 'utf8')).admin };
  for (let i = 0; i < 50 && !link.got.hello; i++) { await sleep(200); }
  const owner = link.got.hello && link.got.hello.owner;
  check(/^[0-9a-f]{64}$/.test(owner || ''), 'the tray hello carries the owner token');
  const browser = await chromium.launch({ headless: true });       // headless only: never a window on the screen

  // 1. one offer in both views
  const setup = await newPage(browser);
  await setup.goto(BASE + '/setup#pair');
  await until(async () => six(await setupCode(setup)), 15000);
  const app = await newPage(browser);
  await app.goto(BASE + '/app#owner=' + owner + '&view=pair');
  await until(async () => six(await appCode(app)), 15000);
  const c1 = await setupCode(setup), a1 = await appCode(app);
  check(six(c1) && a1 === c1, 'setup and the app show the same code (' + c1 + ' / ' + a1 + ')');
  await sleep(3000);
  check(await setupCode(setup) === c1 && await appCode(app) === c1, 'and keep it: neither cancels the other');

  // 2. "New link" in the app: setup follows
  await app.click('#pr-new');
  await until(async () => six(await appCode(app)) && await appCode(app) !== c1, 8000);
  const a2 = await appCode(app);
  check(six(a2) && a2 !== c1, 'New link in the app makes a new code (' + a2 + ')');
  check(await until(async () => await setupCode(setup) === a2, 8000), 'setup moves to the new code by itself (' + await setupCode(setup) + ')');

  // 3. the app leaves its Pair page with one poll still in flight (held here, let go after its stop):
  //    setup still shows a live offer; setup closes: it ends at once, the late poll didn't rejoin the app
  let held = null;
  await app.route('**/setup/api/pair/pending*', r => { if (!held) { held = r; } else { r.continue(); } });
  check(await until(async () => held !== null, 8000), 'an app poll is held in flight');
  await app.evaluate(() => { location.hash = 'about'; });
  await sleep(1500);                                               // its stop has reached the server
  await held.continue();
  await sleep(500);
  await app.unroute('**/setup/api/pair/pending*');
  await sleep(1000);
  check(await live(adm) === true && await setupCode(setup) === a2, 'the app left its Pair page: setup\'s code still works');
  const t0 = Date.now();
  await setup.close();
  check(await until(async () => (await live(adm)) === false, 5000), 'setup closed: the offer ended at once (' + ((Date.now() - t0) / 1000).toFixed(1) + ' s, not 30 s)');

  // 4. the app window closed to the tray, then hidden by the system: each ends the offer at once
  await app.evaluate(() => { location.hash = 'pair'; });
  check(await until(async () => six(await appCode(app)) && (await live(adm)) === true, 8000), 'the app\'s Pair page again: a live code');
  await app.evaluate(() => window.statspadHide());
  check(await until(async () => (await live(adm)) === false, 5000), 'closed to the tray: the offer ended at once');
  await app.evaluate(() => { location.hash = 'about'; });
  await sleep(300);
  await app.evaluate(() => { location.hash = 'pair'; });
  check(await until(async () => (await live(adm)) === true, 8000), 'opened again: a live code');
  await app.evaluate(() => {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  check(await until(async () => (await live(adm)) === false, 5000), 'the window hidden: the offer ended at once');
  await app.evaluate(() => {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  check(await until(async () => (await live(adm)) === true && six(await appCode(app)), 8000), 'shown again: the Pair page shows a live code');

  const errs = [].concat(setup.errs, app.errs);
  check(errs.length === 0, 'no page errors ' + JSON.stringify(errs));
  await browser.close();
})().catch(e => { console.error(e); failed++; }).finally(async () => {
  kill(srv);
  if (link) { link.close(); }
  await sleep(800);
  for (let i = 0; i < 20 && data; i++) { try { fs.rmSync(data, { recursive: true, force: true }); break; } catch (e) { await sleep(250); } }
  console.log(failed ? 'pair views check: ' + failed + ' FAILED' : 'pair views check: all passed');
  process.exit(failed ? 1 : 0);
});
