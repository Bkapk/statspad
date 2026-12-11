// SPDX-License-Identifier: AGPL-3.0-or-later
// End-to-end: pairing by the PC's one-time link (/p#t=...) on a phone-size screen, in headless Chromium.
//  1. first run (setup not done): the link pairs the owner only after the PC's Approve, with check digits
//  2. after setup, ask-first off: the link pairs in one tap (View and Media only), the PC lists it under "joined",
//     the token leaves the address bar, and the screen remembers the PC's .local name and addresses
//  3. the same link again: a fresh screen is told it was already used (and to check Screens); the paired one just
//     connects; a forged token doesn't burn the real one
//  4. Undo on the PC: the screen is disconnected at once
//  5. ask-first on: the link waits for Approve, then connects
//  6. two pairing views share one link; when the last one closes, the link stops working at once
// Runs tools/link_pair_server.py (statspad run with the "not from this PC" guard off, as the browser is on this PC),
// a temp data folder, the keychain off, its own port (18797). Requests to 8765 / 8790-8799 / *.local are cut off in
// the browser, so the user's own Statspad and iPad Control Deck v2 are never asked. Headless only.
// Usage (from the repo): NODE_PATH=<folder with playwright-core> node tools/link_pair_check.js [python]
//   SHOTS=<folder>: also save phone-size screenshots
const { chromium } = require('playwright-core');
const fs = require('fs'), os = require('os'), path = require('path'), cp = require('child_process');

