// SPDX-License-Identifier: AGPL-3.0-or-later
// End-to-end: the installable Android app (go.statspad.app), in headless desktop Chrome with an Android user agent.
//  1. the PC's QR link on Android Chrome forwards at once to the app page, never pairing the tab (with or without a key);
//     older Chrome pairs as before; "Use this browser instead" pairs the tab
//  1b. a running app picks up a new link when it comes back; a kept link survives a failed first try; no second screen
//  2. go.statspad.app in a tab asks the PC nothing (that would stop Chrome installing it) and offers Install
//  3. opened as the app: it pairs from the kept link, connects, shows album art and plays a spoken reply
//  4. opened again: it connects by itself; the PC moves to another port: it follows; permission denied: it says so
//  5. without a link: the address and the 6-digit code pair it; addresses outside the home network are refused
// The site is tools/build_app.py's output, served here over HTTPS; Chrome is told the name is at a public address, so
// its real mixed-content, local-network and CSP rules apply. What this can't show: Android's own install and prompt.
// Needs real Chrome 158+, openssl, and this PC on a 10.x, 172.16-31.x or 192.168.x network.
// Usage (from the repo): NODE_PATH=<folder with playwright-core> node tools/android_app_check.js [python]   SHOTS=<folder>
const { chromium } = require('playwright-core');
const fs = require('fs'), os = require('os'), path = require('path'), cp = require('child_process'), https = require('https');

const REPO = path.join(__dirname, '..');
const PY = process.argv[2] || path.join(REPO, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const APP = 'https://go.statspad.app', SITE = 19443;
const IP = [].concat(...Object.values(os.networkInterfaces())).map(a => a.address).find(a => /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(a));
const UA = v => 'Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/' + v + '.0.0.0 Mobile Safari/537.36';
const PHONE = { viewport: { width: 412, height: 915 }, isMobile: true, hasTouch: true, ignoreHTTPSErrors: true };
let failed = 0, srv = null, port = 18811;
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'statspad-app-')), data = path.join(tmp, 'data'), site = path.join(tmp, 'site');
const sleep = ms => new Promise(r => setTimeout(r, ms));
function check(ok, what) { console.log((ok ? 'PASS ' : 'FAIL ') + what); if (!ok) { failed++; } }
async function until(fn, ms) { for (let t = Date.now(); Date.now() - t < (ms || 15000); await sleep(200)) { if (await fn()) { return true; } } return false; }

function startServer() {
  const env = Object.assign({}, process.env, { STATSPAD_DATA: data, STATSPAD_FAKE_PC: '1', STATSPAD_NO_BROWSER: '1',
    STATSPAD_KEYRING: 'off', STATSPAD_PORT: String(port), PYTHONUNBUFFERED: '1', PYTHONIOENCODING: 'utf-8', PYTHONPATH: REPO });
  ['DECK_PORT', 'STATSPAD_CONFIG', 'STATSPAD_SHELL_URL', 'STATSPAD_SHELL_TOKEN'].forEach(k => delete env[k]);
  return new Promise((res, rej) => {
    const p = cp.spawn(PY, [path.join(REPO, 'tools', 'android_app_server.py')], { cwd: REPO, env, windowsHide: true });
    let out = '';
    const on = d => { out += d; if (/Statspad on port/.test(out)) { setTimeout(() => res(p), 800); } };
    p.stdout.on('data', on); p.stderr.on('data', on);
    p.on('exit', c => rej(new Error('server exited ' + c + ':\n' + out)));
  });
}
function kill(p) {
  if (!p) { return; }
  if (process.platform === 'win32') { cp.spawnSync('taskkill', ['/PID', String(p.pid), '/T', '/F'], { windowsHide: true }); } else { p.kill(); }
}
async function api(method, p, body) {
  const adm = JSON.parse(fs.readFileSync(path.join(data, '.secrets.json'), 'utf8')).admin;
  const r = await fetch('http://127.0.0.1:' + port + p, { method, body: body ? JSON.stringify(body) : undefined,
    headers: { 'Content-Type': 'application/json', 'X-Statspad-Admin': adm, 'X-Statspad-Setup': '1' } });
  return r.json();
}
const T = { '.html': 'text/html', '.js': 'text/javascript', '.png': 'image/png', '.svg': 'image/svg+xml', '.webmanifest': 'application/manifest+json' };
function serveSite() {
  cp.execFileSync('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-subj', '/CN=go.statspad.app',
    '-keyout', path.join(tmp, 'k.pem'), '-out', path.join(tmp, 'c.pem')], { stdio: 'ignore', env: Object.assign({}, process.env, { MSYS_NO_PATHCONV: '1' }) });
  return https.createServer({ key: fs.readFileSync(path.join(tmp, 'k.pem')), cert: fs.readFileSync(path.join(tmp, 'c.pem')) }, (q, r) => {
    const u = q.url.split('?')[0], f = path.join(site, u === '/' ? 'index.html' : u);
    if (!f.startsWith(site) || !fs.existsSync(f)) { r.writeHead(404); r.end(); return; }
    r.writeHead(200, { 'Content-Type': T[path.extname(f)] || 'text/plain' }); r.end(fs.readFileSync(f));
  }).listen(SITE, '127.0.0.1');
}
const asApp = () => {
  const real = window.matchMedia.bind(window);
  window.matchMedia = q => /standalone/.test(q) ? { matches: true, addListener() {}, addEventListener() {} } : real(q);
};
async function tab(ctx, installed) {
  const p = await ctx.newPage();
  p.errs = []; p.asked = [];
  p.on('pageerror', e => p.errs.push(e.message));
  p.on('console', m => { if (/Content Security Policy|violates/.test(m.text())) { p.errs.push(m.text()); } });
  p.on('request', q => { if (q.url().startsWith('http://')) { p.asked.push(q.url()); } });
  if (installed) { await p.addInitScript(asApp); }
  return p;
}
const text = (p, id) => p.evaluate(i => document.getElementById(i).textContent, id);
const connected = p => until(async () => (await text(p, 'status')) === 'Connected', 25000);
const shot = async (p, n) => { if (process.env.SHOTS) { await sleep(800); await p.screenshot({ path: path.join(process.env.SHOTS, n + '.png') }); } };

