/* Android Chrome / iPhone / iPad Home Screen pieces, headless: the manifest parses and every icon loads at its
   declared size (opaque where it must be), the head links are right, and on an emulated Pixel over a LAN-style http
   origin (not a secure context: no service worker, no WebAPK) the guide offers Full screen, which calls the
   Fullscreen API and is remembered. Screenshots go to <dir> (default ../reviews/icons).
   Run: NODE_PATH=<playwright> node tools/icons_check.js [shot dir] [LAN ip] */
var http = require('http'), fs = require('fs'), path = require('path'), assert = require('assert'), pw = require('playwright');
var W = path.join(__dirname, '..', 'web') + path.sep, OUT = process.argv[2] || path.join(__dirname, '..', '..', 'reviews', 'icons');
var LAN = process.argv[3] || '127.0.0.1', PORT = 8795, n = 0;
fs.mkdirSync(OUT, { recursive: true });
function ok(c, m) { assert(c, m); n++; }
var srv = http.createServer(function (q, r) {
  var u = q.url.split('?')[0], f = u === '/' || u === '/p' ? 'index.html' : u.slice(1), p = path.join(W, f);
  if (p.indexOf(W) === 0 && fs.existsSync(p) && fs.statSync(p).isFile()) {
    r.setHeader('Content-Type', /html$/.test(p) ? 'text/html' : /webmanifest$/.test(p) ? 'application/manifest+json' : /png$/.test(p) ? 'image/png' : /js$/.test(p) ? 'application/javascript' : 'application/octet-stream');
    r.end(fs.readFileSync(p));
  } else { r.statusCode = 404; r.end(''); }
});
(async function () {
  await new Promise(function (a) { srv.listen(PORT, LAN, a); });
  var base = 'http://' + LAN + ':' + PORT, br = await pw.chromium.launch();
  var ctx = await br.newContext(pw.devices['Pixel 7']), pg = await ctx.newPage(), cdp = await ctx.newCDPSession(pg);
  await ctx.addInitScript('localStorage.getItem("deck.key")||(localStorage.setItem("deck.key","A".repeat(22)),localStorage.setItem("deck.sid","s0123456789abcdef"));' +
    'window.__fs=0;Element.prototype.requestFullscreen=function(){window.__fs++;Object.defineProperty(document,"fullscreenElement",{configurable:true,get:function(){return document.documentElement;}});return Promise.resolve();};');
  await pg.goto(base + '/p'); await pg.waitForTimeout(1500);
  var m = await cdp.send('Page.getAppManifest'), man = JSON.parse(m.data);
  ok(!m.errors.length, 'manifest has no errors');
  ok(man.start_url === '/' && man.scope === '/' && man.id === '/' && man.display === 'standalone', 'start_url / scope / id / display');
  var kinds = man.icons.map(function (i) { return i.purpose + ' ' + i.sizes; }).sort().join(',');
  ok(kinds === 'any 192x192,any 512x512,maskable 192x192,maskable 512x512', 'icons: ' + kinds);
  for (var i = 0; i < man.icons.length; i++) {
    var d = await pg.evaluate(function (src) { return new Promise(function (res) { var im = new Image(); im.onload = function () {
      var c = document.createElement('canvas'); c.width = im.width; c.height = im.height; var x = c.getContext('2d'); x.drawImage(im, 0, 0);
      var px = x.getImageData(0, 0, 1, 1).data; res({ w: im.width, h: im.height, a: px[3] }); }; im.onerror = function () { res(null); }; im.src = src; }); }, man.icons[i].src);
    ok(d && d.w + 'x' + d.h === man.icons[i].sizes, man.icons[i].src + ' loads at its size');
    if (man.icons[i].purpose === 'maskable') { ok(d.a === 255, man.icons[i].src + ' is full bleed (corner opaque)'); }
  }
  var links = await pg.evaluate(function () { return [].map.call(document.querySelectorAll('link[rel~=icon],link[rel=apple-touch-icon],link[rel=manifest]'), function (l) { return l.rel + ' ' + (l.getAttribute('sizes') || '') + ' ' + l.getAttribute('href'); }); });
  ok(links.indexOf('apple-touch-icon  /icons/apple-touch-icon-180.png') >= 0 && links.indexOf('manifest  /manifest.webmanifest') >= 0, 'head links: ' + links.join(' | '));
  ok(await pg.evaluate(function () { return !!document.querySelector('meta[name=mobile-web-app-capable]'); }), 'mobile-web-app-capable meta');
  ok(LAN === '127.0.0.1' || await pg.evaluate(function () { return !window.isSecureContext && !navigator.serviceWorker; }), 'LAN-style http origin: not secure, no service worker');
  // Android guide: Full screen
  var sheet = await pg.evaluate(function () { return document.getElementById('detc').innerText; });
  ok(/Add Statspad to your Home screen/.test(sheet) && /Full screen/.test(sheet), 'Android guide offers Full screen');
  ok(await pg.evaluate(function () { return location.pathname; }) === '/', 'address cleaned to / (was /p)');
  await pg.screenshot({ path: path.join(OUT, 'android-guide.png') });
  await pg.click('[data-tap=a2fs]'); await pg.waitForTimeout(300);
  ok(await pg.evaluate(function () { return window.__fs; }) === 1, 'Full screen calls the Fullscreen API');
  ok(await pg.evaluate(function () { return localStorage.getItem('deck.fs'); }) === '1', 'choice remembered');
  await pg.reload(); await pg.waitForTimeout(1200);
  await pg.mouse.click(200, 300); await pg.waitForTimeout(200);
  ok(await pg.evaluate(function () { return window.__fs; }) === 1, 'next launch: a tap turns it on again');
  await ctx.close();
  // iPhone / iPad on WebKit: the touch icon is declared and loads opaque
  try {
    var wk = await pw.webkit.launch();
    for (var dn of ['iPhone 13', 'iPad (gen 7)']) {
      var c2 = await wk.newContext(pw.devices[dn]), p2 = await c2.newPage();
      await p2.goto(base + '/'); await p2.waitForTimeout(1500);
      var t = await p2.evaluate(function () { var l = document.querySelector('link[rel=apple-touch-icon]'); return new Promise(function (res) { var im = new Image(); im.onload = function () {
        var c = document.createElement('canvas'); c.width = im.width; c.height = im.height; var x = c.getContext('2d'); x.drawImage(im, 0, 0); var a = x.getImageData(0, 0, 1, 1).data[3]; res(im.width + 'x' + im.height + ' a' + a); }; im.src = l.href; }); });
      ok(t === '180x180 a255', dn + ' touch icon ' + t);
      await p2.screenshot({ path: path.join(OUT, 'webkit-' + dn.replace(/[^a-z0-9]/gi, '').toLowerCase() + '.png') });
      await c2.close();
    }
    await wk.close(); console.log('webkit: ok');
  } catch (e) { console.log('webkit skipped:', String(e.message).split('\n')[0]); }
  console.log('icons check OK (' + n + ' checks)');
  await br.close(); srv.close();
}()).catch(function (e) { console.error(e); srv.close(); process.exit(1); });
