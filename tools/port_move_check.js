// SPDX-License-Identifier: AGPL-3.0-or-later
// End-to-end: a paired screen keeps working when the PC's port moves (statspad/ports.py + the page's ladder).
//  1. a throwaway program holds 8790; Statspad starts for the first time and takes 8791 (saved in config.json)
//  2. a screen pairs and connects in headless Chromium (never a visible window)
//  3. Statspad stops, another throwaway program takes 8791; Statspad starts again, waits, then moves to 8792
//  4. the same screen finds it at 8792 by itself and signs in with its old key: no new pairing
//  5. all ten of 8790-8799 taken: within 20 s the connection doctor's address box is on screen while the search
//     goes on, and typing the PC's address (an OS-given port) brings the screen there
// Everything runs in a temp data folder with stand-in devices and the keychain off; only processes and listeners
// this script started are stopped. 8765 is never bound or asked (iPad Control Deck v2 may run on this PC).
// Usage (from the repo): NODE_PATH=<folder with playwright-core> node tools/port_move_check.js [python]
// Exit code 0 when every check passed.
const { chromium } = require('playwright-core');
const net = require('net'), fs = require('fs'), os = require('os'), path = require('path'), cp = require('child_process');

const REPO = path.join(__dirname, '..');
const PY = process.argv[2] || path.join(REPO, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const DATA = fs.mkdtempSync(path.join(os.tmpdir(), 'statspad-portmove-'));
const ENV = Object.assign({}, process.env, { STATSPAD_DATA: DATA, STATSPAD_FAKE_PC: '1', STATSPAD_NO_BROWSER: '1',
  STATSPAD_KEYRING: 'off', PYTHONUNBUFFERED: '1', PYTHONIOENCODING: 'utf-8' });
delete ENV.STATSPAD_PORT; delete ENV.DECK_PORT; delete ENV.STATSPAD_CONFIG;

let failed = 0;
const held = [], servers = [];
function check(ok, what) { console.log((ok ? 'PASS ' : 'FAIL ') + what); if (!ok) { failed++; } }
const sleep = ms => new Promise(r => setTimeout(r, ms));

function hold(port) {   // a throwaway program on the port: accepts and never answers
  return new Promise((res, rej) => {
    if (port === 8765) { rej(new Error('never 8765')); return; }
    const conns = [], s = net.createServer(c => { conns.push(c); c.on('error', () => {}); });
    s.on('error', rej);
    s.listen(port, '0.0.0.0', () => { s.conns = conns; held.push(s); res(s); });
  });
}
function startServer() {
  return new Promise((res, rej) => {
    const t0 = Date.now(), p = cp.spawn(PY, ['-m', 'statspad', 'run'], { cwd: REPO, env: ENV, windowsHide: true });
    servers.push(p);
    let out = '';
    const tm = setTimeout(() => rej(new Error('server did not start:\n' + out)), 40000);
    function on(d) {
      out += d.toString();
      const m = /Statspad on port (\d+)/.exec(out);
      if (m) { clearTimeout(tm); setTimeout(() => res({ proc: p, port: +m[1], out: () => out, ms: Date.now() - t0 }), 800); }
    }
    p.stdout.on('data', on); p.stderr.on('data', on);
    p.on('exit', c => { clearTimeout(tm); rej(new Error('server exited ' + c + ':\n' + out)); });
  });
}
function kill(p) {   // this script's own server and its children only (a venv python.exe starts the real one)
  if (p.exitCode !== null) { return; }
  if (process.platform === 'win32') { cp.spawnSync('taskkill', ['/PID', String(p.pid), '/T', '/F'], { windowsHide: true }); }
  else { p.kill(); }
}
function answers(port) {
  return new Promise(res => {
    const c = net.connect(port, '127.0.0.1'); c.setTimeout(300);
    c.on('connect', () => { c.destroy(); res(true); }); c.on('error', () => res(false)); c.on('timeout', () => { c.destroy(); res(false); });
  });
}
async function stopServer(s) {
  s.proc.removeAllListeners('exit');
  const gone = new Promise(res => { if (s.proc.exitCode !== null) { res(); } else { s.proc.on('exit', () => res()); } });
  kill(s.proc);
  await gone;
  for (let i = 0; i < 50 && await answers(s.port); i++) { await sleep(100); }
}
const admin = () => JSON.parse(fs.readFileSync(path.join(DATA, '.secrets.json'), 'utf8')).admin;
async function api(port, method, p, body, extra) {
  const r = await fetch('http://127.0.0.1:' + port + p, { method, body: body ? JSON.stringify(body) : undefined,
    headers: Object.assign({ 'Content-Type': 'application/json' }, extra || {}) });
  return r.json();
}
const savedPort = () => JSON.parse(fs.readFileSync(path.join(DATA, 'config.json'), 'utf8')).port;

(async () => {
  console.log('data folder', DATA);
  // 1. first run with 8790 taken
  await hold(8790);
  let a = await startServer();
  check(a.port === 8791, 'first run with 8790 taken: listens on 8791 (got ' + a.port + ')');
  check(savedPort() === 8791, 'config.json saved port 8791');
  // 2. pair a screen and connect it in headless Chromium
  const ADM = { 'X-Statspad-Admin': admin() };
  const start = await api(a.port, 'POST', '/pc/api/pair/start', null, ADM);
  check((start.urls || []).every(u => u.indexOf(':8791/') > 0), 'pairing link and QR show :8791 ' + JSON.stringify(start.urls));
  const sub = await api(a.port, 'POST', '/pair', { code: start.code, name: 'port-move-screen' });
  const pend = (await api(a.port, 'GET', '/pc/api/pair/pending', null, ADM)).pending;
  const q = pend.find(x => x.name === 'port-move-screen');
  await api(a.port, 'POST', '/pc/api/pair/decide', { id: q.id, approve: true, perms: ['view'] }, ADM);
  const got = await api(a.port, 'POST', '/pair/wait', { request: sub.request });
  const KEY = got.key, SID = got.screen.id;
  check(!!KEY && !!SID, 'screen paired (' + SID + ')');
  const fin = await api(a.port, 'POST', '/setup/api/finish', {}, Object.assign({ 'X-Statspad-Setup': '1' }, ADM));
  check(fin.ok === true && /:8791\/$/.test(fin.dashboard_url), 'setup finished; dashboard ' + fin.dashboard_url);

  const browser = await chromium.launch({ headless: true });   // headless only: never a window on the screen
  const page = await (await browser.newContext({ viewport: { width: 1024, height: 768 } })).newPage();
  const errs = [];
  page.on('pageerror', e => errs.push(e.message));
  if (process.env.VERBOSE) { page.on('console', m => console.log('      console:', m.text())); page.on('requestfailed', r => console.log('      failed:', r.url(), r.failure() && r.failure().errorText)); }
  await page.goto('http://127.0.0.1:8791/#k=' + KEY + '&i=' + SID);
  const status = () => page.evaluate(() => document.getElementById('status').textContent);
  await page.waitForFunction(() => document.getElementById('status').textContent === 'Connected', null, { timeout: 20000 });
  await page.waitForFunction(() => /"port":8791/.test(localStorage.getItem('deck.dev') || ''), null, { timeout: 10000 });
  check(true, 'screen connected at 127.0.0.1:8791 and learned the PC');

  // 3. Statspad stops; another program takes 8791; Statspad starts again
  await stopServer(a);
  await hold(8791);
  const b = await startServer();
  check(b.port === 8792, 'saved port 8791 taken, 8790 taken: moved to 8792 (got ' + b.port + ')');
  check(b.ms >= 3500, 'it waited for the saved port first (' + b.ms + ' ms to start)');
  check(/8791 is still in use by another program; moved to port 8792/.test(b.out()), 'the log says why it moved');
  check(savedPort() === 8792, 'config.json saved port 8792');
  const old = JSON.parse(fs.readFileSync(path.join(DATA, 'config.json'), 'utf8')).old_ports;
  check(JSON.stringify(old) === '[8791]', 'config.json remembers the old port 8791 (old_ports ' + JSON.stringify(old) + ')');

  // 4. the screen finds it at 8792 by itself, without pairing again
  const t0 = Date.now();
  try {
    await page.waitForURL(u => new URL(u).port === '8792', { timeout: 90000 });
  } catch (e) {
    console.log('page state:', JSON.stringify(await page.evaluate(() => ({ url: location.href,
      status: document.getElementById('status').textContent, sheet: document.getElementById('sheet').className,
      doctor: document.getElementById('dlist').innerText }))));
    throw e;
  }
  await page.waitForFunction(() => document.getElementById('status').textContent === 'Connected', null, { timeout: 20000 });
  const secs = ((Date.now() - t0) / 1000).toFixed(1);
  const after = await page.evaluate(() => ({ key: localStorage.getItem('deck.key'), sid: localStorage.getItem('deck.sid'),
    sheet: document.getElementById('sheet').className, url: location.href }));
  check(after.key === KEY && after.sid === SID, 'the new origin (127.0.0.1:8792) has the same key and screen id');
  check(after.url.indexOf('#') < 0, 'the key left the address bar (' + after.url + ')');
  check(after.sheet.indexOf('pair') < 0, 'no pairing sheet was shown');
  console.log('      reconnected at :8792 ' + secs + ' s after the server came back');
  const screens = (await api(b.port, 'GET', '/pc/api/screens', null, ADM)).screens || [];
  check(screens.length === 1 && screens[0].id === SID, 'the PC still has exactly the one paired screen');
  const st = await api(b.port, 'GET', '/setup/api/state', null, Object.assign({ 'X-Statspad-Setup': '1' }, ADM));
  check(st.host && st.host.port === 8792 && /:8792\/$/.test(st.host.lan_url), 'setup page shows ' + (st.host && st.host.lan_url));
  const start2 = await api(b.port, 'POST', '/pc/api/pair/start', null, ADM);
  check((start2.urls || []).every(u => u.indexOf(':8792/') > 0), 'pairing link and QR now show :8792');
  const cli = cp.spawnSync(PY, ['-m', 'statspad', 'status'], { cwd: REPO, env: ENV, encoding: 'utf8' });
  check(/Open:\s+http:\/\/[^/]+:8792\//.test(cli.stdout), '`statspad status` shows :8792');

  // 5. all ten of 8790-8799 taken: the PC gets a port from the OS, which screens can't guess. The doctor's address
  //    box must open within 20 s of losing the PC (the page's own timing, nothing sped up) while the search still
  //    runs, and typing the address the PC shows brings the screen there with its key.
  await stopServer(b);
  const lost = Date.now();
  for (let p = 8792; p <= 8799; p++) {
    try { await hold(p); } catch (e) { console.log('      port ' + p + ' already taken by another program: fine'); }
  }
  const cStart = startServer();
  cStart.catch(() => {});
  await page.waitForFunction(() => {
    const d = document.getElementById('daddr');
    return /doctor/.test(document.getElementById('sheet').className) && d.offsetWidth > 0 && d.offsetHeight > 0;
  }, null, { timeout: 30000, polling: 250 });
  const shown = (Date.now() - lost) / 1000;
  const doc = await page.evaluate(() => ({ head: document.getElementById('dhead').textContent,
    rows: document.getElementById('dlist').innerText }));
  check(shown <= 20, 'all ten ports taken: the doctor\'s address box is on screen ' + shown.toFixed(1) + ' s after the PC went away');
  check(/^Looking/.test(doc.head), 'and the search is still running ("' + doc.head + '")');
  const c = await cStart;
  check(c.port < 8790 || c.port > 8799, 'the PC took a port outside 8790-8799 (' + c.port + ')');
  await page.fill('#daddr', '127.0.0.1:' + c.port);
  await page.click('#dgo');
  await page.waitForURL(u => new URL(u).port === String(c.port), { timeout: 20000 });
  await page.waitForFunction(() => document.getElementById('status').textContent === 'Connected', null, { timeout: 20000 });
  const typed = await page.evaluate(() => ({ key: localStorage.getItem('deck.key'), sid: localStorage.getItem('deck.sid'),
    sheet: document.getElementById('sheet').className }));
  check(typed.key === KEY && typed.sid === SID && typed.sheet.indexOf('pair') < 0,
    'typing 127.0.0.1:' + c.port + ' in the doctor brings the screen there with its key, no pairing');
  check(errs.length === 0, 'no page errors ' + JSON.stringify(errs));
  await browser.close();
  await stopServer(c);
})().catch(e => { console.error(e); failed++; }).finally(async () => {
  for (const s of servers) { try { kill(s); } catch (e) {} }
  for (const h of held) { h.conns.forEach(c => c.destroy()); h.close(); }
  for (let i = 0; i < 20; i++) {
    try { fs.rmSync(DATA, { recursive: true, force: true }); break; } catch (e) { await sleep(250); }
  }
  console.log(failed ? failed + ' check(s) FAILED' : 'port move: all checks passed');
  process.exit(failed ? 1 : 0);
});
