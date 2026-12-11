// SPDX-License-Identifier: AGPL-3.0-or-later
// Screenshots of every page in dark and light at 1024x768 against a running server,
// plus the island expanded and the menu open. Clicks are not sent to PC actions.
// Usage: STATSPAD_SCREEN_KEY=<key> STATSPAD_SCREEN_ID=<screen id> (a paired test screen) node tools/shot.js "http://127.0.0.1:8791/?x=1" OUTDIR
const { chromium } = require('playwright-core');
const PAGES = ['home', 'system', 'media', 'assistant', 'usage', 'weather', 'markets', 'today', 'clock', 'remote', 'settings'];
(async () => {
  const [url, out] = [process.argv[2], process.argv[3]];
  const b = await chromium.launch({ channel: 'msedge' });
  const p = await b.newPage({ viewport: { width: 1024, height: 768 }, deviceScaleFactor: 1, hasTouch: true });
  const errs = [];
  await p.addInitScript((s) => { try { localStorage.setItem('deck.key', s[0]); localStorage.setItem('deck.sid', s[1]); } catch (e) {} },
    [process.env.STATSPAD_SCREEN_KEY || '', process.env.STATSPAD_SCREEN_ID || '']);
  // record what the page sends, to check Remote batching without a real mouse (the test server uses STATSPAD_FAKE_PC)
  await p.addInitScript(() => { const o = WebSocket.prototype.send; window.__sent = []; WebSocket.prototype.send = function (d) { window.__sent.push([Date.now(), d]); return o.call(this, d); }; });
  p.on('pageerror', e => errs.push(e.message));
  p.on('console', m => m.type() === 'error' && errs.push(m.text()));
  const shots = [];
  for (const pg of PAGES) { shots.push([pg, '&page=' + pg]); }
  shots.push(['island', '&page=home&island=1'], ['menu', '&page=weather&menu=1']);
  for (const th of ['dark', 'light']) {
    for (const [name, q] of shots) {
      await p.goto(url + '&theme=' + th + q);
      await p.waitForTimeout(name === 'markets' || name === 'weather' ? 6000 : 3500);
      const st = await p.evaluate(() => ({
        status: document.getElementById('status').textContent,
        title: document.getElementById('host').textContent,
        overflowX: document.documentElement.scrollWidth > 1024,
        cls: document.documentElement.className
      }));
      console.log(th, name, JSON.stringify(st));
      await p.screenshot({ path: out + '/' + name + '-' + th + '.png' });
      if (name === 'home') {
        // fit: every tile inside #bento and no tile clipping its own content
        const fit = await p.evaluate(() => {
          const b = document.getElementById('bento').getBoundingClientRect(), bad = [];
          [].forEach.call(document.querySelectorAll('#bento .bt'), el => {
            const r = el.getBoundingClientRect();
            if (r.left < b.left - 1 || r.right > b.right + 1 || r.top < b.top - 1 || r.bottom > b.bottom + 1) bad.push(el.id + ' outside');
            [].forEach.call(el.querySelectorAll('*'), c => {
              const q = c.getBoundingClientRect();
              if (q.width && (q.bottom > r.bottom + 1 || q.right > r.right + 1) && getComputedStyle(c).position !== 'fixed') bad.push(el.id + ' ' + c.tagName + '.' + c.className);
            });
          });
          return { tiles: document.querySelectorAll('#bento .bt').length, bottom: Math.round(b.bottom), bad: bad.slice(0, 12) };
        });
        console.log(th, 'home fit', JSON.stringify(fit));
        // audio sheet: tap the audio tile
        await p.evaluate(() => {
          const el = document.querySelector('#t-audio .tw');
          const touch = new Touch({ identifier: 9, target: el, clientX: 1, clientY: 1 });
          el.dispatchEvent(new TouchEvent('touchstart', { touches: [touch], changedTouches: [touch], bubbles: true, cancelable: true }));
          el.dispatchEvent(new TouchEvent('touchend', { touches: [], changedTouches: [touch], bubbles: true, cancelable: true }));
        });
        await p.waitForTimeout(1200);
        console.log(th, 'audio sheet', await p.evaluate(() => document.getElementById('det').className + ' ' + document.querySelectorAll('#detc .ao').length + ' outputs'));
        await p.screenshot({ path: out + '/audio-sheet-' + th + '.png' });
      }
      if (name === 'home') {
        await p.evaluate(() => { const el = document.getElementById('pill'), t = new Touch({ identifier: 8, target: el, clientX: 900, clientY: 20 });
          el.dispatchEvent(new TouchEvent('touchstart', { touches: [t], changedTouches: [t], bubbles: true, cancelable: true }));
          el.dispatchEvent(new TouchEvent('touchend', { touches: [], changedTouches: [t], bubbles: true, cancelable: true })); });
        await p.waitForTimeout(2500);
        console.log(th, 'connection popover', JSON.stringify(await p.evaluate(() => [].map.call(document.querySelectorAll('#connv .cnr'), r => r.textContent))));
        await p.screenshot({ path: out + '/connection-' + th + '.png' });
      }
      if (name === 'system') {
        console.log(th, 'gpu', JSON.stringify(await p.evaluate(() => [document.getElementById('gpu').textContent, document.getElementById('gput').textContent, document.getElementById('gpum').textContent])));
      }
      if (name === 'remote') {
        const r = await p.evaluate(() => new Promise(res => {
          const pad = document.getElementById('rpad'), sw = document.getElementById('rsw');
          function tt(el, type, pts) {
            const ts = pts.map((q, i) => new Touch({ identifier: 20 + i, target: el, clientX: q[0], clientY: q[1] }));
            el.dispatchEvent(new TouchEvent(type, { touches: type === 'touchend' ? [] : ts, changedTouches: ts, bubbles: true, cancelable: true }));
          }
          tt(sw, 'touchstart', [[990, 100]]); tt(sw, 'touchend', [[990, 100]]);
          setTimeout(() => {
            const on = document.documentElement.className.indexOf('ron') !== -1, n0 = window.__sent.length;
            let x = 300, i = 0;
            tt(pad, 'touchstart', [[x, 300]]);
            const iv = setInterval(() => { x += 8; tt(pad, 'touchmove', [[x, 300]]); if (++i === 60) { clearInterval(iv); tt(pad, 'touchend', [[x, 300]]);
              // tap, then two-finger tap
              setTimeout(() => { tt(pad, 'touchstart', [[400, 400]]); tt(pad, 'touchend', [[400, 400]]);
                tt(pad, 'touchstart', [[400, 400], [460, 400]]); tt(pad, 'touchend', [[400, 400], [460, 400]]);
                setTimeout(() => {
                  const out = window.__sent.slice(n0).map(e => [e[0], JSON.parse(e[1])]).filter(e => e[1].type === 'remote');
                  const mv = out.filter(e => e[1].op === 'move'), gaps = [];
                  for (let k = 1; k < mv.length; k++) gaps.push(mv[k][0] - mv[k - 1][0]);
                  res({ on, sub: document.getElementById('rsub').textContent, moves: mv.length, sumDx: mv.reduce((a, e) => a + e[1].dx, 0),
                    minGap: Math.min.apply(null, gaps), clicks: out.filter(e => e[1].op === 'click').map(e => e[1].button), badge: getComputedStyle(document.getElementById('rbadge')).display });
                }, 600);
              }, 200); } }, 16);
          }, 800);
        }));
        console.log(th, 'remote', JSON.stringify(r));
        await p.screenshot({ path: out + '/remote-on-' + th + '.png' });
        await p.evaluate(() => { const sw = document.getElementById('rsw'), t = new Touch({ identifier: 30, target: sw, clientX: 990, clientY: 100 });
          sw.dispatchEvent(new TouchEvent('touchstart', { touches: [t], changedTouches: [t], bubbles: true, cancelable: true }));
          sw.dispatchEvent(new TouchEvent('touchend', { touches: [], changedTouches: [t], bubbles: true, cancelable: true })); });
        await p.waitForTimeout(800);
        console.log(th, 'remote after off', await p.evaluate(() => document.getElementById('rsub').textContent));
      }
      if (name === 'settings') {
        await p.evaluate(() => { const e = document.getElementById('bprev'); e.scrollIntoView(); var s = e; while (s && s.scrollTop === 0) s = s.parentNode; if (s) s.scrollTop -= 70; });
        await p.waitForTimeout(400);
        await p.screenshot({ path: out + '/settings-home-' + th + '.png' });
      }
    }
  }
  // swipe: touch drag from right to left on home should move to the next page
  await p.goto(url + '&theme=dark&page=home');
  await p.waitForTimeout(2500);
  const moved = await p.evaluate(() => new Promise(res => {
    const el = document.getElementById('pager');
    function t(type, x) {
      const touch = new Touch({ identifier: 1, target: el, clientX: x, clientY: 400 });
      el.dispatchEvent(new TouchEvent(type, { touches: type === 'touchend' ? [] : [touch], changedTouches: [touch], bubbles: true, cancelable: true }));
    }
    t('touchstart', 800); t('touchmove', 700); t('touchmove', 500); t('touchmove', 300); t('touchend', 300);
    setTimeout(() => res(document.getElementById('host').textContent), 600);
  }));
  console.log('after swipe left, title =', moved);
  // island: tap opens, second tap goes to AI Usage
  const isl = await p.evaluate(() => new Promise(res => {
    const el = document.getElementById('island'), r = [];
    function tap() {
      const touch = new Touch({ identifier: 2, target: el, clientX: 512, clientY: 20 });
      el.dispatchEvent(new TouchEvent('touchstart', { touches: [touch], changedTouches: [touch], bubbles: true, cancelable: true }));
      el.dispatchEvent(new TouchEvent('touchend', { touches: [], changedTouches: [touch], bubbles: true, cancelable: true }));
    }
    tap(); r.push(document.documentElement.className.indexOf('isl-open') !== -1);
    setTimeout(() => { tap(); setTimeout(() => { r.push(document.getElementById('host').textContent); res(r); }, 500); }, 300);
  }));
  console.log('island tap1 open, tap2 title =', JSON.stringify(isl));
  // menu: dots open it, tapping Markets goes there
  const menu = await p.evaluate(() => new Promise(res => {
    function tap(el) {
      const touch = new Touch({ identifier: 3, target: el, clientX: 1, clientY: 1 });
      el.dispatchEvent(new TouchEvent('touchstart', { touches: [touch], changedTouches: [touch], bubbles: true, cancelable: true }));
      el.dispatchEvent(new TouchEvent('touchend', { touches: [], changedTouches: [touch], bubbles: true, cancelable: true }));
    }
    tap(document.getElementById('dots'));
    const open = document.getElementById('menu').className;
    tap(document.querySelector('.mi[data-p="markets"]'));
    setTimeout(() => res([open, document.getElementById('host').textContent]), 500);
  }));
  console.log('menu open, after pick =', JSON.stringify(menu));
  console.log('errors:', JSON.stringify(errs));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
