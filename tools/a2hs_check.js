// SPDX-License-Identifier: AGPL-3.0-or-later
// Headless: the Add to Home Screen banner, guide and install-first pairing (web/index.html, "Add to Home Screen").
// Fakes each browser by its user agent (and navigator.standalone / maxTouchPoints / beforeinstallprompt) against the
// demo server on a dev port (8795), and checks:
//  1. a desktop browser, an installed app (standalone) and ?a2hs=0 show nothing
//  2. a paired iPad / iPhone / Android tab: the guide once (deck.a2hs.seen), then only the banner; the steps fit
//     the browser (iPadOS 13+ list, iOS 9 icon row, iPhone bottom bar, Android ⋮, iOS Chrome)
//  3. the banner: Home keeps room for it (no tile under it), the page dots hide, x hides it until the next launch
//  4. an unpaired iPhone or iPad opened from the pairing address (/p): "Pair from the Home Screen", the address
//     becomes /, "Got it" and "Pair in Safari instead" lead to the normal pairing sheet
//  5. Android with beforeinstallprompt (HTTPS later): one Install button calls prompt()
//  6. a plain visit to / (?demo=1, so the demo doesn't pair it) on an unpaired iPhone or iPad gets the normal pairing sheet, not the install-first one
//  7. keyboard: every control in the banner and both guides is a real button; focus moves into the guide, Tab
//     stays inside it, Enter works, and focus goes back to what opened it
// Shots of each state go to the folder given as the second argument (optional).
// Usage (from the repo): NODE_PATH=<folder with playwright-core> node tools/a2hs_check.js [python] [shot folder]
const { chromium } = require('playwright-core');
const fs = require('fs'), path = require('path'), cp = require('child_process'), http = require('http');

