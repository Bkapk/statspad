// SPDX-License-Identifier: AGPL-3.0-or-later
// Overflow stress test: does anything on the dashboard get cut off, spill out of its box, or silently drop items?
// Runs `statspad demo` (made-up data, its own temp folder, loopback only, STATSPAD_KEYRING=off, no browser window) on a
// dev port, opens every page in headless Chromium and WebKit at iPad, iPhone and Split View sizes, and then feeds the
// live page stress data. HOW THE DATA GETS IN: an init script wraps window.WebSocket, remembers the page's own message
// handler and, once the page is signed in, drops the PC's real pushes (stats, media, audio ...) and lets this tool call
// that same handler with its own messages ({type:"stats"|"media"|"audio"|"windows"|"battery"|"markets"|"calendar"|
// "todo"|"layout"|"hello"|...}). The page renders them exactly as if the PC had sent them: no server change, no demo
// override. Real shapes (stats, weather, usage, quotes, the allowed tile sizes) come from statspad.demo / statspad.settings.
// The checks are generic DOM checks (see CHECKS below), per page and per Home tile:
//   CLIP   a text, image or control box reaches past a clipping ancestor that does not scroll that way
//   BOX    a clipping container has more content than it shows (scrollHeight/scrollWidth) and does not scroll
//   TEXT   text spills out of its box with no text-overflow:ellipsis and no line-clamp, or is cut off vertically
//   LIST   a list shows fewer rows than the data has and says no "+N more"
//   PAGE   the page scrolls sideways
//   JS     the page threw while drawing the data
// Every request to 8765 and 8790-8799 (other than this test's own server) is cut off. Never touches those ports.
// Usage (from the repo): NODE_PATH=<folder with playwright-core> node tools/overflow_check.js [options]
//   --shots DIR      screenshots of the required cases and of every failure (default <repo>/../overflow-shots/run)
//   --port N         dev port, 8791-8799 (default 8794)
//   --browsers LIST  chromium,webkit (default both)
//   --only TEXT      only cases whose name contains TEXT (e.g. "system" or "ipad-port")
//   --python PATH    the Python of the repo's venv
'use strict';
const { spawn, spawnSync } = require('child_process');
const fs = require('fs'), os = require('os'), path = require('path'), http = require('http');
let pw;
try { pw = require('playwright-core'); } catch (e) { pw = require('playwright'); }

const REPO = path.resolve(__dirname, '..');
const argv = process.argv.slice(2);
function opt(name, dflt) { const i = argv.indexOf('--' + name); return i >= 0 && argv[i + 1] ? argv[i + 1] : dflt; }
const PORT = +opt('port', 8794);
if (!(PORT >= 8791 && PORT <= 8799)) { console.error('The dev port must be 8791-8799 (never 8765 or 8790).'); process.exit(2); }
const SHOTS = path.resolve(opt('shots', path.join(REPO, '..', 'overflow-shots', 'run')));
const ONLY = opt('only', '');
const BROWSERS = opt('browsers', 'chromium,webkit').split(',');
const PY = opt('python', fs.existsSync(path.join(REPO, '.venv', 'Scripts', 'python.exe')) ? path.join(REPO, '.venv', 'Scripts', 'python.exe')
  : fs.existsSync(path.join(REPO, '.venv', 'bin', 'python')) ? path.join(REPO, '.venv', 'bin', 'python') : 'python');
const BASE = 'http://127.0.0.1:' + PORT;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const IPAD_UA = 'Mozilla/5.0 (iPad; CPU OS 12_5_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/12.1.2 Mobile/15E148 Safari/604.1';
const IPHONE_UA = 'Mozilla/5.0 (iPhone; CPU iPhone OS 12_5_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/12.1.2 Mobile/15E148 Safari/604.1';
const VIEWPORTS = [
  ['ipad-land', 1024, 768, IPAD_UA], ['ipad-land-1180', 1180, 820, IPAD_UA], ['ipad-port', 768, 1024, IPAD_UA],
  ['iphone', 390, 844, IPHONE_UA], ['split-320', 320, 768, IPAD_UA], ['split-507', 507, 768, IPAD_UA], ['split-694', 694, 768, IPAD_UA]];
const PAGES = ['home', 'system', 'media', 'assistant', 'usage', 'weather', 'markets', 'today', 'clock', 'remote', 'settings'];

// ---------------------------------------------------------------------------------------------------- real shapes
const real = JSON.parse((function () {
  const code = 'import json\nfrom statspad import demo, settings\n' +
    'q = demo.Markets().quotes([{"symbol": "S%d" % i, "label": "Sym %d" % i} for i in range(12)])\n' +
    'u = demo.usage(); u["type"] = "usage"\n' +
    'print(json.dumps({"stats": demo.stats(), "weather": demo.weather(), "usage": u, "quotes": q, "tiles": settings.TILES}))';
  const r = spawnSync(PY, ['-c', code], { cwd: REPO, encoding: 'utf8', env: Object.assign({}, process.env, { STATSPAD_KEYRING: 'off', PYTHONIOENCODING: 'utf-8' }) });
  if (r.status !== 0) { console.error('could not read the demo shapes:\n' + r.stderr); process.exit(2); }
  return r.stdout;
}()));

// ---------------------------------------------------------------------------------------------------- stress data
const LONG_NAME = 'Living-room-gaming-PC-with-a-very-long-name-that-never-ends-🖥️-東京タワーの書斎のパソコン';   // > 60 chars
const LONG_WORDS = 'A very long name that wraps over several lines because people really do type these 🎵🎶 夜に駆ける 東京事変 감사합니다';
const UNBROKEN = 'Supercalifragilisticexpialidocious_Pneumonoultramicroscopicsilicovolcanoconiosis_夜に駆ける夜に駆ける夜に駆ける🎵🎵🎵';
const NOW = () => Math.floor(Date.now() / 1000);
const pick = (a, i) => a[i % a.length];

