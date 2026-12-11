// SPDX-License-Identifier: AGPL-3.0-or-later
// End-to-end: on this PC, setup's Finish leads to the app page (/app), never to a code prompt, by both routes, and
// the app window's owner token signs the page in. In headless Chromium only (never a window on the screen):
//  1. a stand-in tray link (a loopback listener with its own token, like desktop/src-tauri/src/link.rs) starts
//     Statspad and receives its hello with the owner token
//  2. setup on this PC, Done: "Open Statspad" lands on /app signed in: the Overview, no pairing sheet, no code box
//  3. "Open in browser instead": the one-time link Statspad hands out signs a fresh browser (no cookies) in at /app
//  4. the window's route: /app#owner=<token> in a fresh browser signs in and takes the token out of the address
//  5. /app with no token and no session: "signed out", still no code prompt
// And no route sets a cookie for this PC's session (browsers send 127.0.0.1's cookies to every port, where
// another Windows account may listen); a stand-in listener on another loopback port gets nothing it can replay; the
// session token leaves the address bar; a request without the X-Statspad-Session header is 401. I9: /app's CSP.
// A temp data folder, the keychain off, its own port (18786); only processes and listeners this script started are
// stopped. 8765 is never bound or asked (iPad Control Deck v2 may run on this PC).
// Usage (from the repo): NODE_PATH=<folder with playwright-core> node tools/app_finish_check.js [python]
// Exit code 0 when every check passed.
const { chromium } = require('playwright-core');
const http = require('http'), fs = require('fs'), os = require('os'), path = require('path'), cp = require('child_process');
const crypto = require('crypto');

