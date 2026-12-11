// SPDX-License-Identifier: AGPL-3.0-or-later
// End-to-end, the Home grid customizer (Part B): the PC's layout API and a paired screen in headless Chromium.
//  1. a tablet screen (1180x820) connects, reports its form and Home size, and follows the default layout
//  2. a save through /app/api/layout reaches the screen live: each tile's face class and box are what Grid.place gives
//  3. a save from a stale revision is refused (409) with the current state; nothing changes on the screen
//  4. Volume at 1x2 draws the vertical fader
//  5. a reset makes the screen follow the default again
//  6. the same screen as a phone (390x844): one column, every tile full width
//  7. the Home layout editor from 360 to 1440 px wide in Chromium and WebKit: no sideways scroll, every control on the screen
// A temp data folder, the keychain off, a dev port (8793), a stand-in tray app for the owner token. Every request the
// page makes to 8765 or to 8790-8799 (other than this test's own server) is cut off, so the user's own Statspad (8790)
// and iPad Control Deck v2 (8765) are never asked. Headless browsers only (never a window on the screen).
// Usage (from the repo): NODE_PATH=<folder with playwright-core> node tools/layout_check.js [python]
const { chromium, webkit } = require('playwright-core');
const fs = require('fs'), os = require('os'), path = require('path'), cp = require('child_process');
const http = require('http'), crypto = require('crypto');