function statsMsg(disks, cores) {
  const m = JSON.parse(JSON.stringify(real.stats));
  m.type = 'stats'; m.ts = NOW();
  if (disks) { m.disks = disks; }
  if (cores !== undefined) { m.cores = cores.length ? cores : []; m.cpu = cores.length ? Math.round(cores.reduce((a, b) => a + b, 0) / cores.length) : null; }
  return m;
}
const GB = 1e9, TB = 1e12;
function disksPlain(n) {
  const out = [];
  for (let i = 0; i < n; i++) { out.push({ name: String.fromCharCode(67 + i) + ':', used: (100 + i * 53) * GB, total: (500 + i * 250) * GB }); }
  return out;
}
function disksLong(n) {          // long volume names, TB sizes, one at 100 %
  const names = ['Backup-Archive-2019-External-Drive (Seagate Expansion 20 TB)', 'Projekte & Kundenarchiv – Fotografie 2008-2024 😀', '/Volumes/Time Machine Backups of the Studio iMac Pro',
    'Videos 動画アーカイブ 2015', 'Games Library (NVMe, scratch, do not delete)', 'E:', 'F:', 'Network share \\\\nas-01.local\\media-and-everything-else'];
  const out = [];
  for (let i = 0; i < n; i++) { const total = (i % 2 ? 4 : 20) * TB; out.push({ name: names[i % names.length], used: i === 1 ? total : total * 0.93, total: total }); }
  return out;
}
function mediaMsg(kind) {
  const base = { type: 'media', app: 'Spotify', status: 'playing', pos: 95, dur: 240, can_seek: true, can_next: true, can_prev: true, art: null, art_color: { dark: '#7d6bd6', light: '#5f4fc0' }, at: NOW() };
  if (kind === 'none') { return { type: 'media', app: null }; }
  if (kind === 'long') { return Object.assign(base, { title: LONG_WORDS + ' ' + LONG_WORDS, artist: '夜に駆ける YOASOBI 🎵 & ' + LONG_WORDS, album: 'Album ' + LONG_WORDS, app: 'Some Music Player With a Long Name 🎧' }); }
  if (kind === 'unbroken') { return Object.assign(base, { title: UNBROKEN, artist: UNBROKEN, album: UNBROKEN }); }
  return Object.assign(base, { title: 'Midnight City', artist: 'M83', album: 'Hurry Up, We\'re Dreaming' });
}
function outputs(n, long) {
  const o = [];
  for (let i = 0; i < n; i++) { o.push({ id: 'o' + i, name: long ? pick(['Speakers (Realtek High Definition Audio) – Front panel 🔊', 'Headphones (Sony WH-1000XM5 Hands-Free AG Audio)', 'LG ULTRAFINE 4K (NVIDIA High Definition Audio)', 'Studio-Monitor-Output-イヤホン-' + LONG_NAME], i) + ' #' + i : pick(['Speakers', 'Headphones', 'HDMI Display'], i), 'default': i === 0 }); }
  return o;
}
function windows(n, long) {
  const w = [];
  for (let i = 0; i < n; i++) { w.push({ id: 100 + i, title: long ? pick([LONG_WORDS, UNBROKEN, 'Untitled document – a title that goes on and on and on – Notepad ' + i], i) : 'Window ' + i, app: long ? 'Application-With-A-Long-Name-' + i + ' 日本語' : 'App ' + i, active: i === 0, min: i % 5 === 3 }); }
  return w;
}
function devices(n, long, withPc) {
  const d = [];
  if (withPc) { d.push({ id: 'pc', name: 'This PC', kind: 'laptop', pct: 83, charging: false, full: false, left: 187, source: 'psutil' }); }
  for (let i = 0; i < n; i++) { d.push({ id: 'd' + i, name: long ? pick(['Logitech MX Master 3S Wireless Performance Mouse for Business', 'Keyboard 日本語キーボード 🎹', LONG_NAME], i) : pick(['Mouse', 'Keyboard', 'Gamepad'], i), kind: pick(['mouse', 'keyboard', 'gamepad'], i), pct: [100, 64, 7, 41, 88, 15][i % 6], charging: i === 2, full: i === 0, left: null, source: 'hid' }); }
  return d;
}
function quotes(n, long) {
  const q = real.quotes.slice(0, n).map((x, i) => Object.assign({}, x, { label: long ? pick([LONG_WORDS, 'NVIDIA Corporation Common Stock Class A Voting Shares', UNBROKEN], i) : x.label, symbol: long ? 'VERYLONGSYMBOL' + i + '.XETRA' : x.symbol }));
  return { type: 'markets', items: q, updated: NOW() };
}
function calendar(n, long) {
  const ev = [], t0 = NOW();
  for (let i = 0; i < n; i++) { ev.push({ title: long ? pick([LONG_WORDS, UNBROKEN, 'Quarterly planning review with every team in the company 📅'], i) : 'Event ' + i, start: t0 + 3600 * (i + 1) + (i >= 6 ? 86400 * 2 : 0), end: t0 + 3600 * (i + 2) + (i >= 6 ? 86400 * 2 : 0), all_day: i % 7 === 6, where: long ? 'Conference room "' + LONG_NAME + '", Example Street 12345' : 'Room ' + i, notes: '' }); }
  return { type: 'calendar', set: true, events: ev, next: ev[0] || null, days: 7, updated: t0 };
}
function todos(n, long) {
  const it = [];
  for (let i = 0; i < n; i++) { it.push({ id: 't' + i, text: long ? pick([LONG_WORDS + ' ' + LONG_WORDS, UNBROKEN, 'Call the dentist and ask about the invoice 🦷'], i) : 'Task ' + i, done: i % 4 === 1, carried: i % 3 === 0 }); }
  return { type: 'todo', items: it };
}
function chat(n, long) {
  const it = [];
  for (let i = 0; i < n; i++) { it.push(i % 2 ? { role: 'assistant', text: long ? LONG_WORDS + ' ' + UNBROKEN : 'Sure.', done: long ? [{ ok: true, label: 'To-do: ' + LONG_WORDS, kind: 'todo' }, { ok: false, label: 'Press ' + UNBROKEN, error: 'failed ' + LONG_WORDS }] : [] } : { role: 'user', text: long ? UNBROKEN + ' ' + LONG_WORDS : 'Hi' }); }
  return { type: 'chat_history', items: it };
}

// One state of the PC's data: what the page is fed. n counts what the checks expect to see in each list.
function state(kind, hello) {
  const long = kind === 'many', none = kind === 'empty';
  const c = { outs: none ? 0 : long ? 12 : 3, wins: none ? 0 : long ? 25 : 3, mk: none ? 0 : long ? 12 : 3, ev: none ? 0 : long ? 12 : 3, td: none ? 0 : long ? 15 : 3,
    dev: none ? 0 : long ? 6 : 1 };
  const hs = JSON.parse(JSON.stringify(hello.settings || {}));
  hs.name = long ? LONG_NAME : hs.name;
  hs.features = Object.assign({}, hs.features, { clipboard: true });
  const msgs = [
    Object.assign({}, hello, { host: long ? LONG_NAME : 'DEMO-PC', settings: hs, hidden: { pages: [], tiles: [] }, pc: { audio: true, windows: true, clipboard: true, lock: true, remote: true } }),
    none ? statsMsg([], []) : statsMsg(disksPlain(long ? 4 : 2), long ? new Array(32).fill(0).map((_, i) => (i * 7) % 100) : undefined),
    { type: 'audio', volume: 40, muted: false, outputs: outputs(c.outs, long) },
    { type: 'windows', items: windows(c.wins, long) },
    { type: 'clipboard', on: true, text: none ? '' : long ? (LONG_WORDS + ' ' + UNBROKEN + '\n').repeat(60) : 'Short clipboard text', at: NOW() - 60 },
    { type: 'battery', devices: kind === 'empty' ? [] : devices(c.dev, long, kind !== 'nopc') },
    quotes(c.mk, long), calendar(c.ev, long), todos(c.td, long),
    mediaMsg(none ? 'none' : long ? 'long' : 'plain'),
    Object.assign({}, real.weather, { type: 'weather', name: long ? LONG_NAME : real.weather.name, text: long ? LONG_WORDS : real.weather.text }),
    real.usage,
    { type: 'mics', items: none ? [] : ['Microphone Array (Realtek(R) High Definition Audio(SST) Digital Mic)', 'Microphone (Demo USB)'], 'default': 'Microphone Array (Realtek(R) High Definition Audio(SST) Digital Mic)' }];
  return { kind, c, msgs };
}
const STATES = ['empty', 'few', 'many', 'nopc'];