(async () => {
  if (!IP) { throw new Error('no private LAN address on this PC'); }
  cp.execFileSync(PY, [path.join(REPO, 'tools', 'build_app.py'), site]);
  const web = serveSite();
  srv = await startServer();
  const browser = await chromium.launch({ channel: 'chrome', headless: true, args: ['--ignore-certificate-errors',
    '--host-resolver-rules=MAP go.statspad.app:443 127.0.0.1:' + SITE, '--ip-address-space-overrides=127.0.0.1:' + SITE + '=public'] });
  const ctxOf = async (allow, v) => {
    const c = await browser.newContext(Object.assign({ userAgent: UA(v || 158) }, PHONE));
    if (allow) { await c.grantPermissions(['local-network-access'], { origin: APP }); }
    return c;
  };
  try {
    // the first screen needs a click on the PC; get it out of the way with an older Chrome, which pairs in the browser
    let s = await api('POST', '/pc/api/pair/start', {});
    const link = l => 'http://' + IP + ':' + port + '/p' + l.slice(l.indexOf('#'));
    const old = await tab(await ctxOf(false, 140));
    await old.goto(link(s.link));
    let req = null;
    await until(async () => (req = ((await api('GET', '/pc/api/pair/pending')).pending || [])[0]));
    await api('POST', '/setup/api/pair/approve', { id: req.id });
    check(await connected(old), 'older Chrome: pairs in the browser as before, no app offered');
    await api('POST', '/setup/api/finish', {});
    await old.context().close();

    // 1. the QR link on Android Chrome
    const c = await ctxOf(true);
    s = await api('POST', '/pc/api/pair/start', {});
    const lan = await tab(c);
    const nScreens = async () => (await api('GET', '/pc/api/screens')).screens.length;
    const pending = async () => (await api('GET', '/pc/api/pair/pending')).pending || [];
    const approve = async () => {
      let r = null;
      await until(async () => (r = (await pending())[0]));
      await api('POST', '/pc/api/pair/decide', { id: r && r.id, approve: true });
    };
    const scan = async cx => {                       // the PC shows a new QR; a tab of this browser opens it
      s = await api('POST', '/pc/api/pair/start', {});
      const t = await tab(cx);
      await t.goto(link(s.link)); await t.waitForURL(APP + '/**');
      return t;
    };
    const resume = p => p.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    const n0 = await nScreens();
    await lan.goto(link(s.link));
    await lan.waitForURL(APP + '/**');
    check(!lan.asked.some(u => /\/(pair|hello)/.test(u)) && (await pending()).length === 0 && await nScreens() === n0,
      'the QR link forwards to the app at once; the tab never touches the PC');

    // 2. the site in a tab
    lan.asked = [];
    await sleep(1500);
    check(/Install Statspad/.test(await text(lan, 'detc')), 'the site asks to install');
    check(lan.url() === APP + '/', 'the link left the address bar (' + lan.url() + ')');
    await shot(lan, '2-install');
    await lan.evaluate(() => { const e = new Event('beforeinstallprompt', { cancelable: true }); e.prompt = () => { window.prompted = 1; }; window.dispatchEvent(e); });
    await lan.click('[data-tap=a2inst]');
    check(await lan.evaluate(() => window.prompted === 1), 'Install opens Chrome’s own prompt');
    await lan.evaluate(() => { window.dispatchEvent(new Event('appinstalled')); document.dispatchEvent(new Event('visibilitychange')); window.dispatchEvent(new Event('online')); });
    await sleep(1500);
    check(/is installed/.test(await text(lan, 'detc')), 'then it says to open the icon');
    await shot(lan, '3-installed');
    check(lan.asked.length === 0, 'the tab never asked the PC anything (' + lan.asked.length + ')');

    // 3. the app
    let app = await tab(c, true);
    await app.goto(APP + '/');
    check(await connected(app), 'the app pairs from the kept link and connects');
    check(await app.evaluate(() => localStorage.getItem('deck.link')) === null, 'the kept link is gone');
    check(await until(() => app.evaluate(() => { const i = document.getElementById('artimg'); return /^blob:/.test(i.src) && i.naturalWidth === 64; })), 'album art loads');
    await app.mouse.click(200, 5);
    check(await until(() => app.evaluate(() => /^blob:/.test(document.getElementById('player').src))), 'a reply’s sound loads');
    await shot(app, '4-app');
    const scr = (await api('GET', '/pc/api/screens')).screens.slice(-1)[0];
    check(JSON.stringify(scr.perms) === '["view","media"]', 'it gets View and Media only, like any linked screen');

    // 4. again, offline, moved, denied
    await app.close();
    app = await tab(c, true);
    await app.goto(APP + '/');
    check(await connected(app), 'opened again: connects by itself');
    check(await until(() => app.evaluate(() => caches.open('app').then(k => k.match('/')).then(r => !!r))), 'the app is kept for when the internet is down');
    web.close(); web.closeAllConnections();
    await app.reload();
    check(await connected(app), 'internet down: still opens and connects');
    web.listen(SITE, '127.0.0.1');
    kill(srv); await sleep(1500); port = 8797; srv = await startServer();
    check(await until(async () => (await app.evaluate(() => localStorage.getItem('deck.at'))) === IP + ':8797', 60000) && await connected(app), 'the PC moved to another port: the app follows, on the same page');
    check(app.url() === APP + '/', 'and never leaves its own address');
    const errs = app.errs.concat(lan.errs);
    check(errs.length === 0, 'no page or policy errors ' + errs.slice(0, 3).join(' | '));
    await c.close();

    // 1b. the tab already has a key: it still forwards; "Use this browser instead" pairs the tab
    const ck = await ctxOf(true), kt = await tab(ck);
    await kt.goto('http://' + IP + ':' + port + '/p');
    await kt.evaluate(() => { localStorage.setItem('deck.key', 'k'.repeat(40)); localStorage.setItem('deck.sid', 's0123456789abcdef'); });
    s = await api('POST', '/pc/api/pair/start', {});
    const nk = await nScreens();
    await kt.goto(link(s.link));
    await kt.waitForURL(APP + '/**');
    check((await pending()).length === 0 && await nScreens() === nk, 'a tab with a key forwards too, and pairs nothing');
    await sleep(1500);
    await kt.click('[data-tap=a2here]');
    await kt.waitForURL(u => u.origin !== APP);
    await approve();
    check(await connected(kt) && await nScreens() === nk + 1, '"Use this browser instead" pairs the tab');
    await ck.close();

    // 1c. an app that is open and unpaired picks up the QR when it comes back; one with a key doesn't pair twice
    const cr = await ctxOf(true), run = await tab(cr, true);
    await run.goto(APP + '/');
    await until(() => run.evaluate(() => !!document.getElementById('paddr')));
    let ct = await scan(cr);
    check(await run.evaluate(() => !!localStorage.getItem('deck.link')), 'the tab left the link for the app');
    await resume(run);
    await approve();
    check(await connected(run), 'the running app picks up the new link and pairs');
    const nr = await nScreens();
    ct = await scan(cr);
    await resume(run);
    check(await until(() => run.evaluate(() => !localStorage.getItem('deck.link'))) && (await pending()).length === 0 && await nScreens() === nr && await connected(run),
      'the app scanning its own PC again stays connected and makes no second screen');
    // a link whose PC isn't this app's (no matching id): the app asks first, and Cancel changes nothing
    const at0 = await run.evaluate(() => localStorage.getItem('deck.at'));
    const foreign = async () => {
      s = await api('POST', '/pc/api/pair/start', {});
      const t = await tab(cr);
      await t.goto(link(s.link).replace(/&id=[0-9a-f]+/, '')); await t.waitForURL(APP + '/**');
      await resume(run);
      return until(async () => /Pair with a different PC/.test(await text(run, 'detc')));
    };
    check(await foreign(), 'a link from an unknown PC: the app asks first');
    await run.click('[data-tap=lkno]');
    check(await run.evaluate(() => localStorage.getItem('deck.at')) === at0 && !(await run.evaluate(() => localStorage.getItem('deck.link'))) &&
      (await pending()).length === 0 && await connected(run), 'Cancel keeps the old PC, drops the link and stays connected');
    check(await foreign(), 'asked again for the next one');
    await run.click('[data-tap=lkyes]');
    await approve();
    check(await until(async () => await nScreens() === nr + 1) && await connected(run), 'Pair goes ahead and connects');
    await cr.close();

    // 1d. a failed first try keeps the link; the app tries again when it comes back
    const cn = await ctxOf(false), blocked = await tab(cn, true);
    await blocked.goto(APP + '/');
    await until(() => blocked.evaluate(() => !!document.getElementById('paddr')));
    await scan(cn);
    await resume(blocked);
    check(await until(async () => /Chrome blocks|Can’t reach/.test(await text(blocked, 'pmsg')), 70000) && await blocked.evaluate(() => !!localStorage.getItem('deck.link')),
      'a failed first try keeps the link');
    await cn.grantPermissions(['local-network-access'], { origin: APP });
    await resume(blocked);
    await approve();
    check(await connected(blocked), 'then it pairs when the permission is there');
    await cn.close();

    // 1e. the app page can't be reached: the tab says so and nothing pairs until "Use this browser" is tapped
    web.close(); web.closeAllConnections();
    const cd = await ctxOf(true), nd = await nScreens();
    s = await api('POST', '/pc/api/pair/start', {});
    const d1 = await tab(cd);
    await d1.goto(link(s.link));
    check(await until(async () => /couldn’t be reached/.test(await text(d1, 'detc')), 15000) && d1.url().startsWith('http://'), 'app page down: the tab stays and offers the choice');
    await d1.click('[data-tap=detclose]');
    await sleep(1500);
    check((await pending()).length === 0 && await nScreens() === nd, 'closing that sheet pairs nothing');
    s = await api('POST', '/pc/api/pair/start', {});
    const d2 = await tab(cd);
    await d2.goto(link(s.link));
    await until(async () => /couldn’t be reached/.test(await text(d2, 'detc')), 15000);
    await d2.click('[data-tap=a2safari]');
    await approve();
    check(await connected(d2) && await nScreens() === nd + 1, '"Use this browser" pairs the tab');
    await cd.close();
    web.listen(SITE, '127.0.0.1');

    // 1f. cold start with a kept link while the page keeps waking: one pairing, no "different PC" message
    const cc = await ctxOf(true);
    await scan(cc);
    const cold = await tab(cc, true);
    await cold.goto(APP + '/');
    for (let i = 0; i < 3; i++) { await resume(cold); await sleep(150); }
    await approve();
    check(await connected(cold) && !/different PC|doesn’t know/.test(await text(cold, 'pmsg')), 'cold start: waking while it pairs doesn’t disturb it');
    await cc.close();

    // 5. no link
    const c2 = await ctxOf(true), typed = await tab(c2, true);
    await typed.goto(APP + '/');
    s = await api('POST', '/pc/api/pair/start', {});
    await typed.fill('#tok', s.code); await typed.fill('#paddr', '8.8.8.8:8790'); await typed.click('#go');
    check(/Enter the address/.test(await text(typed, 'pmsg')), 'an address outside the home network is refused');
    await typed.fill('#paddr', IP + ':' + port); await typed.click('#go');
    req = null;
    await until(async () => (req = ((await api('GET', '/pc/api/pair/pending')).pending || [])[0]));
    await shot(typed, '5-code');
    await api('POST', '/pc/api/pair/decide', { id: req && req.id, approve: true });
    check(await connected(typed), 'address and 6-digit code: pairs and connects');
    await c2.close();

    const no = await tab(await ctxOf(false), true);
    await no.goto(APP + '/#at=' + IP + ':' + port + '&pair=123456');
    await no.click('#go');
    check(await until(async () => /Chrome blocks this app/.test(await text(no, 'pmsg'))), 'permission denied: it says what to change');
    await shot(no, '6-denied');
  } finally { await browser.close(); web.close(); kill(srv); await sleep(500); fs.rmSync(tmp, { recursive: true, force: true }); }
  console.log(failed ? failed + ' FAILED' : 'android app OK');
  process.exit(failed ? 1 : 0);
})().catch(e => { console.error(e); kill(srv); process.exit(1); });
