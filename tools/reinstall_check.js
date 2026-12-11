// SPDX-License-Identifier: AGPL-3.0-or-later
// End-to-end: a screen that was paired with a PC that has since been reinstalled (new data folder, so a new PC id and
// none of the old screens) must not get stuck "looking" for the old PC.
//  1. PC "A" (its own data folder) pairs a screen; the screen connects in headless Chromium and learns A's id
//  2. A goes away; PC "B" (a fresh data folder: a reinstall) starts on the same address and port
//  3. opened at the plain address, the screen says what it found: "This address" is "a different PC" (not a made-up
//     "no answer"), and the doctor offers "Pair with this PC"
//  4. opened from B's own pairing link (/?pair=1#pair=<code>), the screen shows the pairing sheet with the code filled
//     in within a few seconds, without the doctor or the search; pairing then connects it to B
// A temp data folder per PC, the keychain off, its own port (18798). Every request the page makes to 8765 or
// 8790-8799 is cut off in the browser, so the user's own Statspad (8790) and iPad Control Deck v2 (8765) are never
// asked. Headless Chromium only (never a window on the screen).
// Usage (from the repo): NODE_PATH=<folder with playwright-core> node tools/reinstall_check.js [python]
const { chromium } = require('playwright-core');
const fs = require('fs'), os = require('os'), path = require('path'), cp = require('child_process');