function layoutMsg(sizeSet) {      // every tile at its k-th allowed size (the last one when it has fewer): every size is drawn
  if (sizeSet === 'default') { return { type: 'layout', own: false, rev: 0, land: null, port: null }; }
  const list = Object.keys(real.tiles).map((id) => { const z = real.tiles[id], s = (z[Math.min(sizeSet, z.length - 1)] || '1x1').split('x'); return { id, w: +s[0], h: +s[1] }; });
  return { type: 'layout', own: true, rev: 1, land: list, port: null };
}
const SIZE_SETS = ['default', 0, 1, 2, 3, 4, 5];

// ---------------------------------------------------------------------------------------------------- the page side
// Installed before the page's own scripts: wraps WebSocket so this tool can call the page's message handler.
function initScript() {
  var Native = window.WebSocket, BLOCK = { stats: 1, media: 1, audio: 1, windows: 1, clipboard: 1, battery: 1, uptime: 1, weather: 1, markets: 1, calendar: 1, todo: 1,
    usage: 1, layout: 1, settings: 1, chat_history: 1, chart: 1, update: 1, remote: 1, tts: 1, mics: 1, voice_state: 1, hello: 1 };
  window.__stress = false; window.__last = {}; window.__h = null;
  function W(u, p) {
    var s = p === undefined ? new Native(u) : new Native(u, p), h = null;
    Object.defineProperty(s, 'onmessage', { configurable: true, get: function () { return h; }, set: function (f) { h = f; } });
    s.addEventListener('message', function (ev) {
      var t = null; try { t = JSON.parse(ev.data); } catch (e) {}
      if (t && t.type === 'hello') { window.__last.hello = t; }
      if (window.__stress && t && BLOCK[t.type]) { return; }
      if (h) { h(ev); }
    });
    window.__h = function (m) { h({ data: JSON.stringify(m) }); };
    return s;
  }
  W.prototype = Native.prototype; W.CONNECTING = 0; W.OPEN = 1; W.CLOSING = 2; W.CLOSED = 3;
  window.WebSocket = W;
}