const REPO = path.join(__dirname, '..');
const PY = process.argv[2] || path.join(REPO, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const PORT = 18786;
const DATA = fs.mkdtempSync(path.join(os.tmpdir(), 'statspad-appfinish-'));
const LINK_TOKEN = crypto.randomBytes(32).toString('hex');
const BASE = 'http://127.0.0.1:' + PORT;

let failed = 0, server = null, link = null, browser = null;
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
  const env = Object.assign({}, process.env, { STATSPAD_DATA: DATA, STATSPAD_FAKE_PC: '1', STATSPAD_NO_BROWSER: '1',
    STATSPAD_KEYRING: 'off', STATSPAD_PORT: String(PORT), PYTHONUNBUFFERED: '1', PYTHONIOENCODING: 'utf-8',
    STATSPAD_SHELL_URL: 'http://127.0.0.1:' + link.address().port, STATSPAD_SHELL_TOKEN: LINK_TOKEN });
  delete env.DECK_PORT; delete env.STATSPAD_CONFIG;
  return new Promise((res, rej) => {
    const p = cp.spawn(PY, ['-m', 'statspad', 'run'], { cwd: REPO, env, windowsHide: true });
    server = p;
    let out = '';
    const tm = setTimeout(() => rej(new Error('server did not start:\n' + out)), 40000);
    function on(d) {
      out += d.toString();
      if (/Statspad on port (\d+)/.test(out)) { clearTimeout(tm); res(p); }
    }
    p.stdout.on('data', on); p.stderr.on('data', on);
    p.on('exit', c => { clearTimeout(tm); rej(new Error('server exited ' + c + ':\n' + out)); });
  });
}
function kill(p) {   // this script's own server and its children only (a venv python.exe starts the real one)
  if (!p || p.exitCode !== null) { return; }
  p.removeAllListeners('exit');
  if (process.platform === 'win32') { cp.spawnSync('taskkill', ['/PID', String(p.pid), '/T', '/F'], { windowsHide: true }); }
  else { p.kill(); }
}
async function fresh() {
  const ctx = await browser.newContext({ viewport: { width: 960, height: 640 } });
  const page = await ctx.newPage();
  page.errs = [];
  page.on('pageerror', e => page.errs.push(e.message));
  // anything the page's Content-Security-Policy blocks shows as a console error: count it as a page error
  page.on('console', m => { if (m.type() === 'error' && /Content Security Policy/i.test(m.text())) page.errs.push(m.text()); });
  return page;
}
// the browser's cookies for 127.0.0.1: what it would also send to any other port there
async function spCookies(page) {
  return (await page.context().cookies(BASE)).filter(c => /^sp_/.test(c.name)).map(c => c.name);
}
// a request from the page with or without its session header (sessionStorage), cookies as the browser has them
function apiFrom(page, url, withHeader) {
  return page.evaluate(([u, h]) => new Promise(res => {
    const x = new XMLHttpRequest();
    x.open('GET', u, true);
    let s = null;
    try { s = sessionStorage.getItem('statspad.session'); } catch (e) {}
    if (h && s) x.setRequestHeader('X-Statspad-Session', s);
    x.onload = () => res(x.status);
    x.onerror = () => res(0);
    x.send();
  }), [url, withHeader]);
}
// the attack: another listener on another loopback port, which the browser visits; returns the Cookie header it got
function otherPort() {
  return new Promise((res, rej) => {
    const s = http.createServer((req, resp) => {
      s.got.push(req.headers.cookie || '');
      resp.writeHead(200, { 'Content-Type': 'text/html' });
      resp.end('<p>another port</p>');
    });
    s.got = [];
    s.on('error', rej);
    s.listen(0, '127.0.0.1', () => res(s));
  });
}
function replay(cookie, p) {   // a plain HTTP client on this PC replays what the other port got
  return new Promise(res => {
    const r = http.get({ host: '127.0.0.1', port: PORT, path: p, headers: { Cookie: cookie, Host: '127.0.0.1:' + PORT } },
      resp => { let b = ''; resp.on('data', d => { b += d; }); resp.on('end', () => res({ status: resp.statusCode, body: b })); });
    r.on('error', () => res({ status: 0, body: '' }));
  });
}
// what a person sees: which page, signed in or not, and whether anything asks for a code
function look(page) {
  return page.evaluate(() => {
    const vis = id => { const e = document.getElementById(id); return !!e && !e.hidden && e.offsetHeight > 0; };
    const inputs = Array.prototype.slice.call(document.querySelectorAll('input')).filter(i => i.offsetHeight > 0);
    return { path: location.pathname, hash: location.hash, overview: vis('p-overview'), signedout: vis('p-signedout'),
      app: !!document.querySelector('.app-shell'), sheet: !!document.getElementById('sheet'),
      codeBox: inputs.some(i => /code/i.test((i.id || '') + (i.name || '') + (i.placeholder || '') +
        (i.getAttribute('aria-label') || ''))),
      port: (document.getElementById('o-port') || {}).textContent || '' };
  });
}
async function signedIn(page) {
  await page.waitForFunction(() => {
    const o = document.getElementById('p-overview'), s = document.getElementById('p-signedout');
    return location.pathname === '/app' && ((o && !o.hidden) || (s && !s.hidden));
  }, null, { timeout: 15000 });
  await sleep(600);   // the overview's first answer
  return look(page);
}
function noPrompt(v, what) {
  check(v.path === '/app' && v.app, what + ': on the app page (' + v.path + v.hash + ')');
  check(!v.sheet && !v.codeBox, what + ': no pairing sheet and no code box');
}