const REPO = path.join(__dirname, '..');
const PY = process.argv[2] || path.join(REPO, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const PORT = 18798, BASE = 'http://127.0.0.1:' + PORT;
const dirs = [];

let failed = 0;
const servers = [];
function check(ok, what) { console.log((ok ? 'PASS ' : 'FAIL ') + what); if (!ok) { failed++; } }
const sleep = ms => new Promise(r => setTimeout(r, ms));

function startServer(data) {
  const env = Object.assign({}, process.env, { STATSPAD_DATA: data, STATSPAD_FAKE_PC: '1', STATSPAD_NO_BROWSER: '1',
    STATSPAD_KEYRING: 'off', STATSPAD_PORT: String(PORT), PYTHONUNBUFFERED: '1', PYTHONIOENCODING: 'utf-8' });
  delete env.DECK_PORT; delete env.STATSPAD_CONFIG; delete env.STATSPAD_SHELL_URL; delete env.STATSPAD_SHELL_TOKEN;
  return new Promise((res, rej) => {
    const p = cp.spawn(PY, ['-m', 'statspad', 'run'], { cwd: REPO, env, windowsHide: true });
    servers.push(p);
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
async function stop(p) {
  const gone = new Promise(res => { if (p.exitCode !== null) { res(); } else { p.on('exit', () => res()); } });
  kill(p);
  await Promise.race([gone, sleep(5000)]);
  await sleep(500);
}
async function api(method, p, body, extra) {
  const r = await fetch(BASE + p, { method, body: body ? JSON.stringify(body) : undefined,
    headers: Object.assign({ 'Content-Type': 'application/json' }, extra || {}) });
  return r.json();
}
const adminOf = data => ({ 'X-Statspad-Admin': JSON.parse(fs.readFileSync(path.join(data, '.secrets.json'), 'utf8')).admin });
async function approveNext(adm, name) {
  for (let i = 0; i < 40; i++) {
    const q = ((await api('GET', '/pc/api/pair/pending', null, adm)).pending || []).find(x => x.name === name);
    if (q) { await api('POST', '/pc/api/pair/decide', { id: q.id, approve: true, perms: ['view'] }, adm); return true; }
    await sleep(250);
  }
  return false;
}
async function finishSetup(adm) {
  await api('POST', '/setup/api/finish', {}, Object.assign({ 'X-Statspad-Setup': '1' }, adm));
}

(async () => {
  const A = fs.mkdtempSync(path.join(os.tmpdir(), 'statspad-reinstA-')), B = fs.mkdtempSync(path.join(os.tmpdir(), 'statspad-reinstB-'));
  dirs.push(A, B);
  // 1. PC A pairs a screen
  let srv = await startServer(A);
  const admA = adminOf(A);
  await finishSetup(admA);
  const sA = await api('POST', '/pc/api/pair/start', null, admA);
  const sub = await api('POST', '/pair', { code: sA.code, name: 'old-screen' });
  await approveNext(admA, 'old-screen');
  const got = await api('POST', '/pair/wait', { request: sub.request });
  check(!!got.key && !!got.screen, 'screen paired with PC A');
  const idA = (await api('GET', '/hello')).id;

  const browser = await chromium.launch({ headless: true });   // headless only: never a window on the screen
  const ctx = await browser.newContext({ viewport: { width: 412, height: 860 } });
  // never ask the user's own Statspad (8790-8799) or iPad Control Deck v2 (8765) from this test page
  await ctx.route('**/*', r => {
    const u = new URL(r.request().url()), p = +u.port || 80;
    if (p === 8765 || (p >= 8790 && p <= 8799) || /\.local$/i.test(u.hostname)) { return r.abort(); }
    return r.continue();
  });
  const page = await ctx.newPage();
  const errs = [];
  page.on('pageerror', e => errs.push(e.message));
  await page.goto(BASE + '/#k=' + got.key + '&i=' + got.screen.id);
  await page.waitForFunction(() => document.getElementById('status').textContent === 'Connected', null, { timeout: 20000 });
  await page.waitForFunction(id => (JSON.parse(localStorage.getItem('deck.dev') || '{}').id === id), idA, { timeout: 10000 });
  check(true, 'screen connected to PC A and stored its id');

  // 2. reinstall: A goes, B (fresh data) takes the same address
  await stop(srv);
  srv = await startServer(B);
  const admB = adminOf(B);
  await finishSetup(admB);
  const idB = (await api('GET', '/hello')).id;
  check(idB && idB !== idA, 'PC B has a new id (' + idA + ' -> ' + idB + ')');

  // 3. the plain address: the doctor tells the truth and offers to pair here
  await page.goto(BASE + '/');
  try {
    await page.waitForFunction(() => /doctor/.test(document.getElementById('sheet').className), null, { timeout: 25000 });
  } catch (e) { /* reported below */ }
  const doc = await page.evaluate(() => ({ sheet: document.getElementById('sheet').className,
    rows: Array.prototype.map.call(document.querySelectorAll('#dlist .drow'), d => d.textContent).join('\n'), pairBtn: (function () { const b = document.getElementById('dpair');
      return !!(b && b.offsetWidth > 0); }()) }));
  await page.click('#dmore');                      // "Show what was checked"
  await sleep(300);
  if (process.env.SHOTS) {
    await page.screenshot({ path: path.join(process.env.SHOTS, 'doctor-reinstalled-pc-412x860.png') });
  }
  const wrapped = await page.evaluate(() => Array.prototype.filter.call(document.querySelectorAll('#dlist .drow'), d => {
    const a = d.querySelector('span'), b = d.querySelector('i');
    return a && b && b.getBoundingClientRect().top > a.getBoundingClientRect().top + 2;   // the result fell under the address
  }).length);
  check(wrapped === 0, 'details rows: every result stays on its row (' + wrapped + ' pushed down)');
  const here = /This address[^\n]*/.exec(doc.rows);
  check(here && /different PC/.test(here[0]), 'plain address: "This address" says what answered (' + (here ? here[0] : doc.rows) + ')');
  check(doc.pairBtn, 'plain address: the doctor offers "Pair with this PC"');

  // 4. B's own pairing link: straight to pairing, code filled in
  const sB = await api('POST', '/pc/api/pair/start', null, admB);
  const link = BASE + '/?pair=1#pair=' + sB.code;
  const t0 = Date.now();
  await page.goto(link);
  let sheetIn = -1;
  try {
    await page.waitForFunction(() => /(^| )pair( |$)/.test(document.getElementById('sheet').className), null, { timeout: 15000, polling: 100 });
    sheetIn = (Date.now() - t0) / 1000;
  } catch (e) { /* reported below */ }
  const st = await page.evaluate(() => ({ sheet: document.getElementById('sheet').className, tok: document.getElementById('tok').value,
    msg: document.getElementById('pmsg').textContent, url: location.href }));
  check(sheetIn >= 0 && sheetIn <= 6, 'pairing link: the pairing sheet is up in ' + sheetIn.toFixed(1) + ' s (sheet "' + st.sheet + '")');
  check(st.tok === sB.code, 'pairing link: the code is filled in (' + st.tok + ')');
  check(/reinstalled|different PC|doesn.t know/i.test(st.msg), 'pairing link: it says why ("' + st.msg + '")');
  check(st.url.indexOf('#') < 0, 'the code left the address bar');
  await page.fill('#pname', 'new-screen');
  await page.click('#go');
  check(await approveNext(admB, 'new-screen'), 'the PC got the request');
  await page.waitForFunction(() => document.getElementById('status').textContent === 'Connected', null, { timeout: 20000 });
  const fin = await page.evaluate(() => ({ dev: JSON.parse(localStorage.getItem('deck.dev') || '{}').id, sheet: document.getElementById('sheet').className }));
  check(fin.sheet.indexOf('pair') < 0 && fin.sheet.indexOf('doctor') < 0, 'paired and connected to PC B, no sheet left');
  await page.waitForFunction(id => (JSON.parse(localStorage.getItem('deck.dev') || '{}').id === id), idB, { timeout: 10000 }).catch(() => {});
  check((await page.evaluate(() => JSON.parse(localStorage.getItem('deck.dev') || '{}').id)) === idB, 'the screen now remembers PC B');
  check(errs.length === 0, 'no page errors ' + JSON.stringify(errs));
  await browser.close();
  await stop(srv);
})().catch(e => { console.error(e); failed++; }).finally(async () => {
  for (const s of servers) { try { kill(s); } catch (e) {} }
  for (const d of dirs) {
    for (let i = 0; i < 20; i++) { try { fs.rmSync(d, { recursive: true, force: true }); break; } catch (e) { await sleep(250); } }
  }
  console.log(failed ? 'reinstall check: ' + failed + ' FAILED' : 'reinstall check: all passed');
  process.exit(failed ? 1 : 0);
});