// The generic checks. Runs in the page. arg: {expect: [{sel, n, onlyIf, needRows, label}], root: 'sheet'|null}
function checks(arg) {
  var out = [], seen = {}, bad = [];
  var vw = document.documentElement.clientWidth, vh = window.innerHeight;
  function cs(e) { return window.getComputedStyle(e); }
  function desc(e) {
    var s = e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (typeof e.className === 'string' && e.className ? '.' + e.className.trim().split(/\s+/).slice(0, 2).join('.') : '');
    var t = (e.childNodes.length && e.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 28);
    return s + (t ? ' "' + t + '"' : '');
  }
  function add(kind, key, msg, els) { if (seen[kind + key]) { return; } seen[kind + key] = 1; out.push({ kind: kind, msg: msg }); (els || []).forEach(function (e) { bad.push(e); }); }
  function shown(e) {
    var r = e.getBoundingClientRect();
    if (r.width < 1.5 && r.height < 1.5) { return false; }
    var s = cs(e);
    return s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0';
  }
  var roots = [];
  if (arg.root === 'sheet') { roots.push(document.getElementById('detc')); }
  else {
    var pg = document.querySelectorAll('.page'), i, cur = null;
    for (i = 0; i < pg.length; i++) { var pr = pg[i].getBoundingClientRect(); if (pr.width > 0 && pr.left > -vw / 2 && pr.left < vw / 2) { cur = pg[i]; } }
    if (cur) { roots.push(cur); }
    var ap = document.querySelectorAll('.app-page'), k;
    for (k = 0; k < ap.length; k++) { if (!ap[k].hidden && ap[k].getBoundingClientRect().width > 0) { roots.push(ap[k]); } }
    if (document.getElementById('hdr')) { roots.push(document.getElementById('hdr')); }
  }
  // by design clipped: the pager and its strip (every page sits in the strip), tiles' bars and rings that clip their own fill
  var SKIP_BOX = { pager: 1, strip: 1 };
  function clipChain(el, r) {
    var abs = cs(el).position === 'absolute', doneX = false, doneY = false, a, s, ox, oy, box;
    for (a = el.parentElement; a && a !== document.documentElement; a = a.parentElement) {
      s = cs(a);
      if (abs && s.position === 'static' && s.transform === 'none') { continue; }
      abs = s.position === 'absolute';
      ox = s.overflowX; oy = s.overflowY;
      var sx = ox === 'auto' || ox === 'scroll', sy = oy === 'auto' || oy === 'scroll';
      var cx = ox === 'hidden' || ox === 'clip', cy = oy === 'hidden' || oy === 'clip';
      if (!doneY && sy) { doneY = true; }
      if (!doneX && sx && !sy) { doneX = true; }      // a real sideways scroller; a vertical scroller's auto x is not one
      if (!doneY && cy || !doneX && (cx || sx)) {
        var ar = a.getBoundingClientRect(), L = ar.left + a.clientLeft, T = ar.top + a.clientTop, R = L + a.clientWidth, B = T + a.clientHeight;
        if (!doneY && cy && (r.bottom > B + 1.5 || r.top < T - 1.5)) { add('CLIP', 'y' + desc(a) + desc(el), 'cut off at the bottom/top by ' + desc(a) + ' (overflow-y ' + oy + '): ' + desc(el) + ' reaches ' + Math.round(Math.max(r.bottom - B, T - r.top)) + 'px past it', [el, a]); }
        if (!doneX && (cx || sx) && (r.right > R + 1.5 || r.left < L - 1.5)) { add('CLIP', 'x' + desc(a) + desc(el), 'cut off at the side by ' + desc(a) + ' (overflow-x ' + ox + '): ' + desc(el) + ' reaches ' + Math.round(Math.max(r.right - R, L - r.left)) + 'px past it', [el, a]); }
      }
      if (s.position === 'fixed') { return; }
    }
    if (!doneX && (r.right > vw + 1.5 || r.left < -1.5)) { add('CLIP', 'vx' + desc(el), desc(el) + ' reaches ' + Math.round(Math.max(r.right - vw, -r.left)) + 'px past the screen edge', [el]); }
    if (!doneY && r.bottom > vh + 1.5 && !el.closest('.page, .app-page')) { add('CLIP', 'vy' + desc(el), desc(el) + ' reaches ' + Math.round(r.bottom - vh) + 'px past the screen bottom', [el]); }
  }
  function hasText(e) {
    for (var n = e.firstChild; n; n = n.nextSibling) { if (n.nodeType === 3 && /\S/.test(n.nodeValue)) { return true; } }
    return false;
  }
  var REPLACED = { IMG: 1, CANVAS: 1, INPUT: 1, TEXTAREA: 1, SELECT: 1, BUTTON: 1, VIDEO: 1 };
  function blockOf(e) { var b = e; while (b && cs(b).display === 'inline') { b = b.parentElement; } return b || e; }
  function textRange(e) {
    var r = document.createRange(), L = 1e9, R = -1e9, n, any = false, rs, k;
    for (n = e.firstChild; n; n = n.nextSibling) {
      if (n.nodeType === 3 && /\S/.test(n.nodeValue)) { r.selectNodeContents(n); rs = r.getClientRects(); for (k = 0; k < rs.length; k++) { L = Math.min(L, rs[k].left); R = Math.max(R, rs[k].right); any = true; } }
    }
    return any ? [L, R] : null;
  }
  var ri, all, j, el;
  for (ri = 0; ri < roots.length; ri++) {
    if (!roots[ri]) { continue; }
    all = [roots[ri]].concat([].slice.call(roots[ri].querySelectorAll('*')));
    for (j = 0; j < all.length; j++) {
      el = all[j];
      if (el.closest && el.closest('svg') && el.tagName.toLowerCase() !== 'svg') { continue; }
      if (!shown(el)) { continue; }
      var r = el.getBoundingClientRect(), s = cs(el), leaf = hasText(el) || REPLACED[el.tagName] || el.tagName.toLowerCase() === 'svg';
      if (leaf && !(s.display === 'inline' && blockOf(el) !== el && cs(blockOf(el)).textOverflow === 'ellipsis')) { clipChain(el, r); }
      // BOX: a container that clips and has more inside than it shows
      var ox = s.overflowX, oy = s.overflowY, B = blockOf(el), sb = cs(B);
      var ellipsis = sb.textOverflow === 'ellipsis' && (sb.overflowX === 'hidden' || sb.overflowX === 'clip');
      var clamp = sb.webkitLineClamp && sb.webkitLineClamp !== 'none';
      if (!SKIP_BOX[el.id] && el.clientHeight > 0 && (oy === 'hidden' || oy === 'clip') && el.scrollHeight > el.clientHeight + 1.5 && !clamp) {
        add('BOX', 'y' + desc(el), desc(el) + ' hides ' + (el.scrollHeight - el.clientHeight) + 'px of its content (overflow-y ' + oy + ', does not scroll)', [el]);
      }
      if (!SKIP_BOX[el.id] && el.tagName !== 'INPUT' && el.tagName !== 'TEXTAREA' && el.clientWidth > 0 && (ox === 'hidden' || ox === 'clip') && el.scrollWidth > el.clientWidth + 1.5 && !(s.textOverflow === 'ellipsis') && !hasText(el)) {
        add('BOX', 'x' + desc(el), desc(el) + ' hides ' + (el.scrollWidth - el.clientWidth) + 'px of its content sideways (overflow-x ' + ox + ', does not scroll)', [el]);
      }
      // TEXT: spills out of its box with no ellipsis and no line clamp
      if (hasText(el) && !ellipsis && !clamp) {
        var tr = textRange(el), br = B.getBoundingClientRect(), bl = br.left + B.clientLeft, brt = bl + B.clientWidth;
        if (tr && B.clientWidth > 0 && (tr[1] > brt + 1.5 || tr[0] < bl - 1.5)) { add('TEXT', desc(el), 'text spills ' + Math.round(Math.max(tr[1] - brt, bl - tr[0])) + 'px out of ' + desc(B) + ' with no ellipsis: ' + desc(el), [el]); }
      }
    }
  }
  if (arg.root !== 'sheet' && document.documentElement.scrollWidth > vw + 1) { add('PAGE', 'x', 'the page scrolls sideways (' + document.documentElement.scrollWidth + 'px in a ' + vw + 'px screen)', []); }
  // LIST: every item drawn, or an explicit "+N more"
  (arg.expect || []).forEach(function (x) {
    if (x.onlyIf && !document.querySelector(x.onlyIf)) { return; }
    var rows = document.querySelectorAll(x.sel).length, scopeEl = x.moreIn ? document.querySelector(x.moreIn) : document.body;
    if (x.needRows && !rows) { return; }
    var ns = [].concat(x.n), m = /\+\s*(\d+)\s*more/i.exec(scopeEl ? scopeEl.innerText : ''), ok = false, ab = x.allBtn && document.querySelector(x.allBtn), am = ab && /All\s+(\d+)/.exec(ab.innerText);
    ns.forEach(function (n) { if (rows === n || (m && rows + (+m[1]) === n) || (am && +am[1] === n)) { ok = true; } });
    if (!ok) { add('LIST', x.label, x.label + ': ' + rows + ' of ' + ns.join('/') + ' shown' + (m ? ' (says +' + m[1] + ' more)' : ', no "+N more"'), []); }
  });
  window.__bad = bad;
  return out;
}

// every element that really scrolls inside what is on screen: tagged data-tsc so Node can aim at it
function findScrollers(arg) {
  var rs = arg.root === 'sheet' ? [document.getElementById('detc')] : [].slice.call(document.querySelectorAll('.page, .app-page, #bento, #deck'));
  var out = [], vw = window.innerWidth, vh = window.innerHeight;
  [].forEach.call(document.querySelectorAll('[data-tsc]'), function (e) { e.removeAttribute('data-tsc'); });
  function visible(e) { var r = e.getBoundingClientRect(); return r.width > 20 && r.height > 20 && r.right > 0 && r.left < vw && r.bottom > 0 && r.top < vh; }
  var all = [];
  rs.forEach(function (r) { if (r) { all.push(r); [].forEach.call(r.querySelectorAll('*'), function (e) { all.push(e); }); } });
  all.forEach(function (e) {
    if (e === document.body || e === document.documentElement || e.getAttribute('data-tsc')) { return; }
    var s = getComputedStyle(e);
    if ((s.overflowY === 'auto' || s.overflowY === 'scroll') && e.scrollHeight > e.clientHeight + 6 && visible(e) && s.display !== 'none') {
      var r = e.getBoundingClientRect(), x = Math.max(r.left, 0), y = Math.max(r.top, 0), w = Math.min(r.right, vw) - x, h = Math.min(r.bottom, vh) - y;
      e.setAttribute('data-tsc', String(out.length));
      out.push({ i: out.length, d: (e.id ? '#' + e.id : e.tagName.toLowerCase()) + (typeof e.className === 'string' && e.className ? '.' + e.className.trim().split(/\s+/).join('.') : ''), x: x + w / 2, y: y + h / 2, xl: x + 8, xr: x + w - 8, h: h, sh: e.scrollHeight, ch: e.clientHeight });
    }
  });
  return out;
}
// the page's own touchmove handler must leave a real scroller alone (a synthetic move: defaultPrevented tells)
function synthMove(i) {
  var e = document.querySelector('[data-tsc="' + i + '"]');
  var ev = document.createEvent('Event'), cancelled = false;
  ev.initEvent('touchmove', true, true);
  ev.preventDefault = function () { cancelled = true; };      // Chrome and Safari treat a document touchmove listener as passive and ignore the call; iOS 9 does not, so the call itself is the fault
  var t = { clientX: 100, clientY: 300, pageX: 100, pageY: 300, target: e, identifier: 1 };
  Object.defineProperty(ev, 'touches', { value: [t] });
  Object.defineProperty(ev, 'changedTouches', { value: [t] });
  e.dispatchEvent(ev);
  return cancelled;
}
function mark() {
  var st = document.getElementById('__ovf') || document.head.appendChild(document.createElement('style'));
  st.id = '__ovf'; st.textContent = '[data-ovf]{outline:2px solid #ff2d55 !important;outline-offset:-2px}[data-ovf="a"]{outline:2px dashed #ff9f0a !important}';
  (window.__bad || []).forEach(function (e, i) { e.setAttribute('data-ovf', i % 2 ? 'a' : 'b'); });
}
function unmark() { [].forEach.call(document.querySelectorAll('[data-ovf]'), function (e) { e.removeAttribute('data-ovf'); }); }

