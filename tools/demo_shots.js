// SPDX-License-Identifier: AGPL-3.0-or-later
// The screenshots in docs/screenshots: every dashboard page and every setup step, dark and light, at iPad landscape,
// iPad portrait and laptop sizes, all from `statspad demo` (made-up data, the demo PC's made-up 192.168.1.50
// address). Starts the demo itself, twice: once set up (the pages), once with --setup (the setup steps).
// Fails if this PC's name or one of its real addresses shows on any page.
// Needs playwright-core (or playwright) on NODE_PATH and Microsoft Edge or Chrome.
// Usage: node tools/demo_shots.js [OUTDIR=docs/screenshots] [PORT=8796]
'use strict';
const { spawn, execFileSync } = require('child_process');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');
let pw;
try { pw = require('playwright-core'); } catch (e) { pw = require('playwright'); }

const repo = path.resolve(__dirname, '..');
const out = path.resolve(process.argv[2] || path.join(repo, 'docs', 'screenshots'));
const port = +(process.argv[3] || 8796);
const py = fs.existsSync(path.join(repo, '.venv', 'Scripts', 'python.exe')) ? path.join(repo, '.venv', 'Scripts', 'python.exe')
  : fs.existsSync(path.join(repo, '.venv', 'bin', 'python')) ? path.join(repo, '.venv', 'bin', 'python') : 'python';
const PAGES = ['home', 'system', 'media', 'assistant', 'usage', 'weather', 'markets', 'today', 'clock', 'remote', 'settings'];
const SIZES = { 'ipad-landscape': [1024, 768], 'ipad-portrait': [768, 1024], laptop: [1440, 900] };
const STEPS = ['welcome', 'modules', 'connect', 'pair', 'done'];
const IPAD_UA = 'Mozilla/5.0 (iPad; CPU OS 12_5_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/12.1.2 Mobile/15E148 Safari/604.1';
// what must never show: this PC's name and its own addresses (the demo shows only made-up ones)
const real = [os.hostname()].concat([].concat.apply([], Object.values(os.networkInterfaces()))
  .filter((a) => a.family === 'IPv4' && !a.internal).map((a) => a.address)).filter(Boolean);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const problems = [];

function up() {
  return new Promise((res) => {
    const r = http.get({ host: '127.0.0.1', port, path: '/hello', timeout: 1500 }, (s) => { s.resume(); res(s.statusCode === 200); });
    r.on('error', () => res(false)); r.on('timeout', () => { r.destroy(); res(false); });
  });
}

async function demo(args, fn) {
  const env = Object.assign({}, process.env, { STATSPAD_NO_BROWSER: '1', STATSPAD_KEYRING: 'off', PYTHONUNBUFFERED: '1' });
  const p = spawn(py, ['-m', 'statspad', 'demo', '--port', String(port)].concat(args), { cwd: repo, env, windowsHide: true });
  let log = ''; p.stdout.on('data', (d) => (log += d)); p.stderr.on('data', (d) => (log += d));
  try {
    for (let i = 0; i < 80 && !(await up()); i++) await sleep(250);
    if (!(await up())) throw new Error('the demo did not start:\n' + log);
    await fn();
  } finally {
    if (process.platform === 'win32') { try { execFileSync('taskkill', ['/PID', String(p.pid), '/T', '/F'], { stdio: 'ignore' }); } catch (e) {} }
    else p.kill('SIGINT');
    await sleep(800);
    try { execFileSync(py, ['-c', 'from statspad import demo; demo.sweep()'], { cwd: repo, stdio: 'ignore' }); } catch (e) {}
  }
}

async function check(page, name) {
  const text = await page.evaluate(() => document.body.innerText + ' ' + location.href + ' ' +
    Array.prototype.map.call(document.querySelectorAll('input, textarea'), (e) => e.value).join(' '));
  real.forEach((r) => { if (text.indexOf(r) >= 0) problems.push(name + ': shows ' + (r.indexOf('.') > 0 && /^\d/.test(r) ? 'a real address' : 'the real PC name')); });
}

async function shoot(page, name) {
  await check(page, name);
  await page.screenshot({ path: path.join(out, name + '.png') });
  console.log(name);
}

(async () => {
  fs.mkdirSync(out, { recursive: true });
  const b = await pw.chromium.launch({ channel: process.env.STATSPAD_BROWSER || 'msedge', headless: true });
  const errs = [];
  const context = (size, theme) => b.newContext({ viewport: { width: SIZES[size][0], height: SIZES[size][1] }, deviceScaleFactor: 1,
    hasTouch: size !== 'laptop', userAgent: size === 'laptop' ? undefined : IPAD_UA, colorScheme: theme });
  try {
    await demo([], async () => {
      for (const size of Object.keys(SIZES)) {
        for (const theme of ['dark', 'light']) {
          const ctx = await context(size, theme), p = await ctx.newPage();
          p.on('pageerror', (e) => errs.push(size + ' ' + theme + ': ' + e.message));
          for (const pg of PAGES) {
            await p.goto('http://127.0.0.1:' + port + '/?theme=' + theme + '&page=' + pg);
            await p.waitForFunction(() => document.getElementById('status') && document.getElementById('status').textContent === 'Connected', null, { timeout: 15000 });
            await p.waitForTimeout(pg === 'home' ? 3000 : 2000);
            if (pg === 'markets') {                    // the chart, not "Loading…"
              await p.waitForFunction(() => !/Loading/.test(document.getElementById('mcmsg').textContent), null, { timeout: 15000 });
              await p.waitForTimeout(500);
            }
            await shoot(p, pg + '-' + theme + '-' + size);
          }
          await ctx.close();
        }
      }
    });
    for (const size of Object.keys(SIZES)) {
      for (const theme of ['dark', 'light']) {
        await demo(['--setup'], async () => {         // a fresh first run each time: walking it finishes setup
          const ctx = await context(size, theme), p = await ctx.newPage();
          p.on('pageerror', (e) => errs.push('setup ' + size + ' ' + theme + ': ' + e.message));
          await p.goto('http://127.0.0.1:' + port + '/setup?theme=' + theme);
          for (let i = 0; i < STEPS.length; i++) {
            await p.waitForSelector('#s-' + STEPS[i] + '.cur', { timeout: 15000 });
            await p.waitForTimeout(800);
            await shoot(p, 'setup-' + (i + 1) + '-' + STEPS[i] + '-' + theme + '-' + size);
            if (i < STEPS.length - 1) await p.click('#next');
          }
          await ctx.close();
        });
      }
    }
  } finally {
    await b.close();
  }
  if (errs.length) problems.push.apply(problems, errs.map((e) => 'page error: ' + e));
  console.log(problems.length ? 'PROBLEMS:\n' + problems.join('\n') : 'OK: ' + fs.readdirSync(out).filter((f) => f.endsWith('.png')).length + ' screenshots in ' + out);
  process.exit(problems.length ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
