// SPDX-License-Identifier: AGPL-3.0-or-later
// Voice mode screenshots at 1024x768, dark and light: the Assistant page, then the full-screen orb
// listening, thinking and speaking. Phases are injected into the page's socket (no mic, no PC actions);
// only a Settings patch (captions on) goes to the server, so run it against a test server.
// Usage: STATSPAD_SCREEN_KEY=<key> STATSPAD_SCREEN_ID=<screen id> (a paired test screen) node tools/shot_voice.js "http://127.0.0.1:8796/?x=1" OUTDIR
const { chromium } = require('playwright-core');
(async () => {
  const [url, out] = [process.argv[2], process.argv[3]];
  const b = await chromium.launch({ channel: 'msedge' });
  const p = await b.newPage({ viewport: { width: 1024, height: 768 }, deviceScaleFactor: 1, hasTouch: true });
  const errs = [];
  await p.addInitScript((s) => { try { localStorage.setItem('deck.key', s[0]); localStorage.setItem('deck.sid', s[1]); } catch (e) {} },
    [process.env.STATSPAD_SCREEN_KEY || '', process.env.STATSPAD_SCREEN_ID || '']);
  await p.addInitScript(() => { const o = WebSocket.prototype.send; WebSocket.prototype.send = function (d) { window.__ws = this; return o.call(this, d); }; });
  p.on('pageerror', e => errs.push(e.message));
  p.on('console', m => m.type() === 'error' && errs.push(m.text()));
  const tap = sel => p.evaluate(s => {
    const el = document.querySelector(s), t = new Touch({ identifier: 5, target: el, clientX: 1, clientY: 1 });
    el.dispatchEvent(new TouchEvent('touchstart', { touches: [t], changedTouches: [t], bubbles: true, cancelable: true }));
    el.dispatchEvent(new TouchEvent('touchend', { touches: [], changedTouches: [t], bubbles: true, cancelable: true }));
  }, sel);
  const inject = m => p.evaluate(m => { m.at = Date.now() / 1000; window.__ws.onmessage({ data: JSON.stringify(m) }); }, m);
  for (const th of ['dark', 'light']) {
    await p.goto(url + '&theme=' + th + '&page=assistant');
    await p.waitForTimeout(3000);
    await p.evaluate(() => window.__ws.send(JSON.stringify({ type: 'settings', patch: { voice: { captions: true } } })));
    await p.waitForTimeout(500);
    await p.screenshot({ path: out + '/assistant-' + th + '.png' });
    await tap('#vmbtn');
    await tap('#vmmode i[data-v="conv"]');
    await p.waitForTimeout(400);
    await p.screenshot({ path: out + '/voice-idle-' + th + '.png' });
    await inject({ type: 'conv', on: true, phase: 'listening', turns: 0 });
    for (let i = 0; i < 6; i++) { await inject({ type: 'voice_level', level: 0.55, conv: true }); await p.waitForTimeout(60); }
    await p.waitForTimeout(250);
    await p.screenshot({ path: out + '/voice-listening-' + th + '.png' });
    await inject({ type: 'conv', on: true, phase: 'thinking', turns: 1, heard: 'What’s on my list today?' });
    await p.waitForTimeout(500);
    await p.screenshot({ path: out + '/voice-thinking-' + th + '.png' });
    await inject({ type: 'conv', on: true, phase: 'speaking', turns: 1, heard: 'What’s on my list today?', reply: 'Two things today: renew the domain and call your accountant. Nothing on the calendar until four.' });
    await p.waitForTimeout(600);
    await p.screenshot({ path: out + '/voice-speaking-' + th + '.png' });
    const st = await p.evaluate(() => ({ cls: document.getElementById('vm').className, st: document.getElementById('vmst').textContent,
      hint: document.getElementById('vmhint').textContent, cap: document.getElementById('vmcap').textContent,
      stop: getComputedStyle(document.getElementById('vmstop')).display }));
    console.log(th, JSON.stringify(st));
    await inject({ type: 'conv', on: false, phase: 'off', turns: 1, reason: 'idle' });
    await p.waitForTimeout(300);
    console.log(th, 'after off', await p.evaluate(() => [document.getElementById('vm').className, document.getElementById('vmhint').textContent]));
    await tap('#vmx');
    console.log(th, 'after close', await p.evaluate(() => document.getElementById('vm').className || '(hidden)'));
  }
  console.log('errors:', JSON.stringify(errs));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