// ---------------------------------------------------------------------------------------------------- cases
// A case: {page, name, msgs, expect, open}. Built per page; each is applied to the loaded page, checked, and shot when it fails.
function caseList(page) {
  const out = [];
  if (page === 'home') {
    STATES.forEach((k) => {
      SIZE_SETS.forEach((z) => {
        out.push({ page, name: 'home-' + k + '-size-' + z, state: k, layout: z });
      });
    });
    out.push({ page, name: 'home-sheet-audio-many', state: 'many', layout: 0, sheet: 'audio' });
    out.push({ page, name: 'home-sheet-windows-many', state: 'many', layout: 0, sheet: 'windows' });
  } else if (page === 'system') {
    for (let n = 0; n <= 8; n++) { out.push({ page, name: 'disks-' + n, state: 'few', stats: { disks: disksPlain(n) }, expect: [{ sel: '#disks .disk', n, label: 'disks (' + n + ')' }] }); }
    [3, 8].forEach((n) => out.push({ page, name: 'disks-long-tb-full-' + n, state: 'many', stats: { disks: disksLong(n) }, expect: [{ sel: '#disks .disk', n, label: 'disks (' + n + ' long)' }] }));
    out.push({ page, name: 'cores-64', state: 'many', stats: { cores: new Array(64).fill(0).map((_, i) => (i * 13) % 100) }, expect: [{ sel: '#cores i', n: 64, label: 'cores (64)' }] });
    out.push({ page, name: 'stats-empty', state: 'empty' });
  } else if (page === 'media') {
    out.push({ page, name: 'media-plain', state: 'few' }, { page, name: 'media-long-emoji-cjk', state: 'many', media: 'long' },
      { page, name: 'media-unbroken', state: 'many', media: 'unbroken' }, { page, name: 'media-none', state: 'empty' });
  } else if (page === 'assistant') {
    out.push({ page, name: 'chat-empty', state: 'empty', chat: chat(0) }, { page, name: 'chat-24-long', state: 'many', chat: chat(24, true), expect: [{ sel: '#msgs .msg', n: 24, label: 'chat messages (24)' }] });
    out.push({ page, name: 'chat-short', state: 'few', chat: chat(6) });
    out.push({ page, name: 'chat-100-long', state: 'many', chat: chat(100, true), expect: [{ sel: '#msgs .msg', n: 60, label: 'chat messages shown (the last 60 of 100)' }] });
  } else if (page === 'markets') {
    STATES.slice(0, 3).forEach((k) => out.push({ page, name: 'markets-' + k, state: k, expectFn: (c) => [{ sel: '#mkts .mrow', n: c.mk, label: 'markets (' + c.mk + ')' }] }));
  } else if (page === 'today') {
    STATES.slice(0, 3).forEach((k) => out.push({ page, name: 'today-' + k, state: k, expectFn: (c) => [{ sel: '#cal .ev', n: c.ev, label: 'events (' + c.ev + ')' }, { sel: '#todos .todo', n: c.td, label: 'to-dos (' + c.td + ')' }] }));
  } else {
    STATES.slice(0, 3).forEach((k) => out.push({ page, name: page + '-' + k, state: k }));
  }
  if (page !== 'home' && page !== 'markets' && page !== 'today' && !out.some((c) => c.name.indexOf('many') >= 0 || c.state === 'many')) { out.push({ page, name: page + '-many', state: 'many' }); }
  return out;
}

// the expectations of Home's tiles, from the data: a tile that lists rows must show them all, or say "+N more"
function homeExpect(c) {
  return [
    { sel: '#t-windows .wr', n: c.wins, onlyIf: '#t-windows', needRows: true, moreIn: '#t-windows', allBtn: '#t-windows .hb', label: 'Windows tile rows (' + c.wins + ')' },
    { sel: '#t-audio .ao2', n: c.outs, onlyIf: '#t-audio.sz-1x2', needRows: true, moreIn: '#t-audio', label: 'Output tile rows (' + c.outs + ')' },
    { sel: '#t-markets .mk, #t-markets .mk2', n: c.mk, onlyIf: '#t-markets', needRows: true, moreIn: '#t-markets', label: 'Markets tile rows (' + c.mk + ')' },
    { sel: '#t-today .tdr', n: [c.td - Math.floor((c.td + 2) / 4), c.td], onlyIf: '#t-today', needRows: true, moreIn: '#t-today .tds', label: 'Today tile to-dos (' + c.td + ')' },
    { sel: '#t-today .tev', n: c.ev, onlyIf: '#t-today', needRows: true, moreIn: '#t-today .tevs, #t-today .tevc', label: 'Today tile events (' + c.ev + ')' },
    { sel: '#t-battery .bat, #t-battery .bat2', n: c.dev + c.pc, onlyIf: '#t-battery', needRows: true, moreIn: '#t-battery', label: 'Battery tile rows' }];
}