const REPO = path.join(__dirname, '..');
const PY = process.argv[2] || path.join(REPO, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const PORT = 18797, BASE = 'http://127.0.0.1:' + PORT;
const PHONE = { viewport: { width: 390, height: 844 }, deviceScaleFactor: 3, isMobile: true, hasTouch: true };
let failed = 0, srv = null, data = null;
function check(ok, what) { console.log((ok ? 'PASS ' : 'FAIL ') + what); if (!ok) { failed++; } }
const sleep = ms => new Promise(r => setTimeout(r, ms));

function startServer() {
  const env = Object.assign({}, process.env, { STATSPAD_DATA: data, STATSPAD_FAKE_PC: '1', STATSPAD_NO_BROWSER: '1',
    STATSPAD_KEYRING: 'off', STATSPAD_PORT: String(PORT), PYTHONUNBUFFERED: '1', PYTHONIOENCODING: 'utf-8' });
  delete env.DECK_PORT; delete env.STATSPAD_CONFIG; delete env.STATSPAD_SHELL_URL; delete env.STATSPAD_SHELL_TOKEN;
  return new Promise((res, rej) => {
    const p = cp.spawn(PY, [path.join(REPO, 'tools', 'link_pair_server.py')], { cwd: REPO, env, windowsHide: true });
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
async function api(method, p, body, extra) {
  const r = await fetch(BASE + p, { method, body: body ? JSON.stringify(body) : undefined,
    headers: Object.assign({ 'Content-Type': 'application/json' }, extra || {}) });
  return r.json();
}
// the PC's link, pointed at this test server (same fragment: token, addresses, .local name, PC id)
const local = link => BASE + '/p' + link.slice(link.indexOf('#'));
async function phone(browser, name) {
  const ctx = await browser.newContext(PHONE);
  await ctx.route('**/*', r => {
    const u = new URL(r.request().url()), p = +u.port || 80;
    if (p === 8765 || (p >= 8790 && p <= 8799) || /\.local$/i.test(u.hostname)) { return r.abort(); }
    return r.continue();
  });
  await ctx.addInitScript(n => { try { if (!localStorage.getItem('deck.name')) { localStorage.setItem('deck.name', n); } } catch (e) {} }, name);
  const page = await ctx.newPage();
  page.errs = [];
  page.on('pageerror', e => page.errs.push(e.message));
  return page;
}
const status = page => page.evaluate(() => document.getElementById('status').textContent);
const connected = page => page.waitForFunction(() => document.getElementById('status').textContent === 'Connected', null, { timeout: 20000 })
  .then(() => true, () => false);
async function shot(page, name) { if (process.env.SHOTS) { await page.screenshot({ path: path.join(process.env.SHOTS, name) }); } }
// open a link as a fresh load: a new #fragment on the same /p is only a same-page jump, which a scanned QR never is
async function open(page, url) { await page.goto('about:blank'); await page.goto(url); }
async function approve(adm, name, setup) {
  for (let i = 0; i < 40; i++) {
    const q = ((await api('GET', '/pc/api/pair/pending', null, adm)).pending || []).find(x => x.name === name);
    if (q && setup) {                                 // the setup page's Approve: the first-run owner gets everything
      return { q, r: await api('POST', '/setup/api/pair/approve', { id: q.id }, { 'X-Statspad-Setup': '1' }) };
    }
    if (q) { return { q, r: await api('POST', '/pc/api/pair/decide', { id: q.id, approve: true }, adm) }; }
    await sleep(250);
  }
  return null;
}

(async () => {
  data = fs.mkdtempSync(path.join(os.tmpdir(), 'statspad-link-'));
  srv = await startServer();
  const adm = { 'X-Statspad-Admin': JSON.parse(fs.readFileSync(path.join(data, '.secrets.json'), 'utf8')).admin };
  const browser = await chromium.launch({ headless: true });       // headless only: never a window on the screen

  // 1. first run: the owner needs the PC's click, even by link
  let s = await api('POST', '/pc/api/pair/start', null, adm);
  check(s.first === true && /\/p#t=[A-Za-z0-9_-]{22}&/.test(s.link), 'first run: a one-time link, and the PC says the owner needs a click');
  const owner = await phone(browser, 'Owner Phone');
  await open(owner, local(s.link));
  await owner.waitForFunction(() => /Check number\s*\d{4}/.test(document.getElementById('pmsg').textContent), null, { timeout: 10000 }).catch(() => {});
  const ownerMsg = await owner.evaluate(() => document.getElementById('pmsg').textContent);
  const ownerCheck = (/Check number\s*(\d{4})/.exec(ownerMsg) || [])[1];
  await shot(owner, 'link-first-run-waits-390x844.png');
  const a1 = await approve(adm, 'Owner Phone', true);
  check(!!ownerCheck && a1 && a1.q.check === ownerCheck, 'first run: the phone waits for Approve and shows the same check digits as the PC (' + ownerCheck + ')');
  check(a1 && a1.r.screen && a1.r.screen.perms.indexOf('admin') >= 0, 'first run: approved as the owner (every permission)');
  check(await connected(owner), 'first run: the owner phone connects');
  check((await owner.evaluate(() => location.href)).indexOf('#') < 0, 'the token left the address bar');
  const od = await owner.evaluate(() => JSON.parse(localStorage.getItem('deck.dev') || '{}'));
  check(/\.local$/.test(od.host || ''), 'after an approved link the phone keeps the .local name (' + od.host + ')');
  await api('POST', '/setup/api/finish', {}, Object.assign({ 'X-Statspad-Setup': '1' }, adm));

  // 2. one tap: no click, View and Media only
  s = await api('POST', '/pc/api/pair/start', null, adm);
  check(s.first === false && s.ask_first === false, 'after setup: ask-first off, no owner click');
  const p1 = await phone(browser, 'Kitchen Phone');
  const t0 = Date.now();
  await open(p1, local(s.link));
  const ok1 = await connected(p1);
  check(ok1, 'one tap: the phone is paired and connected in ' + ((Date.now() - t0) / 1000).toFixed(1) + ' s, nothing typed or clicked');
  await shot(p1, 'link-paired-connected-390x844.png');
  const pend = await api('GET', '/pc/api/pair/pending', null, adm);
  const j = (pend.joined || [])[0] || {};
  check(j.name === 'Kitchen Phone' && /^\d+\.\d+\.\d+\.\d+$/.test(j.ip || '') && j.at > 0, 'the PC lists it: "' + j.name + ' paired · ' + j.ip + '"');
  check(pend.live === false, 'the link and its code are used up (the PC shows a fresh pair)');
  const scr = (await api('GET', '/pc/api/screens', null, adm)).screens.find(x => x.id === j.id) || {};
  check(JSON.stringify(scr.perms) === '["view","media"]', 'one tap gets View and Media only (' + JSON.stringify(scr.perms) + ')');
  const d1 = await p1.evaluate(() => ({ dev: JSON.parse(localStorage.getItem('deck.dev') || '{}'), url: location.href, sheet: document.getElementById('sheet').className }));
  check(d1.url.indexOf('#') < 0 && d1.url.indexOf('/p') > 0, 'the token left the address bar (' + d1.url + ')');
  check(/\.local$/.test(d1.dev.host || '') && /^[0-9a-f]{16}$/.test(d1.dev.id || ''), 'the phone remembers the PC (' + d1.dev.host + ', ' + JSON.stringify(d1.dev.ips) + ')');
  check(d1.sheet.indexOf('pair') < 0, 'no pairing sheet left');

  // 3. the same link again
  const p2 = await phone(browser, 'Second Phone');
  await open(p2, local(s.link));
  await p2.waitForFunction(() => /already used/.test(document.getElementById('pmsg').textContent), null, { timeout: 10000 }).catch(() => {});
  const m2 = await p2.evaluate(() => document.getElementById('pmsg').textContent);
  check(/already used/.test(m2) && /Screens/.test(m2), 'used link, new phone: "already used … check Screens"');
  await shot(p2, 'link-already-used-390x844.png');
  await open(p1, local(s.link));
  check(await connected(p1), 'used link, the phone it paired: it just connects');
  s = await api('POST', '/pc/api/pair/start', null, adm);
  const forged = local(s.link).replace(/#t=([A-Za-z0-9_-])/, (m, c) => '#t=' + (c === 'A' ? 'B' : 'A'));
  await open(p2, forged);
  await p2.waitForFunction(() => /already used/.test(document.getElementById('pmsg').textContent), null, { timeout: 10000 }).catch(() => {});
  check(/already used/.test(await p2.evaluate(() => document.getElementById('pmsg').textContent)), 'a forged token is refused');
  await open(p2, local(s.link));
  check(await connected(p2), 'the real token still works after a forged try (not burned)');

  // 4. Undo
  const j2 = ((await api('GET', '/pc/api/pair/pending', null, adm)).joined || []).find(x => x.name === 'Second Phone');
  await api('POST', '/pc/api/pair/dismiss', { id: j2.id, undo: true }, adm);
  await p2.waitForFunction(() => document.getElementById('status').textContent !== 'Connected', null, { timeout: 10000 }).catch(() => {});
  check((await status(p2)) !== 'Connected', 'Undo: the phone is disconnected at once ("' + (await status(p2)) + '")');
  check(!(await api('GET', '/pc/api/screens', null, adm)).screens.some(x => x.id === j2.id), 'Undo: the screen is gone from the PC');

  // 5. ask-first on
  await api('POST', '/pc/api/pair/ask', { on: true }, adm);
  s = await api('POST', '/pc/api/pair/start', null, adm);
  check(s.ask_first === true, 'ask-first is on');
  const p3 = await phone(browser, 'Guest Phone');
  await open(p3, local(s.link));
  await p3.waitForFunction(() => /Check number\s*\d{4}/.test(document.getElementById('pmsg').textContent), null, { timeout: 10000 }).catch(() => {});
  check((await status(p3)) !== 'Connected', 'ask-first: the phone waits');
  const a3 = await approve(adm, 'Guest Phone');
  check(!!a3, 'ask-first: the PC got the request');
  check(await connected(p3), 'ask-first: approved, the phone connects');
  await api('POST', '/pc/api/pair/ask', { on: false }, adm);

  // 6. two pairing views show one offer; closing the last one ends it at once
  const va = await api('POST', '/pc/api/pair/start', { view: 'e2e-a', fresh: false }, adm);
  const vb = await api('POST', '/pc/api/pair/start', { view: 'e2e-b', fresh: false }, adm);
  check(va.link === vb.link && va.code === vb.code && va.offer === vb.offer, 'a second pairing view shows the same link and code');
  await api('POST', '/pc/api/pair/stop', { view: 'e2e-a' }, adm);
  check((await api('GET', '/pc/api/pair/pending?view=e2e-b&offer=' + vb.offer, null, adm)).offer === vb.offer, 'one view closed: the other still shows a live link');
  await api('POST', '/pc/api/pair/stop', { view: 'e2e-b' }, adm);
  const p4 = await phone(browser, 'Late Phone');
  await open(p4, local(vb.link));
  await p4.waitForFunction(() => /already used/.test(document.getElementById('pmsg').textContent), null, { timeout: 10000 }).catch(() => {});
  check(/already used/.test(await p4.evaluate(() => document.getElementById('pmsg').textContent)), 'the last view closed: its link no longer pairs');

  const errs = [].concat(owner.errs, p1.errs, p2.errs, p3.errs, p4.errs);
  check(errs.length === 0, 'no page errors ' + JSON.stringify(errs));
  await browser.close();
})().catch(e => { console.error(e); failed++; }).finally(async () => {
  kill(srv);
  await sleep(800);
  for (let i = 0; i < 20 && data; i++) { try { fs.rmSync(data, { recursive: true, force: true }); break; } catch (e) { await sleep(250); } }
  console.log(failed ? 'link pairing check: ' + failed + ' FAILED' : 'link pairing check: all passed');
  process.exit(failed ? 1 : 0);
});
