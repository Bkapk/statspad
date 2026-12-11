// SPDX-License-Identifier: AGPL-3.0-or-later
// The pairing QR, measured in real pixels: the app page's Pair (/app, view=pair) and setup's Pair step (/setup#pair),
// at 100 %, 125 % and 150 % scaling, light and dark, at the window sizes the app uses. For each it checks that
// - the quiet zone (white around the code) is the same on all four sides, to the device pixel, and 4 modules wide;
// - every module is a whole number of device pixels (the finder pattern is exactly 7 modules);
// - the tile is centred in its card (app page) and the address never runs past the card;
// and saves a screenshot of each case to the folder given (default: a temp folder).
// Headless Chromium only (never a window on the screen). A temp data folder, the keychain off, its own port (18797);
// 8765 is never bound or asked.
// Usage (from the repo): NODE_PATH=<folder with playwright-core> node tools/qr_check.js [shots folder] [python]
const { chromium } = require('playwright-core');
const http = require('http'), fs = require('fs'), os = require('os'), path = require('path'), cp = require('child_process');
const crypto = require('crypto');

const REPO = path.join(__dirname, '..');
const SHOTS = process.argv[2] || fs.mkdtempSync(path.join(os.tmpdir(), 'statspad-qrshots-'));
const PY = process.argv[3] || path.join(REPO, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const PORT = 18797;
const DATA = fs.mkdtempSync(path.join(os.tmpdir(), 'statspad-qrcheck-'));
const LINK_TOKEN = crypto.randomBytes(32).toString('hex');
const BASE = 'http://127.0.0.1:' + PORT;
fs.mkdirSync(SHOTS, { recursive: true });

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
function kill(p) {
  if (!p || p.exitCode !== null) { return; }
  p.removeAllListeners('exit');
  if (process.platform === 'win32') { cp.spawnSync('taskkill', ['/PID', String(p.pid), '/T', '/F'], { windowsHide: true }); }
  else { p.kill(); }
}

// Find the canvas's own bitmap in the screenshot: the tile is right only if some whole-pixel spot of the screen shows
// it 1:1 (no resampling, no shift inside the tile). Then the quiet zone is measured in that matched window.
async function measure(page, png, crop, bitmap) {
  return page.evaluate(async ([b64, k, bm]) => {
    const load = src => new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = no; i.src = src; });
    const shot = await load('data:image/png;base64,' + b64), own = await load(bm);
    const P = 3, W = own.width, H = own.height;
    const c = document.createElement('canvas');
    c.width = W + 2 * P; c.height = H + 2 * P;
    const g = c.getContext('2d');
    g.drawImage(shot, -(k.x - P), -(k.y - P));
    const d = g.getImageData(0, 0, c.width, c.height).data;
    const o = document.createElement('canvas');
    o.width = W; o.height = H;
    o.getContext('2d').drawImage(own, 0, 0);
    const e = o.getContext('2d').getImageData(0, 0, W, H).data;
    let best = null;
    for (let dy = 0; dy <= 2 * P; dy++) {
      for (let dx = 0; dx <= 2 * P; dx++) {
        let bad = 0;
        for (let y = 1; y < H - 1 && bad <= 50; y++) {
          for (let x = 1; x < W - 1; x++) {
            const i = ((y + dy) * c.width + x + dx) * 4, j = (y * W + x) * 4;
            if (Math.abs(d[i] - e[j]) > 24 || Math.abs(d[i + 1] - e[j + 1]) > 24 || Math.abs(d[i + 2] - e[j + 2]) > 24) bad++;
          }
        }
        if (!best || bad < best.bad) best = { bad, dx, dy };
      }
    }
    const where = [];
    for (let y = 1; y < H - 1 && where.length < 6; y++) for (let x = 1; x < W - 1 && where.length < 6; x++) {
      const i = ((y + best.dy) * c.width + x + best.dx) * 4, j = (y * W + x) * 4;
      if (Math.abs(d[i] - e[j]) > 24 || Math.abs(d[i + 1] - e[j + 1]) > 24 || Math.abs(d[i + 2] - e[j + 2]) > 24)
        where.push(x + ',' + y + ':' + d[i] + '/' + e[j]);
    }
    best.where = where.join(' ');
    let soft = 0;
    for (let x = 0; x < W; x++) for (const y of [0, H - 1]) { const i = ((y + best.dy) * c.width + x + best.dx) * 4; if (d[i] < 230) soft++; }
    for (let y = 1; y < H - 1; y++) for (const x of [0, W - 1]) { const i = ((y + best.dy) * c.width + x + best.dx) * 4; if (d[i] < 230) soft++; }
    best.soft = soft;
    // the corners are rounded on screen: ignore what differs there (well under 50 px for these radii)
    const dark = (x, y) => { const i = ((y + best.dy) * c.width + x + best.dx) * 4; return d[i] + d[i + 1] + d[i + 2] < 3 * 110; };
    let l = W, r = -1, t = H, bt = -1;
    for (let y = 1; y < H - 1; y++) for (let x = 1; x < W - 1; x++) if (dark(x, y)) { if (x < l) l = x; if (x > r) r = x; if (y < t) t = y; if (y > bt) bt = y; }
    let run = 0;
    for (let x = l; x < W && dark(x, t); x++) run++;
    let grey = 0;
    for (let x = l; x < l + run; x++) {
      const i = ((t + best.dy) * c.width + x + best.dx) * 4, v = (d[i] + d[i + 1] + d[i + 2]) / 3;
      if (v > 40 && v < 215) grey++;
    }
    return { w: W, h: H, left: l, right: W - 1 - r, top: t, bottom: H - 1 - bt, finder: run, grey,
      mismatch: best.bad, where: best.where, soft: best.soft, shift: [best.dx - P, best.dy - P] };
  }, [png.toString('base64'), crop, bitmap]);
}

