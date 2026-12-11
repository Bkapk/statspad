// SPDX-License-Identifier: AGPL-3.0-or-later
// The README's demo GIF: about 20 seconds of `statspad demo` (made-up data) on an iPad-sized screen. Home, a swipe
// to System, Media, a question to Statsy, Weather and Today, then back Home. Starts the demo itself on 127.0.0.1.
// Playwright records a video, and ffmpeg turns it into a GIF with one palette (640 px wide, 10 frames a second), starting once Home has its data.
// Needs playwright-core (or playwright) on NODE_PATH, Microsoft Edge or Chrome, and ffmpeg on PATH.
// Usage: node tools/demo_gif.js [OUT=docs/screenshots/demo.gif] [PORT=8796] [THEME=dark]
'use strict';
const { spawn, execFileSync } = require('child_process');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');
let pw;
try { pw = require('playwright-core'); } catch (e) { pw = require('playwright'); }

const repo = path.resolve(__dirname, '..');
const out = path.resolve(process.argv[2] || path.join(repo, 'docs', 'screenshots', 'demo.gif'));
const port = +(process.argv[3] || 8796);
const theme = process.argv[4] === 'light' ? 'light' : 'dark';
const py = fs.existsSync(path.join(repo, '.venv', 'Scripts', 'python.exe')) ? path.join(repo, '.venv', 'Scripts', 'python.exe')
  : fs.existsSync(path.join(repo, '.venv', 'bin', 'python')) ? path.join(repo, '.venv', 'bin', 'python') : 'python';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function up() {
  return new Promise((res) => {
    const r = http.get({ host: '127.0.0.1', port, path: '/hello', timeout: 1500 }, (s) => { s.resume(); res(s.statusCode === 200); });
    r.on('error', () => res(false)); r.on('timeout', () => { r.destroy(); res(false); });
  });
}

// a finger on the page: the dashboard is touch-first, so taps and swipes are touch events
function tap(page, sel) {
  return page.evaluate((s) => {
    const el = typeof s === 'string' ? document.querySelector(s) : null, r = el.getBoundingClientRect();
    const t = new Touch({ identifier: Date.now() % 1000, target: el, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2 });
    el.dispatchEvent(new TouchEvent('touchstart', { touches: [t], changedTouches: [t], bubbles: true, cancelable: true }));
    el.dispatchEvent(new TouchEvent('touchend', { touches: [], changedTouches: [t], bubbles: true, cancelable: true }));
  }, sel);
}
async function swipe(page, from, to) {
  for (let i = 0; i <= 10; i++) {
    const x = from + (to - from) * i / 10;
    await page.evaluate((a) => {
      const el = document.getElementById('pager'), t = new Touch({ identifier: 1, target: el, clientX: a[0], clientY: 420 });
      el.dispatchEvent(new TouchEvent(a[1], { touches: a[1] === 'touchend' ? [] : [t], changedTouches: [t], bubbles: true, cancelable: true }));
    }, [x, i === 0 ? 'touchstart' : i === 10 ? 'touchend' : 'touchmove']);
    await sleep(25);
  }
}
async function go(page, name) {          // the page menu: the dots, then the page
  await tap(page, '#dots'); await sleep(900);
  await tap(page, '.mi[data-p="' + name + '"]');
}

(async () => {
  const work = fs.mkdtempSync(path.join(os.tmpdir(), 'statspad-gif-'));
  const env = Object.assign({}, process.env, { STATSPAD_NO_BROWSER: '1', STATSPAD_KEYRING: 'off', PYTHONUNBUFFERED: '1' });
  const demo = spawn(py, ['-m', 'statspad', 'demo', '--port', String(port)], { cwd: repo, env, windowsHide: true });
  let log = ''; demo.stdout.on('data', (d) => (log += d)); demo.stderr.on('data', (d) => (log += d));
  let b;
  try {
    for (let i = 0; i < 80 && !(await up()); i++) await sleep(250);
    if (!(await up())) throw new Error('the demo did not start:\n' + log);
    b = await pw.chromium.launch({ channel: process.env.STATSPAD_BROWSER || 'msedge', headless: true });
    const size = { width: 1024, height: 768 };
    const t0 = Date.now();                                          // about when the recording starts
    const ctx = await b.newContext({ viewport: size, hasTouch: true, colorScheme: theme, recordVideo: { dir: work, size } });
    const p = await ctx.newPage();
    await p.goto('http://127.0.0.1:' + port + '/?theme=' + theme + '&page=home');
    // the GIF starts on a filled-in Home: connected, stats in, the windows list in
    await p.waitForFunction(() => {
      const st = document.getElementById('status'), s = document.getElementById('t-stats'), w = document.getElementById('t-windows');
      return st && st.textContent === 'Connected' && s && /\d/.test(s.textContent) && w && !/No open windows/.test(w.textContent);
    }, null, { timeout: 15000 });
    await sleep(600);
    const start = (Date.now() - t0) / 1000;
    await sleep(3000);
    await swipe(p, 820, 200); await sleep(2800);                   // System
    await swipe(p, 820, 200); await sleep(2500);                   // Media
    await go(p, 'assistant'); await sleep(1500);
    await p.fill('#ask', 'How hot is my GPU running?'); await sleep(700);
    await tap(p, '#send'); await sleep(4000);
    await go(p, 'weather'); await sleep(3000);
    await go(p, 'today'); await sleep(2500);
    await go(p, 'home'); await sleep(2000);
    const rec = p.video(), video = path.join(work, 'demo.webm');
    await ctx.close();
    await rec.saveAs(video);                                        // waits until the recording is fully written
    const palette = path.join(work, 'palette.png'), vf = 'fps=10,scale=640:-1:flags=lanczos', ss = start.toFixed(2);
    execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-ss', ss, '-i', video, '-vf', vf + ',palettegen=stats_mode=diff', palette]);
    fs.mkdirSync(path.dirname(out), { recursive: true });
    execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-ss', ss, '-i', video, '-i', palette, '-lavfi',
      vf + ' [x]; [x][1:v] paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle', out]);
    console.log('OK: ' + out + ' (' + (fs.statSync(out).size / 1048576).toFixed(1) + ' MB)');
  } finally {
    if (b) await b.close();
    if (process.platform === 'win32') { try { execFileSync('taskkill', ['/PID', String(demo.pid), '/T', '/F'], { stdio: 'ignore' }); } catch (e) {} }
    else demo.kill('SIGINT');
    await sleep(800);
    try { execFileSync(py, ['-c', 'from statspad import demo; demo.sweep()'], { cwd: repo, stdio: 'ignore' }); } catch (e) {}
    fs.rmSync(work, { recursive: true, force: true });
  }
})().catch((e) => { console.error(e); process.exit(1); });