const REPO = path.join(__dirname, '..');
const PY = process.argv[2] || path.join(REPO, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const SHOTS = process.argv[3] || '';
const PORT = 8795;
let failed = 0;
function check(ok, what) { console.log((ok ? 'PASS ' : 'FAIL ') + what); if (!ok) { failed++; } }
const sleep = ms => new Promise(r => setTimeout(r, ms));
const up = () => new Promise(res => { const r = http.get({ host: '127.0.0.1', port: PORT, path: '/hello', timeout: 1500 }, s => { s.resume(); res(s.statusCode === 200); }); r.on('error', () => res(false)); r.on('timeout', () => { r.destroy(); res(false); }); });
const door = p => new Promise((res, rej) => http.get({ host: '127.0.0.1', port: PORT, path: p }, s => { s.resume(); res(s.headers.location); }).on('error', rej));

const UA = {
  ipados: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Safari/605.1.15',
  ipad9: 'Mozilla/5.0 (iPad; CPU OS 9_3_5 like Mac OS X) AppleWebKit/601.1.46 (KHTML, like Gecko) Version/9.0 Mobile/13G36 Safari/601.1',
  iphone: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 Mobile/15E148 Safari/604.1',
  crios: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1',
  android: 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36',
};
const DEV = {
  tablet: { width: 1180, height: 820 }, mini: { width: 768, height: 1024 }, phone: { width: 390, height: 844 },
  android: { width: 412, height: 915 }, desktop: { width: 1440, height: 900 },
};

async function page(browser, o) {
  const ctx = await browser.newContext({ viewport: DEV[o.dev], deviceScaleFactor: 2, hasTouch: o.dev !== 'desktop',
    userAgent: o.ua ? UA[o.ua] : undefined, colorScheme: o.theme || 'dark' });
  await ctx.addInitScript(f => {
    if (f.touch) { Object.defineProperty(Navigator.prototype, 'maxTouchPoints', { get: () => 5 }); }
    if (f.standalone) { Object.defineProperty(Navigator.prototype, 'standalone', { get: () => true }); }
    window.__prompted = 0;
    if (f.bip) {
      addEventListener('load', () => setTimeout(() => {
        const e = new Event('beforeinstallprompt', { cancelable: true });
        e.prompt = () => { window.__prompted++; }; e.userChoice = Promise.resolve({ outcome: 'accepted' });
        dispatchEvent(e);
      }, 300));
    }
  }, { touch: o.ua === 'ipados', standalone: !!o.standalone, bip: !!o.bip });
  const pg = await ctx.newPage();
  pg.errs = [];
  pg.on('pageerror', e => pg.errs.push(e.message));
  await pg.route(/:(8765|879\d)\//, r => (new URL(r.request().url()).port === String(PORT) ? r.continue() : r.abort()));
  return { ctx, pg };
}
const focus = pg => pg.evaluate(() => { const a = document.activeElement; return a ? { tag: a.tagName, tap: a.getAttribute('data-tap') || '', text: (a.textContent || a.getAttribute('aria-label') || '').trim(), inSheet: !!(a.closest && a.closest('#detc')), inBanner: !!(a.closest && a.closest('#a2b')) } : {}; });
const ctrls = pg => pg.evaluate(() => Array.prototype.map.call(document.querySelectorAll('#detc [data-tap], #a2b [data-tap]'), e => e.tagName + (e.tabIndex >= 0 ? '' : '(no tab)')));
async function key(pg, k) { await pg.keyboard.press(k); await sleep(350); }
const state = pg => pg.evaluate(() => {
  const vis = el => !!el && el.getBoundingClientRect().height > 0 && getComputedStyle(el).display !== 'none';
  const b = document.getElementById('a2b'), det = document.getElementById('det'), c = document.getElementById('detc');
  const tiles = Array.prototype.slice.call(document.querySelectorAll('#bentoi .bt')).map(t => t.getBoundingClientRect());
  const br = b.getBoundingClientRect();
  return {
    banner: vis(b), bannerTop: Math.round(br.top), bannerL: Math.round(br.left), bannerR: Math.round(br.right),
    tilesBottom: Math.round(Math.max.apply(null, tiles.map(r => r.bottom).concat([0]))),
    dotsHidden: getComputedStyle(document.getElementById('dots')).visibility === 'hidden',
    sheet: det.className === 'show' && c.className.indexOf('sh-a2') >= 0 ? (c.querySelector('h2') || {}).textContent : '',
    steps: Array.prototype.map.call(c.querySelectorAll('.a2st .tx'), s => s.childNodes[0].textContent),
    pics: Array.prototype.map.call(c.querySelectorAll('.a2st .il > div'), d => d.className.split(' ')[0]),
    note: !!c.querySelector('.a2note'), inst: !!c.querySelector('.a2inst'),
    sheetFits: c.getBoundingClientRect().bottom <= innerHeight + 1 && c.getBoundingClientRect().top >= -1,
    sheetInside: Array.prototype.every.call(c.querySelectorAll('*'), el => { const r = el.getBoundingClientRect(), b = c.getBoundingClientRect(); return !r.width || (r.left >= b.left - 0.5 && r.right <= b.right + 0.5); }),
    sheetScrolls: c.scrollHeight > c.clientHeight + 1, sheetW: Math.round(c.getBoundingClientRect().width),
    pair: document.getElementById('sheet').className, path: location.pathname + location.search,
    seen: localStorage.getItem('deck.a2hs.seen'), vw: innerWidth, sw: document.documentElement.scrollWidth,
    theme: document.getElementById('tcolor').getAttribute('content'),
  };
});
async function shot(pg, name) { if (SHOTS) { await pg.screenshot({ path: path.join(SHOTS, name + '.png') }); } }
async function tap(pg, sel) { await pg.click(sel); await sleep(450); }

(async () => {
  if (SHOTS) { fs.mkdirSync(SHOTS, { recursive: true }); }
  const env = Object.assign({}, process.env, { STATSPAD_NO_BROWSER: '1', STATSPAD_KEYRING: 'off', PYTHONIOENCODING: 'utf-8' });
  const srv = cp.spawn(PY, ['-m', 'statspad', 'demo', '--port', String(PORT)], { cwd: REPO, env, windowsHide: true });
  let browser = null;
  try {
    for (let i = 0; i < 120 && !(await up()); i++) { await sleep(250); }
    browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME || undefined });
    const home = async (q) => 'http://127.0.0.1:' + PORT + (await door('/?page=home' + (q || '')));

    // 1. nothing for desktop, an installed app, or ?a2hs=0
    for (const [label, o, q] of [['desktop browser', { dev: 'desktop' }, ''], ['installed iPhone app (standalone)', { dev: 'phone', ua: 'iphone', standalone: true }, ''],
      ['iPad tab with ?a2hs=0', { dev: 'tablet', ua: 'ipados' }, '&a2hs=0']]) {
      const { ctx, pg } = await page(browser, o);
      await pg.goto(await home(q)); await sleep(1500);
      const s = await state(pg);
      check(!s.banner && !s.sheet, label + ': no banner, no guide');
      if (label === 'desktop browser') { await shot(pg, 'a2-00-desktop-none'); }
      check(!pg.errs.length, label + ': no page errors ' + pg.errs.join(' | '));
      await ctx.close();
    }

    // 2 + 3. paired tabs: guide once, then the banner
    const CASES = [
      ['ipad', { dev: 'tablet', ua: 'ipados' }, ['Tap Share', 'Tap Add to Home Screen', 'Tap Add'], ['bar', 'row', 'nav']],
      ['ipad-ios9', { dev: 'mini', ua: 'ipad9' }, ['Tap Share', 'Tap Add to Home Screen', 'Tap Add'], ['bar', 'grid', 'nav']],
      ['iphone', { dev: 'phone', ua: 'iphone' }, ['Tap Share', 'Tap Add to Home Screen', 'Tap Add'], ['bar', 'row', 'nav']],
      ['iphone-chrome', { dev: 'phone', ua: 'crios' }, ['Tap Share', 'Tap Add to Home Screen', 'Tap Add'], ['row', 'nav']],
      ['android', { dev: 'android', ua: 'android' }, ['Tap ⋮', 'Tap Add to Home screen', 'Tap Add'], ['bar', 'row', 'nav']],
    ];
    for (const [name, o, steps, pics] of CASES) {
      for (const theme of ['dark', 'light']) {
        const { ctx, pg } = await page(browser, Object.assign({ theme }, o));
        await pg.goto(await home('&theme=' + theme)); await sleep(1800);
        let s = await state(pg);
        check(/Home (S|s)creen/.test(s.sheet), `${name} ${theme}: the guide opens on the first launch ("${s.sheet}")`);
        check(JSON.stringify(s.steps) === JSON.stringify(steps), `${name} ${theme}: steps ${JSON.stringify(s.steps)}`);
        check(JSON.stringify(s.pics) === JSON.stringify(pics), `${name} ${theme}: pictures ${JSON.stringify(s.pics)}`);
        check(s.note === (o.ua !== 'android'), `${name} ${theme}: "You'll pair once more" note ${s.note ? 'shown' : 'not shown'}`);
        check(s.sheetFits && s.sheetInside, `${name} ${theme}: the guide fits the screen, nothing sticks out (scrolls: ${s.sheetScrolls}, ${s.sheetW} px wide)`);
        check(!s.banner, `${name} ${theme}: no banner under the guide`);
        check(s.seen === '1' && s.path === '/', `${name} ${theme}: seen is saved and the address is / (${s.path})`);
        check(s.theme === (theme === 'light' ? '#f2f2f7' : '#000000'), `${name} ${theme}: theme-color ${s.theme}`);
        await shot(pg, `a2-${name}-guide-${theme}`);
        await tap(pg, '#detc .pbtn');
        s = await state(pg);
        check(s.banner && !s.sheet, `${name} ${theme}: Done closes the guide, the banner shows`);
        check(s.bannerL >= 0 && s.bannerR <= s.vw && s.sw <= s.vw, `${name} ${theme}: banner on screen (${s.bannerL}-${s.bannerR} of ${s.vw})`);
        check(s.tilesBottom <= s.bannerTop || s.tilesBottom > s.bannerTop + 80, `${name} ${theme}: no Home tile under the banner (tiles end ${s.tilesBottom}, banner top ${s.bannerTop})`);
        check(s.dotsHidden, `${name} ${theme}: page dots hidden while the banner shows`);
        await shot(pg, `a2-${name}-banner-${theme}`);
        if (theme === 'dark') {
          await tap(pg, '#a2b .a2how');
          s = await state(pg);
          check(/Home (S|s)creen/.test(s.sheet), `${name}: Show me how opens the guide again`);
          await tap(pg, '#detc [data-tap=detclose]');
          await tap(pg, '#a2x');
          s = await state(pg);
          check(!s.banner && !s.dotsHidden, `${name}: x hides the banner, the dots are back`);
          await pg.reload(); await sleep(1500);
          s = await state(pg);
          check(!s.banner, `${name}: hidden again after a reload in the same launch`);
          const p2 = await ctx.newPage(); p2.errs = []; p2.on('pageerror', e => p2.errs.push(e.message));
          await p2.goto(await home()); await sleep(1500);
          s = await state(p2);
          check(s.banner && !s.sheet, `${name}: next launch shows the banner and not the guide`);
          check(!p2.errs.length, `${name}: no page errors on the next launch ${p2.errs.join(' | ')}`);
        }
        check(!pg.errs.length, `${name} ${theme}: no page errors ${pg.errs.join(' | ')}`);
        await ctx.close();
      }
    }

    // 4. unpaired iPhone / iPad from the pairing address
    for (const [name, o, theme] of [['ipad', { dev: 'tablet', ua: 'ipados' }, 'light'], ['iphone', { dev: 'phone', ua: 'iphone' }, 'dark'], ['ipad-ios9', { dev: 'mini', ua: 'ipad9' }, 'dark']]) {
      const { ctx, pg } = await page(browser, Object.assign({ theme }, o));
      await pg.goto('http://127.0.0.1:' + PORT + '/p?theme=' + theme); await sleep(1500);
      let s = await state(pg);
      check(s.sheet === 'Pair from the Home Screen' && s.steps.length === 4, `unpaired ${name}: "Pair from the Home Screen", 4 steps`);
      check(s.path === '/', `unpaired ${name}: the address is / before any steps (${s.path})`);
      check(s.sheetFits && s.sheetInside, `unpaired ${name}: the sheet fits, nothing sticks out (scrolls: ${s.sheetScrolls})`);
      await shot(pg, `a2-${name}-pairfirst-${theme}`);
      await tap(pg, '#detc .pbtn');
      s = await state(pg);
      check(!s.sheet && /pair/.test(s.pair), `unpaired ${name}: Got it leads to the pairing sheet`);
      check(!s.banner, `unpaired ${name}: no banner over the pairing sheet`);
      await ctx.close();
      const b = await page(browser, Object.assign({ theme }, o));
      await b.pg.goto('http://127.0.0.1:' + PORT + '/p'); await sleep(1500);
      await tap(b.pg, '#detc .lk');
      s = await state(b.pg);
      check(!s.sheet && /pair/.test(s.pair), `unpaired ${name}: Pair in Safari instead leads to the pairing sheet`);
      check(!pg.errs.length && !b.pg.errs.length, `unpaired ${name}: no page errors ${pg.errs.concat(b.pg.errs).join(' | ')}`);
      await b.ctx.close();
    }
    // an unpaired Android tab pairs as before (its shortcut likely shares Chrome's storage)
    {
      const { ctx, pg } = await page(browser, { dev: 'android', ua: 'android' });
      await pg.goto('http://127.0.0.1:' + PORT + '/p'); await sleep(1500);
      const s = await state(pg);
      check(!s.sheet && /pair/.test(s.pair) && !s.banner, 'unpaired Android: the normal pairing sheet, no banner over it');
      await ctx.close();
    }

    // 5. beforeinstallprompt: one Install button
    {
      const { ctx, pg } = await page(browser, { dev: 'android', ua: 'android', bip: true, theme: 'light' });
      await pg.goto(await home('&theme=light')); await sleep(1800);
      await tap(pg, '#detc .pbtn');          // the first-launch guide (opened before the event)
      await tap(pg, '#a2b .a2how');
      let s = await state(pg);
      check(s.sheet === 'Install Statspad' && s.inst && !s.steps.length, 'Android with beforeinstallprompt: one Install button');
      await shot(pg, 'a2-android-install-light');
      await tap(pg, '#detc .a2inst');
      check(await pg.evaluate(() => window.__prompted) === 1, 'Install calls prompt()');
      await ctx.close();
    }

    // 6. a plain visit, each in a fresh context: normal pairing; /p in a fresh context: install-first
    for (const [name, o] of [['iphone', { dev: 'phone', ua: 'iphone' }], ['ipad', { dev: 'tablet', ua: 'ipados' }]]) {
      for (const [where, want] of [['/?demo=1', false], ['/p', true]]) {  // ?demo=1: the demo server pairs a plain / on loopback by itself
        const { ctx, pg } = await page(browser, o);
        await pg.goto('http://127.0.0.1:' + PORT + where); await sleep(1500);
        const s = await state(pg);
        if (want) { check(s.sheet === 'Pair from the Home Screen', `fresh unpaired ${name} at ${where}: "Pair from the Home Screen"`); }
        else { check(!s.sheet && /pair/.test(s.pair), `fresh unpaired ${name} at ${where}: the normal pairing sheet, no install-first sheet ("${s.sheet}")`); }
        check(!pg.errs.length, `fresh unpaired ${name} at ${where}: no page errors ${pg.errs.join(' | ')}`);
        await ctx.close();
      }
    }

    // 7. keyboard, route A: the paired guide and the banner
    {
      const { ctx, pg } = await page(browser, { dev: 'phone', ua: 'iphone' });
      await pg.goto(await home()); await sleep(1800);
      check((await ctrls(pg)).every(c => c === 'BUTTON'), 'keyboard: banner and guide controls are buttons in the tab order ' + JSON.stringify(await ctrls(pg)));
      let f = await focus(pg);
      check(f.inSheet && f.tag === 'BUTTON', `keyboard: focus moves into the guide when it opens (${f.text})`);
      const ring = () => pg.evaluate(() => getComputedStyle(document.activeElement).outlineStyle);
      check(await ring() === 'none', 'keyboard: no focus ring when the guide opens by itself');
      const seen = [];
      for (let i = 0; i < 4; i++) { await key(pg, 'Tab'); f = await focus(pg); seen.push(f.text); if (!f.inSheet) { break; } }
      check(await ring() === 'solid', 'keyboard: the focus ring shows after Tab');
      check(seen.length === 4 && seen.indexOf('Done') >= 0 && seen.indexOf('Close') >= 0, 'keyboard: Tab stays inside the guide ' + JSON.stringify(seen));
      while ((await focus(pg)).text !== 'Done') { await key(pg, 'Tab'); }
      await key(pg, 'Enter');
      let s = await state(pg);
      check(!s.sheet && s.banner, 'keyboard: Enter on Done closes the guide, the banner shows');
      await pg.focus('#a2b .a2how'); await key(pg, 'Enter');
      s = await state(pg); f = await focus(pg);
      check(/Home Screen/.test(s.sheet) && f.inSheet, 'keyboard: Enter on Show me how opens the guide, focus inside it');
      while ((await focus(pg)).text !== 'Close') { await key(pg, 'Tab'); }
      await key(pg, 'Enter');
      s = await state(pg); f = await focus(pg);
      check(!s.sheet && f.inBanner && f.tap === 'a2how', `keyboard: Enter on Close closes it, focus back on Show me how (${f.text})`);
      await key(pg, 'Tab'); f = await focus(pg);
      check(f.tap === 'a2x', `keyboard: Tab reaches the banner close button (${f.text})`);
      await key(pg, 'Enter');
      s = await state(pg);
      check(!s.banner, 'keyboard: Enter on the banner close button hides it');
      check(!pg.errs.length, 'keyboard route A: no page errors ' + pg.errs.join(' | '));
      await ctx.close();
    }
    // 7. keyboard, route B: install-first pairing
    for (const [btn, label] of [['a2safari', 'Pair in Safari instead'], ['detclose-ok', 'Got it']]) {
      const { ctx, pg } = await page(browser, { dev: 'tablet', ua: 'ipados' });
      await pg.goto('http://127.0.0.1:' + PORT + '/p'); await sleep(1500);
      check((await ctrls(pg)).every(c => c === 'BUTTON'), `keyboard B (${label}): every control is a button ` + JSON.stringify(await ctrls(pg)));
      let f = await focus(pg);
      check(f.inSheet, `keyboard B (${label}): focus moves into the sheet (${f.text})`);
      await key(pg, 'Shift+Tab'); f = await focus(pg);
      check(f.inSheet, `keyboard B (${label}): Shift+Tab wraps inside the sheet (${f.text})`);
      let n = 0;
      while ((await focus(pg)).text.indexOf(label) !== 0 && n++ < 6) { await key(pg, 'Tab'); }
      await key(pg, 'Enter'); await sleep(300);
      const s = await state(pg);
      check(!s.sheet && /pair/.test(s.pair), `keyboard B: Enter on ${label} leads to the pairing sheet`);
      check(!pg.errs.length, `keyboard B (${label}): no page errors ${pg.errs.join(' | ')}`);
      await ctx.close();
    }
  } catch (e) {
    console.log('FAIL ' + (e && e.stack || e)); failed++;
  } finally {
    if (browser) { await browser.close(); }
    try { cp.execFileSync('taskkill', ['/PID', String(srv.pid), '/T', '/F'], { stdio: 'ignore' }); } catch (e) { try { srv.kill(); } catch (e2) {} }
    await sleep(800);
    try { cp.execFileSync(PY, ['-c', 'from statspad import demo; demo.sweep()'], { cwd: REPO, stdio: 'ignore' }); } catch (e) {}
  }
  console.log(failed ? failed + ' FAILED' : 'all passed');
  process.exit(failed ? 1 : 0);
})();