// ---------------------------------------------------------------------------------------------------- app.html (the PC's own window)
// web/app.html is served by the real app only to this PC with a session; here the tool serves the file itself at /app and
// answers /app/api/* and /setup/api/state with stress data (30 modules, 40 health rows, a 60-character PC name), so the
// page renders them as the PC would. Nothing else changes.
const APP_VPS = [['app-1280', 1280, 800], ['app-900', 900, 700], ['app-560', 560, 760]];
const APP_PAGES = ['overview', 'devices', 'pair', 'modules', 'layout', 'health', 'settings', 'about'];
const APP_SESSION = 'stressSessionToken0123456789abcd';
function appMock() {
  const name60 = 'My-PC-in-the-Living-Room-with-a-very-long-name-1234';   // 60+ chars
  const devs = [];
  for (let i = 0; i < 14; i++) { devs.push({ id: 'dev' + i, name: i % 3 === 0 ? LONG_NAME : i % 3 === 1 ? 'iPad ' + i : UNBROKEN, kind: 'screen', online: i % 2 === 0, last_ip: '192.168.100.' + (20 + i), last_seen: NOW() - 3600 * i, owner: i === 0, perms: ['view', 'media', 'remote'], form: 'tablet' }); }
  const mods = [];
  const MN = ['Now Playing and media controls for every player', 'Volume and sound output devices', LONG_WORDS, UNBROKEN, 'Weather'];
  for (let i = 0; i < 30; i++) { mods.push({ id: 'mod' + i, name: MN[i % 5] + ' ' + i, desc: 'Shows ' + LONG_WORDS + ' ' + LONG_WORDS + ' on every screen that is paired with this PC. ' + i, on: i % 3 !== 0, supported: i % 7 !== 6, reason: i % 7 === 6 ? 'Needs Windows 11 and ' + LONG_WORDS : '' }); }
  const checks = [];
  for (let i = 0; i < 40; i++) { checks.push({ id: 'chk' + i, name: i % 4 === 0 ? LONG_NAME : 'Check number ' + i, status: ['ok', 'warn', 'fail', 'ok'][i % 4], detail: i % 2 ? LONG_WORDS + ' ' + UNBROKEN : 'Fine.', fix: i % 4 === 2 ? 'Open Windows Settings, then ' + LONG_WORDS + ' ' + UNBROKEN : '', off: i % 9 === 8, unchecked: i % 11 === 10 }); }
  const screens = [];
  for (let i = 0; i < 4; i++) { screens.push({ screen: 'dev' + i, id: 'dev' + i, name: i % 2 ? LONG_NAME : 'iPad ' + i, form: 'tablet', online: i < 3, own: i > 0, rev: 1, land: i > 0 ? Object.keys(real.tiles).map((id) => { const z = real.tiles[id].slice(-1)[0].split('x'); return { id, w: +z[0], h: +z[1] }; }) : null, port: null, bento: {} }); }
  const dfl = Object.keys(real.tiles).map((id) => { const z = real.tiles[id][0].split('x'); return { id, w: +z[0], h: +z[1] }; });
  return {
    '/app/api/session': { ok: true, session: APP_SESSION },
    '/app/api/overview': { name: name60, version: '0.0.0-stress', running: true, port: 8765, port_outside: false, port_forced: false, range: [8765, 8789], lan_url: 'http://192.168.100.20:8765', hostname: 'my-pc-in-the-living-room.local', setup_done: true, tray: true, demo: false, started: NOW() - 7200, paired: devs.length, online: 7, updates: { on: true, auto: true, installed: true, state: 'idle' }, data_dir: 'C:\\Users\\Someone With A Rather Long Name\\AppData\\Local\\Statspad\\data\\with\\many\\nested\\folders\\and-an-unbroken-segment-' + UNBROKEN },
    '/app/api/devices': { devices: devs, online: 7, owner: 'dev0', perms: ['view', 'media', 'remote', 'macros', 'assistant', 'admin'] },
    '/app/api/modules': { modules: mods },
    '/app/api/health': { status: 'fail', checks: checks, at: NOW() },
    '/app/api/layout': { screens: screens, default: { screen: 'default', rev: 1, land: dfl, port: null }, sizes: real.tiles, cells: [[1, 1], [2, 1], [1, 2], [2, 2], [3, 2], [4, 2], [6, 1]], hidden: [], cols: { tablet: { land: 6, port: 4 }, phone: { port: 1, land: 2 } } },
    '/setup/api/state': { autostart: true, done: true, name: name60 }
  };
}

// ---------------------------------------------------------------------------------------------------- the run
// touch scrolling: each element that really scrolls must (1) not have its touchmove cancelled by the page and (2) in Chromium
// really move under a real touch drag (CDP touch events); WebKit has no CDP, so there only (1) is asserted
let touched = 0;
async function touchCheck(page, bname, root) {
  const out = [];
  let list = [];
  try { list = await page.evaluate(findScrollers, { root }); } catch (e) { return [{ kind: 'JS', msg: 'touch check failed: ' + String(e.message).split('\n')[0] }]; }
  touched += list.length; if (process.env.TDBG) { console.log('  scrollers: ' + list.map((x) => x.d + '@' + Math.round(x.h) + '/sh' + x.sh + '/ch' + x.ch).join(' | ')); }
  let cdp = null;
  if (bname === 'chromium') { try { cdp = await page.context().newCDPSession(page); } catch (e) { cdp = null; } }
  for (const sc of list.slice(0, 6)) {
    const prevented = await page.evaluate(synthMove, sc.i);
    if (prevented) { out.push({ kind: 'TOUCH', msg: 'a touch drag on the scroll area ' + sc.d + ' is cancelled by the page (preventDefault): it cannot scroll by touch' }); continue; }
    if (!cdp) { continue; }
    const top0 = await page.evaluate((i) => { var e = document.querySelector('[data-tsc="' + i + '"]'); e.scrollTop = 0; return e.scrollTop; }, sc.i);
    // a finger can land on a control that owns touches (the mic button): try the middle, then both edges
    let top1 = top0;
    for (const x of [sc.x, sc.xl, sc.xr]) {
      const y0 = sc.y + Math.min(40, sc.h / 3), step = (n, ty) => cdp.send('Input.dispatchTouchEvent', { type: n, touchPoints: n === 'touchEnd' ? [] : [{ x, y: ty }] });
      try {
        await step('touchStart', y0);
        for (let k = 1; k <= 8; k++) { await step('touchMove', y0 - k * 8); await page.waitForTimeout(16); }
        await step('touchEnd', 0);
        await page.waitForTimeout(150);
      } catch (e) { out.push({ kind: 'JS', msg: 'touch drag failed: ' + String(e.message).split('\n')[0] }); break; }
      top1 = await page.evaluate((i) => document.querySelector('[data-tsc="' + i + '"]').scrollTop, sc.i);
      if (top1 > top0) { break; }
    }
    if (top1 <= top0) { out.push({ kind: 'TOUCH', msg: 'a real touch drag moved ' + sc.d + ' by 0 px (scrollTop ' + top0 + ' to ' + top1 + ')' }); }
  }
  await page.evaluate(() => { [].forEach.call(document.querySelectorAll('[data-tsc]'), (e) => e.removeAttribute('data-tsc')); }).catch(() => {});
  return out;
}
function startDemo() {
  const env = Object.assign({}, process.env, { STATSPAD_NO_BROWSER: '1', STATSPAD_KEYRING: 'off', PYTHONUNBUFFERED: '1', PYTHONIOENCODING: 'utf-8' });
  delete env.STATSPAD_CONFIG;
  const p = spawn(PY, ['-m', 'statspad', 'demo', '--port', String(PORT)], { cwd: REPO, env, windowsHide: true });
  let log = ''; p.stdout.on('data', (d) => { log += d; }); p.stderr.on('data', (d) => { log += d; });
  return new Promise((res, rej) => {
    let n = 0;
    const t = setInterval(() => {
      const r = http.get({ host: '127.0.0.1', port: PORT, path: '/hello', timeout: 1500 }, (s) => { s.resume(); if (s.statusCode === 200) { clearInterval(t); setTimeout(() => res(p), 600); } });
      r.on('error', () => {}); r.on('timeout', () => r.destroy());
      if (++n > 120) { clearInterval(t); rej(new Error('the demo did not start:\n' + log)); }
    }, 250);
    p.on('exit', (c) => { clearInterval(t); rej(new Error('the demo exited ' + c + ':\n' + log)); });
  });
}
function stopDemo(p) {
  if (!p) { return; }
  p.removeAllListeners('exit');
  if (process.platform === 'win32') { spawnSync('taskkill', ['/PID', String(p.pid), '/T', '/F'], { windowsHide: true }); } else { p.kill('SIGINT'); }
  try { spawnSync(PY, ['-c', 'from statspad import demo; demo.sweep()'], { cwd: REPO }); } catch (e) {}
}