async function oneCase(name, url, ready, opts) {
  const ctx = await browser.newContext({ viewport: opts.viewport, deviceScaleFactor: opts.scale,
    colorScheme: opts.scheme });
  const page = await ctx.newPage();
  const errs = [];
  page.on('pageerror', e => errs.push(String(e)));
  page.on('console', m => { if (m.type() === 'error') errs.push(m.text()); });
  await page.goto(url);
  await page.waitForFunction(ready, null, { timeout: 15000 });
  await sleep(400);                                // the page's own fade-in
  const label = name + ' ' + opts.viewport.width + 'x' + opts.viewport.height + ' @' + opts.scale + ' ' + opts.scheme;
  const file = (name + '-' + opts.viewport.width + 'x' + opts.viewport.height + '-' + Math.round(opts.scale * 100) + '-' +
    opts.scheme + '.png').replace(/[^\w.-]/g, '_');
  await page.screenshot({ path: path.join(SHOTS, file) });
  const geo = await page.evaluate((sel) => {
    const box = document.querySelector(sel.qr), card = box.parentElement.closest(sel.card) || box.parentElement;
    const u = document.querySelector(sel.url);
    const b = box.getBoundingClientRect(), k = card.getBoundingClientRect(), cs = getComputedStyle(card);
    const out = { rect: { x: b.left, y: b.top, w: b.width, h: b.height }, tile: b.width, tileH: b.height, cardL: b.left - k.left - parseFloat(cs.paddingLeft),
      cardR: k.right - b.right - parseFloat(cs.paddingRight) };
    if (u) {
      const ur = u.getBoundingClientRect();
      out.urlOver = u.scrollWidth > u.clientWidth + 1 || ur.right > k.right - parseFloat(cs.paddingRight) + 1;
      out.url = u.textContent;
    }
    const cv = box.querySelector('canvas');
    out.modules = 0;
    out.backing = cv ? cv.width : 0;
    out.bitmap = cv ? cv.toDataURL('image/png') : '';
    out.frac = [((b.left * devicePixelRatio) % 1).toFixed(2), ((b.top * devicePixelRatio) % 1).toFixed(2), (box.style.left || '-') + ',' + (box.style.top || '-')];
    box.style.borderRadius = '0';                   // square corners for the pixel scan only
    if (cv) cv.style.borderRadius = '0';
    return out;
  }, opts.sel);
  // the tile only, its rectangle rounded inward to whole device pixels (no card colour at the edges)
  // (cut from a whole-viewport screenshot in device pixels: a clipped screenshot rounds its edges in CSS pixels)
  const s = opts.scale, R = geo.rect;
  const crop = { x: Math.round(R.x * s), y: Math.round(R.y * s) };
  crop.w = Math.round((R.x + R.w) * s) - crop.x;
  crop.h = Math.round((R.y + R.h) * s) - crop.y;
  const m = await measure(page, await page.screenshot(), crop, geo.bitmap);
  const sides = [m.left, m.right, m.top, m.bottom];
  const quiet = Math.max.apply(null, sides) - Math.min.apply(null, sides);
  const mod = m.finder / 7;
  console.log('     ' + label + ': tile ' + geo.tile.toFixed(2) + ' css px (' + m.w + ' device px), quiet zone L' + m.left +
    ' R' + m.right + ' T' + m.top + ' B' + m.bottom + ' device px, module ' + mod.toFixed(2) + ' px' +
    (geo.backing ? ', canvas ' + geo.backing + ' device px' : '') + ', blended edge px ' + m.soft + ', offset ' + geo.frac.join(' '));
  check(m.mismatch === 0, label + ': the screen shows the QR bitmap 1:1 inside its outer pixel ring (' + m.mismatch + ' differing px, found at ' + m.shift.join(',') + ' ' + m.where + ')');
  check(quiet === 0, label + ': quiet zone equal on all 4 sides (spread ' + quiet + ' device px)');
  check(Math.abs(mod - Math.round(mod)) < 0.01 && m.grey === 0, label + ': every module is whole device pixels (' +
    mod.toFixed(2) + ' px, ' + m.grey + ' grey edge px)');
  check(Math.abs(m.left / mod - 4) < 0.6, label + ': quiet zone is 4 modules (' + (m.left / mod).toFixed(2) + ')');
  check(Math.abs(geo.tile - geo.tileH) < 0.01, label + ': the tile is square');
  check(geo.backing === m.w && geo.backing === m.h, label + ': the canvas is drawn 1:1 on device pixels (' + geo.backing + ' vs ' + m.w + 'x' + m.h + ')');
  if (opts.centred) check(Math.abs(geo.cardL - geo.cardR) <= 1, label + ': the tile is centred in its card (' +
    geo.cardL.toFixed(1) + ' / ' + geo.cardR.toFixed(1) + ')');
  if (opts.minTile) check(geo.tile >= opts.minTile, label + ': the tile fills the card (' + geo.tile.toFixed(0) + ' >= ' +
    opts.minTile + ' css px)');
  if ('urlOver' in geo) check(!geo.urlOver, label + ': the address stays inside the card (' + geo.url + ')');
  check(errs.length === 0, label + ': no page errors ' + JSON.stringify(errs));
  await ctx.close();
}