const REPO = path.join(__dirname, '..');
const PY = process.argv[2] || path.join(REPO, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const PORT = 8793, BASE = 'http://127.0.0.1:' + PORT;
const LINK_TOKEN = crypto.randomBytes(32).toString('hex');
let failed = 0, srv = null, link = null, data = null, browser = null, wk = null;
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
async function api(method, p, body, extra) {
  const r = await fetch(BASE + p, { method, body: body ? JSON.stringify(body) : undefined,
    headers: Object.assign({ 'Content-Type': 'application/json' }, extra || {}) });
  let j = null;
  try { j = await r.json(); } catch (e) {}
  return { status: r.status, body: j || {} };
}
async function until(fn, ms) {
  for (let t = 0; t < ms; t += 200) { if (await fn()) { return true; } await sleep(200); }
  return false;
}
async function screenPage(w, h, url) {
  const ctx = await browser.newContext({ viewport: { width: w, height: h } });
  await ctx.route('**/*', r => {
    const u = new URL(r.request().url()), p = +u.port || 80;
    if (p !== PORT && (p === 8765 || (p >= 8790 && p <= 8799) || /\.local$/i.test(u.hostname))) { return r.abort(); }
    return r.continue();
  });
  const page = await ctx.newPage();
  page.errs = [];
  page.on('pageerror', e => page.errs.push(e.message));
  await page.goto(url);
  await page.waitForFunction(() => document.getElementById('status').textContent === 'Connected', null, { timeout: 20000 });
  return page;
}
// Each tile on the page: its classes and box; and what Grid.place gives for the same list in the same Home area
function compare(page, list, mode) {
  return page.evaluate(([list, mode]) => {
    const box = document.getElementById('bento');
    const g = Grid.place(list, box.clientWidth, box.clientHeight, mode), bad = [];
    g.items.forEach(t => {
      const el = document.getElementById('t-' + t.id);
      if (!el) { bad.push(t.id + ' missing'); return; }
      const cls = ' ' + el.className + ' ', want = [t.x, t.y, t.width, t.height].join(',');
      const got = [el.style.left, el.style.top, el.style.width, el.style.height].map(parseFloat).join(',');
      if (cls.indexOf(' sz-' + t.cell + ' ') < 0 || cls.indexOf(' sz-' + t.face + ' ') < 0) { bad.push(t.id + ' class ' + el.className + ' wants ' + t.cell); }
      if (got !== want) { bad.push(t.id + ' box ' + got + ' wants ' + want); }
    });
    const extra = document.querySelectorAll('#bentoi .bt').length - g.items.length;
    if (extra) { bad.push(extra + ' tiles more than Grid.place'); }
    return bad;
  }, [list, mode]);
}
const cls = (page, id) => page.evaluate(i => { const e = document.getElementById('t-' + i); return e ? e.className : ''; }, id);

(async () => {
  data = fs.mkdtempSync(path.join(os.tmpdir(), 'statspad-layout-'));
  link = await startLink();
  srv = await startServer();
  const adm = { 'X-Statspad-Admin': JSON.parse(fs.readFileSync(path.join(data, '.secrets.json'), 'utf8')).admin };
  await api('POST', '/setup/api/finish', {}, Object.assign({ 'X-Statspad-Setup': '1' }, adm));
  for (let i = 0; i < 50 && !link.got.hello; i++) { await sleep(200); }
  const owner = link.got.hello && link.got.hello.owner;
  check(/^[0-9a-f]{64}$/.test(owner || ''), 'the tray hello carries the owner token');
  const sess = (await api('POST', '/app/api/session', null, { 'X-Statspad-Owner': owner })).body.session;
  check(!!sess, 'the app gets a local session');
  const H = { 'X-Statspad-Session': sess, 'X-Statspad-Setup': '1' };

  // pair one screen the normal way: a code, the screen asks, the PC approves
  const st = (await api('POST', '/pc/api/pair/start', null, adm)).body;
  const sub = (await api('POST', '/pair', { code: st.code, name: 'layout-ipad' })).body;
  let ok = false;
  for (let i = 0; i < 40 && !ok; i++) {
    const q = ((await api('GET', '/pc/api/pair/pending', null, adm)).body.pending || []).find(x => x.name === 'layout-ipad');
    if (q) { await api('POST', '/pc/api/pair/decide', { id: q.id, approve: true, perms: ['view'] }, adm); ok = true; } else { await sleep(250); }
  }
  const got = (await api('POST', '/pair/wait', { request: sub.request })).body;
  check(!!got.key && !!got.screen, 'a screen is paired');
  const SID = got.screen.id;

  browser = await chromium.launch({ headless: true });         // headless only: never a window on the screen
  // 1. a tablet: it reports itself and follows the default
  const tab = await screenPage(1180, 820, BASE + '/#k=' + got.key + '&i=' + SID);
  await tab.waitForFunction(() => document.querySelectorAll('#bentoi .bt').length > 0, null, { timeout: 10000 });
  let me = null, body = null;
  await until(async () => {
    body = (await api('GET', '/app/api/layout', null, H)).body;
    me = (body.screens || []).find(s => s.id === SID);
    return me && me.form === 'tablet' && me.bento && me.bento.land;
  }, 8000);
  check(me && me.online && me.form === 'tablet' && !!(me.bento && me.bento.land), 'the layout API lists the screen: online, tablet, its Home area ' + JSON.stringify(me && me.bento));
  check(me && me.own === false && me.land === null, 'it follows the default');
  const hidden = new Set(body.hidden || []);
  const dflt = body.default.land.filter(t => !hidden.has(t.id));
  const b1 = await compare(tab, dflt, 'land');
  check(b1.length === 0, 'the default on the screen matches Grid.place ' + JSON.stringify(b1));

  // 2. a save reaches the screen live
  const mine = [{ id: 'media', w: 4, h: 2 }, { id: 'weather', w: 2, h: 2 }, { id: 'stats', w: 2, h: 1 }, { id: 'volume', w: 1, h: 2 },
    { id: 'battery', w: 1, h: 1 }].filter(t => !hidden.has(t.id));
  const sv = await api('POST', '/app/api/layout', { screen: SID, rev: me.rev, land: mine }, H);
  check(sv.status === 200 && sv.body.ok && sv.body.own && (sv.body.delivered || []).indexOf(SID) >= 0,
    'a save is taken and sent to the online screen (' + sv.status + ', rev ' + sv.body.rev + ')');
  check(await until(async () => / sz-4x2( |$)/.test(await cls(tab, 'media')), 5000), 'the screen re-lays out live: media is 4x2 (' + await cls(tab, 'media') + ')');
  const b2 = await compare(tab, mine, 'land');
  check(b2.length === 0, 'every tile\'s face and box match Grid.place ' + JSON.stringify(b2));

  // 3. a stale revision is refused, with the current state; the screen keeps its layout
  const stale = await api('POST', '/app/api/layout', { screen: SID, rev: me.rev, land: dflt }, H);
  check(stale.status === 409 && stale.body.error === 'stale' && stale.body.current && stale.body.current.rev === sv.body.rev,
    'a stale save gets 409 with the current revision (' + stale.status + ')');
  await sleep(800);
  check(/ sz-4x2( |$)/.test(await cls(tab, 'media')), 'and the screen keeps the saved layout');

  // 4. Volume 1x2: the vertical fader
  if (!hidden.has('volume')) {
    const f = await tab.evaluate(() => { const e = document.querySelector('#t-volume .vsl.vvs'); return e ? e.getAttribute('aria-orientation') + ' ' + e.offsetHeight + 'x' + e.offsetWidth : ''; });
    check(/^vertical (\d+)x(\d+)$/.test(f) && +f.split(' ')[1].split('x')[0] > +f.split('x')[1], 'Volume 1x2 draws a vertical fader (' + f + ')');
  } else {
    console.log('SKIP the vertical fader: Volume is off in this build');
  }

  // 5. a reset: the screen follows the default again
  const rs = await api('POST', '/app/api/layout', { screen: SID, reset: true, rev: sv.body.rev }, H);
  check(rs.status === 200 && rs.body.own === false && rs.body.rev >= sv.body.rev, 'a reset is taken (rev ' + rs.body.rev + ')');
  check(await until(async () => (await compare(tab, dflt, 'land')).length === 0, 5000), 'the screen is back on the default layout');

  // 6. the same screen as a phone: one column, every tile full width
  await tab.context().close();
  const ph = await screenPage(390, 844, BASE + '/#k=' + got.key + '&i=' + SID);
  await ph.waitForFunction(() => document.querySelectorAll('#bentoi .bt').length > 0, null, { timeout: 10000 });
  const pw = await ph.evaluate(() => {
    const W = document.getElementById('bento').clientWidth;
    return Array.prototype.filter.call(document.querySelectorAll('#bentoi .bt'), e => Math.abs(parseFloat(e.style.width) - W) > 1 || parseFloat(e.style.left) !== 0).map(e => e.id);
  });
  check(pw.length === 0, 'a phone: every tile is one full-width column ' + JSON.stringify(pw));
  const b3 = await compare(ph, dflt, 'phone1');
  check(b3.length === 0, 'the phone layout matches Grid.place ' + JSON.stringify(b3));
  check(await until(async () => {
    const s = ((await api('GET', '/app/api/layout', null, H)).body.screens || []).find(x => x.id === SID);
    return s && s.form === 'phone';
  }, 8000), 'the layout API now lists it as a phone');

  // 7. the editor from a phone-sized window to a desktop one (360 to 1440 px wide; the breakpoints at 640 and 820 and
  //    either side of them), Chromium and WebKit, the default and the paired screen's editor: no sideways scroll, and
  //    every control in the head and the toolbar and the preview on the screen from the start
  const WIDTHS = [360, 390, 430, 600, 640, 641, 660, 700, 768, 819, 820, 900, 1024, 1440];
  const errs = [].concat(tab.errs, ph.errs);
  for (const name of ['Chromium', 'WebKit']) {
    let eng = browser;
    if (name === 'WebKit') {
      try { eng = wk = await webkit.launch({ headless: true }); } catch (e) { check(false, 'WebKit starts headless (' + e.message.split('\n')[0] + ')'); continue; }
    }
    for (const target of ['default', SID]) {
      const ctx = await eng.newContext({ viewport: { width: 390, height: 844 } });
      await ctx.route('**/*', r => {
        const u = new URL(r.request().url()), p = +u.port || 80;
        if (p !== PORT && (p === 8765 || (p >= 8790 && p <= 8799) || /\.local$/i.test(u.hostname))) { return r.abort(); }
        return r.continue();
      });
      await ctx.addInitScript(t => { try { sessionStorage.setItem('statspad.layout', t); } catch (e) {} }, target);
      const ed = await ctx.newPage();
      ed.on('pageerror', e => errs.push(name + ' editor: ' + e.message));
      await ed.goto(BASE + '/app#owner=' + owner + '&view=layout');
      const what = name + ', ' +(target === 'default' ? 'the default' : 'the paired screen') + '\'s editor';
      const up = await ed.waitForFunction(() => document.querySelectorAll('#lay-grid .lay-t').length > 0, null, { timeout: 15000 }).then(() => true, () => false);
      check(up, what + ' shows its tiles');
      if (!up) { await ctx.close(); continue; }
      for (const w of WIDTHS) {
      await ed.setViewportSize({ width: w, height: 844 });
      await sleep(350);
      const m = await ed.evaluate(() => {
        const W = window.innerWidth, out = { W, doc: document.documentElement.scrollWidth, off: [] };
        const st = document.getElementById('lay-stage');
        if (st.scrollWidth > st.clientWidth) {
          const sr = st.getBoundingClientRect(), wide = Array.prototype.filter.call(st.querySelectorAll('*'), e => e.getBoundingClientRect().right > sr.right + 0.5)
            .map(e => (e.id || e.className || e.tagName) + ':' + Math.round(e.getBoundingClientRect().right)).slice(0, 3);
          out.off.push('lay-stage scrolls sideways ' + st.scrollWidth + '>' + st.clientWidth + ' ' + wide.join(' '));
        }
        ['lay-pick', 'lay-tabs', 'lay-undo', 'lay-usedef', 'lay-add', 'lay-scr'].forEach(id => {
          const e = document.getElementById(id);
          if (!e || !e.offsetParent) { return; }
          const r = e.getBoundingClientRect();
          if (r.width && (r.left < 0 || r.right > W + 0.5)) { out.off.push(id + ' ' + Math.round(r.left) + '..' + Math.round(r.right)); }
        });
        return out;
      });
      check(m.doc <= m.W && m.off.length === 0, what + ' at ' + w + ' px: no sideways scroll (document ' + m.doc + ' px), controls and preview on the screen ' + JSON.stringify(m.off));
      if (process.env.LAYOUT_SHOTS) { await ed.screenshot({ path: path.join(process.env.LAYOUT_SHOTS, name + '-' + (target === 'default' ? 'default' : 'screen') + '-' + w + '.png') }); }
      }
      await ctx.close();
    }
  }
  check(errs.length === 0, 'no page errors ' + JSON.stringify(errs));
})().catch(e => { console.error(e); failed++; }).finally(async () => {
  if (wk) { try { await wk.close(); } catch (e) {} }
  if (browser) { try { await browser.close(); } catch (e) {} }
  kill(srv);
  if (link) { link.close(); }
  await sleep(800);
  for (let i = 0; i < 20 && data; i++) { try { fs.rmSync(data, { recursive: true, force: true }); break; } catch (e) { await sleep(250); } }
  console.log(failed ? 'layout check: ' + failed + ' FAILED' : 'layout check: all passed');
  process.exit(failed ? 1 : 0);
});