(async () => {
  fs.mkdirSync(SHOTS, { recursive: true });
  const demo = await startDemo();
  const results = [], fails = [], shotCount = {}, kinds = {};
  let total = 0, failed = 0, shots = 0;
  const groups = {};
  try {
    for (const bname of BROWSERS) {
      let browser;
      try { browser = await pw[bname].launch({ headless: true }); } catch (e) { console.log('SKIP ' + bname + ': ' + String(e.message).split('\n')[0]); continue; }
      for (const vp of VIEWPORTS) {
        const vname = vp[0];
        if (ONLY && (bname + ' ' + vname).indexOf(ONLY) < 0 && PAGES.every((p) => (bname + ' ' + vname + ' ' + p).indexOf(ONLY) < 0)) { /* filtered per case below */ }
        const ctx = await browser.newContext({ viewport: { width: vp[1], height: vp[2] }, deviceScaleFactor: 1, hasTouch: true, userAgent: vp[3], colorScheme: 'dark' });
        await ctx.addInitScript(initScript);
        await ctx.route('**/*', (r) => {
          const u = new URL(r.request().url()), p = +u.port || 80;
          if (p !== PORT && (p === 8765 || (p >= 8790 && p <= 8799) || /\.local$/i.test(u.hostname))) { return r.abort(); }
          return r.continue();
        });
        for (const pg of PAGES) {
          const cases = caseList(pg).filter((c) => !ONLY || (bname + ' ' + vname + ' ' + pg + ' ' + c.name).indexOf(ONLY) >= 0);
          if (!cases.length) { continue; }
          const page = await ctx.newPage(), errs = [];
          page.on('pageerror', (e) => errs.push(e.message));
          try {
            await page.goto(BASE + '/?theme=dark&a2hs=0&page=' + pg);
            await page.waitForFunction(() => document.getElementById('status') && document.getElementById('status').textContent === 'Connected' && window.__last.hello, null, { timeout: 20000 });
            await page.waitForTimeout(900);
            await page.evaluate(() => { window.__stress = true; });
          } catch (e) {
            cases.forEach((c) => { total++; failed++; console.log('FAIL ' + bname + ' ' + vname + ' ' + pg + ' ' + c.name + '\n     JS the page did not connect: ' + String(e.message).split('\n')[0]); fails.push({ browser: bname, vp: vname, page: pg, name: c.name, kind: 'JS', msg: 'did not connect' }); });
            await page.close(); continue;
          }
          const hello = await page.evaluate(() => window.__last.hello);
          for (const c of cases) {
            const st = state(c.state || 'few', hello);
            const msgs = st.msgs.slice();
            if (c.stats) { const i = msgs.findIndex((m) => m.type === 'stats'); msgs[i] = statsMsg(c.stats.disks, c.stats.cores); }
            if (c.media) { const i = msgs.findIndex((m) => m.type === 'media'); msgs[i] = mediaMsg(c.media); }
            if (c.chat) { msgs.push(c.chat); }
            if (c.layout !== undefined) { msgs.push(layoutMsg(c.layout)); }
            let expect = (c.expect || []).concat(c.expectFn ? c.expectFn(st.c) : []);
            if (pg === 'home' && c.layout !== undefined) { expect = expect.concat(homeExpect({ wins: st.c.wins, outs: st.c.outs, mk: st.c.mk, td: st.c.td, ev: st.c.ev, dev: st.c.dev, pc: c.state === 'empty' || c.state === 'nopc' ? 0 : 1 })); }
            errs.length = 0;
            await page.evaluate((ms) => { ms.forEach((m) => window.__h(m)); }, msgs);
            let sheetOk = true, sheetErr = '';
            if (c.sheet) {
              await page.waitForTimeout(150);
              const sel = c.sheet === 'audio' ? '#t-audio [data-tap="aosheet"]' : '#t-windows [data-tap="winsheet"]';
              try { await page.evaluate((q) => { var el = document.querySelector(q); if (!el) { throw new Error('no ' + q); } ['touchstart', 'touchend'].forEach(function (t) { var ev = document.createEvent('Event'), pt = { clientX: 10, clientY: 10, target: el, identifier: 1 }; ev.initEvent(t, true, true); Object.defineProperty(ev, 'touches', { value: t === 'touchend' ? [] : [pt] }); Object.defineProperty(ev, 'changedTouches', { value: [pt] }); el.dispatchEvent(ev); }); }, sel); await page.waitForSelector('#det.show', { timeout: 2000 }); } catch (e) { sheetOk = false; sheetErr = String(e.message).split('\n')[0].slice(0, 120) + ' / ' + await page.evaluate(() => { var t = document.getElementById('t-audio'); return t ? t.className + ' ' + t.getBoundingClientRect().left + ',' + t.getBoundingClientRect().top + ' ' + t.innerHTML.slice(0, 160) : 'no #t-audio; tiles: ' + [].map.call(document.querySelectorAll('.bt'), function (b) { return b.id; }).join(','); }); }
              expect = c.sheet === 'audio' ? [{ sel: '#detc .ao', n: st.c.outs, label: 'Sound Output sheet rows (' + st.c.outs + ')' }] : [{ sel: '#detc .wr', n: st.c.wins, label: 'Windows sheet rows (' + st.c.wins + ')' }];
            }
            await page.waitForTimeout(200);
            await page.evaluate(unmark);
            let found = [];
            try { found = await page.evaluate(checks, { expect, root: c.sheet && sheetOk ? 'sheet' : null }); } catch (e) { found = [{ kind: 'JS', msg: 'the checks failed: ' + e.message.split('\n')[0] }]; }
            { (await touchCheck(page, bname, c.sheet && sheetOk ? 'sheet' : null)).forEach((f) => found.push(f)); }
            if (!sheetOk) { found.push({ kind: 'JS', msg: 'the ' + c.sheet + ' sheet did not open: ' + sheetErr }); }
            errs.forEach((e) => found.push({ kind: 'JS', msg: 'page error: ' + e }));
            total++;
            const label = bname + ' ' + vname + ' ' + pg + ' ' + c.name, file = bname + '-' + vname + '-' + pg + '-' + c.name + '.png';
            const required = pg === 'system' && c.name === 'disks-3' && ['ipad-land', 'ipad-land-1180', 'ipad-port'].indexOf(vname) >= 0;
            if (found.length) {
              failed++;
              console.log('FAIL ' + label);
              found.slice(0, 5).forEach((f) => console.log('     ' + f.kind + ' ' + f.msg.slice(0, 230)));
              if (found.length > 5) { console.log('     ... ' + (found.length - 5) + ' more'); }
              found.forEach((f) => { kinds[f.kind] = (kinds[f.kind] || 0) + 1; });
              const gk = pg + ' ' + c.name.replace(/-size-.*$/, '-size').replace(/^home-(empty|few|many|nopc)/, 'home');
              groups[gk] = groups[gk] || { total: 0, failed: 0 }; groups[gk].failed++;
              fails.push({ browser: bname, vp: vname, page: pg, name: c.name, found: found.map((f) => f.kind + ' ' + f.msg) });
              const sk = pg + '/' + c.name;
              if ((shotCount[sk] || 0) < 2 && shots < 120 || required) {
                shotCount[sk] = (shotCount[sk] || 0) + 1; shots++;
                await page.evaluate(mark).catch(() => {});
                await page.screenshot({ path: path.join(SHOTS, file) });
              }
            } else {
              console.log('PASS ' + label);
              if (required) { await page.screenshot({ path: path.join(SHOTS, file) }); }
            }
            if (!found.length) { const gk = pg + ' ' + c.name.replace(/-size-.*$/, '-size').replace(/^home-(empty|few|many|nopc)/, 'home'); groups[gk] = groups[gk] || { total: 0, failed: 0 }; }
            { const gk = pg + ' ' + c.name.replace(/-size-.*$/, '-size').replace(/^home-(empty|few|many|nopc)/, 'home'); groups[gk] = groups[gk] || { total: 0, failed: 0 }; groups[gk].total++; }
            if (c.sheet) { await page.evaluate(() => { var d = document.getElementById('det'); if (d) { d.className = ''; } }); }
          }
          await page.close();
        }
        await ctx.close();
      }

      // app.html: every page of the PC's window, in three desktop widths, with the stress data above
      for (const vp of APP_VPS) {
        const vname = vp[0], mock = appMock(), appHtml = fs.readFileSync(path.join(REPO, 'web', 'app.html'), 'utf8');
        const wanted = APP_PAGES.filter((pn) => !ONLY || (bname + ' ' + vname + ' app-' + pn + ' app-stress').indexOf(ONLY) >= 0);
        if (!wanted.length) { continue; }
        const ctx = await browser.newContext({ viewport: { width: vp[1], height: vp[2] }, deviceScaleFactor: 1, colorScheme: 'dark' });
        await ctx.route('**/*', async (r) => {
          const u = new URL(r.request().url()), p = +u.port || 80;
          if (p !== PORT && (p === 8765 || (p >= 8790 && p <= 8799) || /\.local$/i.test(u.hostname))) { return r.abort(); }
          if (p !== PORT) { return r.continue(); }
          if (u.pathname === '/app') { return r.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: appHtml }); }
          if (u.pathname.indexOf('/app/api/') === 0 || u.pathname.indexOf('/setup/api/') === 0) {
            return r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(mock[u.pathname] || {}) });
          }
          return r.continue();
        });
        for (const pn of wanted) {
          const pg = 'app-' + pn, name = 'app-stress', errs = [], page = await ctx.newPage();
          page.on('pageerror', (e) => errs.push(e.message));
          let found = [];
          try {
            await page.goto(BASE + '/app#s=' + APP_SESSION + '&go=' + pn);
            await page.waitForTimeout(1200);
            await page.evaluate(unmark);
            found = await page.evaluate(checks, { expect: [], root: null });
            (await touchCheck(page, bname, null)).forEach((f) => found.push(f));
            const seen = await page.evaluate((q) => q.map((x) => document.querySelectorAll(x[0]).length), [['#md-list > *'], ['#hl-rows > li'], ['#dv-on > *, #dv-off > *'], ['#ov-name']]);
            const need = { modules: [0, 30], health: [1, 40], devices: [2, 14], overview: [3, 1] }[pn];
            if (need && seen[need[0]] < need[1]) { found.push({ kind: 'JS', msg: 'the stress data did not render: ' + pn + ' shows ' + seen[need[0]] + ' of ' + need[1] + ' rows' }); }
            if (pn === 'overview' && !(await page.evaluate(() => document.getElementById('ov-name').textContent.length >= 60))) { found.push({ kind: 'JS', msg: 'the 60-character PC name did not render' }); }
          } catch (e) { found = [{ kind: 'JS', msg: 'the app page did not load: ' + String(e.message).split('\n')[0] }]; }
          errs.forEach((e) => found.push({ kind: 'JS', msg: 'page error: ' + e }));
          total++;
          const label = bname + ' ' + vname + ' ' + pg + ' ' + name, file = bname + '-' + vname + '-' + pg + '-' + name + '.png';
          const gk = pg + ' ' + name; groups[gk] = groups[gk] || { total: 0, failed: 0 }; groups[gk].total++;
          if (found.length) {
            failed++; groups[gk].failed++;
            console.log('FAIL ' + label);
            found.slice(0, 5).forEach((f) => console.log('     ' + f.kind + ' ' + f.msg.slice(0, 230)));
            if (found.length > 5) { console.log('     ... ' + (found.length - 5) + ' more'); }
            found.forEach((f) => { kinds[f.kind] = (kinds[f.kind] || 0) + 1; });
            fails.push({ browser: bname, vp: vname, page: pg, name, found: found.map((f) => f.kind + ' ' + f.msg) });
            if ((shotCount[pg] || 0) < 2) { shotCount[pg] = (shotCount[pg] || 0) + 1; shots++; await page.evaluate(mark).catch(() => {}); await page.screenshot({ path: path.join(SHOTS, file) }); }
          } else { console.log('PASS ' + label); }
          await page.close();
        }
        await ctx.close();
      }
      await browser.close();
    }
  } finally {
    stopDemo(demo);
  }
  fs.writeFileSync(path.join(SHOTS, 'failures.json'), JSON.stringify(fails, null, 1));
  const byGroup = Object.keys(groups).sort().map((k) => (groups[k].failed ? 'FAIL ' : 'PASS ') + k + ': ' + (groups[k].total - groups[k].failed) + ' of ' + groups[k].total + ' pass').join('\n');
  fs.writeFileSync(path.join(SHOTS, 'summary.txt'), byGroup + '\n\n' + total + ' cases, ' + (total - failed) + ' pass, ' + failed + ' fail. Findings by kind: ' + JSON.stringify(kinds) + '. Scroll areas touch-tested: ' + touched + '\n');
  console.log('\n' + byGroup);
  console.log('\nscroll areas touch-tested: ' + touched);
  console.log('\n' + total + ' cases: ' + (total - failed) + ' PASS, ' + failed + ' FAIL. Findings by kind: ' + JSON.stringify(kinds) + '. Shots: ' + SHOTS + ' (' + shots + ' failure shots)');
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