(async () => {
  try {
    link = await startLink();
    await startServer();
    for (let i = 0; i < 50 && !link.got.hello; i++) await sleep(200);
    const owner = link.got.hello && link.got.hello.owner;
    check(/^[0-9a-f]{64}$/.test(owner || ''), 'the tray hello carries the owner token');
    browser = await chromium.launch({ headless: true });   // headless only: never a window on the screen
    const appSel = { qr: '#pr-qr', card: '.app-pair-code', url: '#pr-url' };
    const setupSel = { qr: '#qr', card: '.paircard', url: '#pairurl' };
    const appReady = () => { const s = document.querySelector('#pr-qr canvas'), c = document.getElementById('pr-code');
      return !!(s && c && c.textContent); };
    const setupReady = () => { const s = document.querySelector('#qr canvas'), c = document.getElementById('code');
      return !!(s && c && c.textContent); };
    for (const scale of [1, 1.25, 1.5]) {
      for (const scheme of ['dark', 'light']) {
        for (const vp of [{ width: 960, height: 640 }, { width: 1280, height: 800 }, { width: 760, height: 600 }]) {
          await oneCase('app-pair', BASE + '/app#owner=' + owner + '&view=pair', appReady,
            { viewport: vp, scale, scheme, sel: appSel, centred: true, minTile: vp.width < 820 ? 185 : 240 });
        }
        for (const vp of [{ width: 1280, height: 800 }, { width: 700, height: 900 }]) {
          await oneCase('setup-pair', BASE + '/setup#pair', setupReady, { viewport: vp, scale, scheme, sel: setupSel });
        }
      }
    }
  } catch (e) {
    console.log('FAIL ' + (e && e.stack || e));
    failed++;
  } finally {
    if (browser) await browser.close().catch(() => {});
    kill(server);
    if (link) link.close();
    try { fs.rmSync(DATA, { recursive: true, force: true }); } catch (e) {}
  }
  console.log('screenshots: ' + SHOTS);
  console.log(failed ? 'qr check: ' + failed + ' FAILED' : 'qr check: all passed');
  process.exit(failed ? 1 : 0);
})();