(async () => {
  console.log('data folder', DATA);
  link = await startLink();
  await startServer();
  for (let i = 0; i < 100 && !link.got.hello; i++) { await sleep(100); }
  const hello = link.got.hello || {};
  check(hello.port === PORT, 'the tray link got the hello for port ' + PORT + ' (' + JSON.stringify(hello.port) + ')');
  check(/^[0-9a-f]{64}$/.test(hello.owner || ''), 'the hello carries a 64-hex owner token');
  browser = await chromium.launch({ headless: true });   // headless only: never a window on the screen

  // 2. setup on this PC, Done, "Open Statspad"
  const p1 = await fresh();
  let finish = null;
  await p1.route('**/setup/api/finish', async route => {   // read Finish's answer on its way to the page
    const r = await route.fetch();
    try { finish = await r.json(); } catch (e) { finish = { unreadable: true }; }
    await route.fulfill({ response: r });
  });
  await p1.goto(BASE + '/setup#done');
  await p1.waitForFunction(() => { const b = document.getElementById('opendash'); return b && b.offsetHeight > 0; },
    null, { timeout: 15000 });
  const labels = await p1.evaluate(() => ({ main: document.getElementById('opendash').textContent,
    alt: document.getElementById('openbrowser').hidden ? null : document.getElementById('openbrowser').textContent }));
  check(labels.main === 'Open Statspad' && labels.alt === 'Open in browser instead',
    'Done on this PC: "Open Statspad", then "Open in browser instead" (' + JSON.stringify(labels) + ')');
  await p1.click('#opendash');
  await p1.waitForURL(u => new URL(u).pathname === '/app', { timeout: 15000 });
  const v1 = await signedIn(p1);
  check(!!finish && /^\/app\/open\?t=/.test(finish.app_url || ''), 'Finish answered an app_url (' + (finish && finish.app_url) + ')');
  noPrompt(v1, 'Open Statspad');
  check(v1.overview && !v1.signedout, 'Open Statspad: signed in, the Overview shows');
  check(!/s=/.test(v1.hash), 'Open Statspad: the session token left the address (' + p1.url() + ')');
  const ov = await apiFrom(p1, '/app/api/overview', true);
  check(ov === 200, 'Open Statspad: the session (header) reads /app/api/overview (' + ov + ')');
  const ov0 = await apiFrom(p1, '/app/api/overview', false);
  check(ov0 === 401, 'M1: the same browser without the header gets 401 (' + ov0 + ')');
  const jar = await spCookies(p1);
  check(jar.length === 0, 'M1: no Statspad cookie for this PC in the browser (' + jar + ')');
  const pr = await p1.request.get(BASE + '/app');
  const csp = pr.headers()['content-security-policy'] || '';
  check(/default-src 'none'/.test(csp) && /script-src 'sha256-/.test(csp) && !/unsafe/.test(csp),
    'I9: /app has a strict CSP (' + csp.slice(0, 60) + '...)');

  // the Overview's Copy puts the screens' address on the clipboard, both ways, and leaves About alone
  await p1.context().grantPermissions(['clipboard-read', 'clipboard-write'], { origin: BASE });
  const lan = await p1.evaluate(() => document.getElementById('ov-url').textContent);
  for (const way of ['clipboard', 'fallback']) {
    await p1.evaluate(async w => {
      await navigator.clipboard.writeText('BEFORE');
      if (w === 'fallback') { navigator.clipboard.writeText = () => Promise.reject(new Error('denied')); }
    }, way);
    await p1.click('#ov-copy');
    await p1.waitForFunction(() => document.getElementById('ov-copy').textContent !== 'Copy', null, { timeout: 5000 });
    const got = await p1.evaluate(async () => ({ clip: await navigator.clipboard.readText(),
      label: document.getElementById('ov-copy').textContent, diag: document.getElementById('ab-diag').value }));
    check(!!lan && got.clip === lan && got.label === 'Copied' && got.diag === '',
      'Overview Copy (' + way + '): the clipboard holds the address, About untouched (' + JSON.stringify(got) + ')');
  }
  await p1.reload();   // the stand-in writeText goes; the session stays (sessionStorage)
  await signedIn(p1);

  // M1, the attack: a listener on another loopback port gets what the browser sends there, and replays it
  const evil = await otherPort();
  const pe = await p1.context().newPage();
  await pe.goto('http://127.0.0.1:' + evil.address().port + '/');
  await pe.close();
  const got = evil.got.join('; ');
  check(!/sp_(app|setup)=/.test(got), 'M1: another port on 127.0.0.1 gets no Statspad session cookie (' + JSON.stringify(got) + ')');
  const ra = await replay(got, '/app/api/overview');
  const rs = await replay(got, '/setup/api/state');
  check(ra.status === 401 && !/"session"/.test(rs.body), 'M1: replaying what it got opens nothing (' + ra.status + ')');
  evil.close();

  // 3. "Open in browser instead": the link it hands out signs in a browser that has no cookies
  await p1.goto(BASE + '/setup#done');
  await p1.waitForFunction(() => { const b = document.getElementById('openbrowser'); return b && b.offsetHeight > 0; },
    null, { timeout: 15000 });
  finish = null;
  let wentTo = null;   // with no browser to open, setup goes to the link itself; held here so a fresh browser uses it
  await p1.route('**/app/open?*', route => { wentTo = route.request().url(); return route.abort(); });
  await p1.click('#openbrowser');
  for (let i = 0; i < 50 && !(finish && wentTo); i++) { await sleep(100); }
  const br = (finish && finish.browser) || {};
  check(br.opened === false && /^http:\/\/127\.0\.0\.1:\d+\/app\/open\?t=/.test(br.url || ''),
    'Open in browser instead: no browser here (STATSPAD_NO_BROWSER), so it hands the link (' + br.url + ')');
  check(wentTo === br.url, 'and the setup page goes there itself');
  const p2 = await fresh();
  await p2.goto(br.url);
  const v2 = await signedIn(p2);
  noPrompt(v2, 'Open in browser instead');
  check(v2.overview && !v2.signedout, 'Open in browser instead: a fresh browser is signed in by the link alone');
  check(p2.url() === BASE + '/app', 'Open in browser instead: the session token left the address (' + p2.url() + ')');
  check((await spCookies(p2)).length === 0, 'Open in browser instead: no cookie (M1)');
  const p2b = await fresh();
  const again = await p2b.goto(br.url);
  const said = await p2b.evaluate(() => document.body.innerText);
  check(again.status() === 403 && /already used/.test(said) && !/code/i.test(said),
    'the link works once: a second use is a 403 that says so (no code prompt)');

  // 4. the app window's route
  const p3 = await fresh();
  await p3.goto(BASE + '/app#owner=' + hello.owner);
  const v3 = await signedIn(p3);
  noPrompt(v3, 'the window (/app#owner=...)');
  check(v3.overview && !v3.signedout, 'the window: the owner token signs it in');
  check(p3.url() === BASE + '/app', 'the window: the token left the address (' + p3.url() + ')');
  const p3b = await fresh();
  await p3b.goto(BASE + '/app#owner=' + hello.owner + '&view=pair');
  await p3b.waitForFunction(() => { const e = document.getElementById('p-pair'); return e && !e.hidden; }, null, { timeout: 15000 });
  check(p3b.url() === BASE + '/app#pair', 'the tray\'s "Show pairing QR": the window opens on Pair (' + p3b.url() + ')');
  const wrong = await fresh();
  await wrong.goto(BASE + '/app#owner=' + 'f'.repeat(64));
  const vw = await signedIn(wrong);
  check(vw.signedout && !vw.overview && !vw.sheet, 'a wrong owner token: signed out, no code prompt');

  // 5. nothing at all
  const p4 = await fresh();
  await p4.goto(BASE + '/app');
  const v4 = await signedIn(p4);
  check(v4.signedout && !v4.sheet && !v4.codeBox, 'no token, no session: signed out, still no code prompt');

  // setup's Continue before the state has loaded does nothing (it threw), then works
  const p5 = await fresh();
  let release = null;
  const held = new Promise(r => { release = r; });
  // the state is held, then answered 404, so the page falls back to its demo stand-in (same code, no session needed)
  await p5.route('**/setup/api/state', async route => { await held; await route.fulfill({ status: 404, body: '{}' }); });
  await p5.goto(BASE + '/setup');
  const early = await p5.evaluate(() => document.getElementById('next').disabled);
  await p5.click('#next', { force: true });
  await p5.evaluate(() => { document.getElementById('next').onclick(); document.getElementById('back').onclick(); });
  release();
  await p5.waitForFunction(() => !document.getElementById('next').disabled, null, { timeout: 15000 });
  check(early && p5.errs.length === 0, 'setup: Continue waits for the state (disabled, a click does nothing) ' + JSON.stringify(p5.errs));

  const errs = [].concat(p1.errs, p2.errs, p2b.errs, p3.errs, p3b.errs, wrong.errs, p4.errs, p5.errs);
  check(errs.length === 0, 'no page errors ' + JSON.stringify(errs));
})().catch(e => { console.error(e); failed++; }).finally(async () => {
  try { if (browser) { await browser.close(); } } catch (e) {}
  kill(server);
  if (link) { link.close(); }
  for (let i = 0; i < 20; i++) {
    try { fs.rmSync(DATA, { recursive: true, force: true }); break; } catch (e) { await sleep(250); }
  }
  console.log(failed ? failed + ' check(s) FAILED' : 'app finish: all checks passed');
  process.exit(failed ? 1 : 0);
});
