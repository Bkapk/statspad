/* Home Screen handoff, in the page: a standalone app with #h=&n=&s= and no key posts a proof (never h), the
   fragment is gone from the address afterwards, and a refusal shows the plain message. Headless, a mock PC on
   127.0.0.1:8795. Run: node tools/handoff_check.js (needs playwright on NODE_PATH). */
var NS = 0; function ok2(c, m) { assert(c, m); NS++; }
var http = require('http'), fs = require('fs'), path = require('path'), assert = require('assert'), crypto = require('crypto');
var pw = require('playwright');
var HTML = fs.readFileSync(path.join(__dirname, '..', 'web', 'index.html'));
var GRID = fs.readFileSync(path.join(__dirname, '..', 'web', 'grid.js'));
var H = 'ab'.repeat(32), N = 'cd'.repeat(16), S = 's0123456789abcdef', seen = [], mode = 'ok';
var srv = http.createServer(function (req, res) {
  var b = '';
  req.on('data', function (d) { b += d; });
  req.on('end', function () {
    if (req.url.indexOf('/hello?') === 0) {
      var hm = /[?&]n=([0-9a-f]+)/.exec(req.url); if (!hm) { console.log('HELLO', req.url); res.statusCode = 400; res.end(''); return; } var hn = hm[1];
      res.setHeader('Content-Type', 'application/json');
      res.end(JSON.stringify({ app: 'statspad', id: '0123456789abcdef', proof: crypto.createHmac('sha256', crypto.createHmac('sha256', 'K'.repeat(22)).update('proof').digest('hex')).update(hn + '|127.0.0.1|8795').digest('hex') }));
      return;
    }
    if (req.url === '/pair/resume') {
      seen.push(b);
      var j = JSON.parse(b), pad = crypto.createHmac('sha256', H).update('wrap|' + j.c).digest(), k = 'A'.repeat(22), w = '';
      for (var i = 0; i < 22; i++) { w += ('0' + (k.charCodeAt(i) ^ pad[i]).toString(16)).slice(-2); }
      res.setHeader('Content-Type', 'application/json');
      if (mode === 'ok') { res.end(JSON.stringify({ status: 'approved', wrapped: w, screen: { id: 's1111111111' }, device: { id: '0123456789abcdef', name: 'PC' } })); }
      else { res.statusCode = 403; res.end(JSON.stringify({ error: 'expired', message: 'Link expired, enter the code.' })); }
      return;
    }
    if (req.url.split('?')[0] === '/' || req.url === '/p') { res.setHeader('Content-Type', 'text/html'); res.end(HTML); return; }
    if (req.url === '/grid.js') { res.setHeader('Content-Type', 'application/javascript'); res.end(GRID); return; }
    res.statusCode = 404; res.end('');
  });
});
(async function () {
  await new Promise(function (r) { srv.listen(8795, '127.0.0.1', r); });
  var br = await pw.chromium.launch(), fails = 0;
  async function run(m, standalone, hash) {
    mode = m; seen = [];
    var ctx = await br.newContext({ viewport: { width: 390, height: 844 } }), pg = await ctx.newPage(), urls = [];
    if (standalone) { await ctx.addInitScript('Object.defineProperty(navigator,"standalone",{get:function(){return true;}})'); }
    pg.on('pageerror', function (e) { console.log('PE', e.message); }); pg.on('request', function (r) { urls.push(r.url()); });
    await pg.goto('http://127.0.0.1:8795/' + hash);
    await pg.waitForTimeout(1200);
    var out = { url: pg.url(), body: seen[0] || '', pair: await pg.evaluate(function () { return localStorage.getItem('deck.key'); }),
      text: await pg.evaluate(function () { return document.body.innerText; }), urls: urls };
    await ctx.close();
    return out;
  }
  var frag = '#h=' + H + '&n=' + N + '&s=' + S, o;
  o = await run('ok', true, frag);
  assert(o.body && !o.body.includes(H), 'proof sent, never h');
  assert(JSON.parse(o.body).m.length === 64 && JSON.parse(o.body).n === N);
  assert(o.pair === 'A'.repeat(22), 'key stored from the unwrapped answer');
  assert(o.url.indexOf('#') < 0 && o.url.indexOf(H) < 0, 'fragment stripped');
  assert(o.urls.join(' ').indexOf(H) < 0, 'h never in a request');
  o = await run('bad', true, frag);
  assert(!o.pair && /Link expired, enter the code\./.test(o.text), 'refusal shows the plain message');
  assert(o.url.indexOf('#') < 0);
  o = await run('ok', false, frag);
  assert(!o.body && o.url.indexOf('#') < 0, 'not an installed app: never redeems, fragment stripped');
  // Safari side: one handoff request in flight; the latest reply's nonce is the one in the address
  var KEY = 'K'.repeat(22), SID = 's0123456789abcdef', N1 = '11'.repeat(16), N2 = '22'.repeat(16);
  var IOS = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1';
  var wk = [{ name: 'chromium', type: pw.chromium }];
  try { var wb = await pw.webkit.launch(); await wb.close(); wk.push({ name: 'webkit', type: pw.webkit }); } catch (e) { console.log('webkit skipped'); }
  for (var w of wk) {
    var b2 = await w.type.launch(), c2 = await b2.newContext({ viewport: { width: 390, height: 844 }, userAgent: IOS, hasTouch: true });
    var p2 = await c2.newPage();
    await p2.exposeFunction('hmacHex', function (k, m) { return crypto.createHmac('sha256', k).update(m).digest('hex'); });
    await c2.addInitScript('localStorage.setItem("deck.key","' + KEY + '");localStorage.setItem("deck.sid","' + SID + '");window.__sent=[];' +
      'function FakeWS(u){var me=this,cn=/[?&]c=([0-9a-f]+)/.exec(u)[1];window.__ws=me;me.readyState=0;me.send=function(t){var m=JSON.parse(t);window.__sent.push(m.type+(m.op?":"+m.op:""));' +
      'if(m.type==="auth"){setTimeout(function(){me.onmessage({data:JSON.stringify({type:"auth",ok:true,ticket:"",device:{id:"0123456789abcdef",name:"PC"},screen:{perms:["view"]}})});},20);}};' +
      'me.close=function(){};setTimeout(async function(){me.readyState=1;if(me.onopen){me.onopen({});}var n="ab".repeat(16),pr=await window.hmacHex(await window.hmacHex("' + KEY + '","proof"),cn+"|"+location.hostname.toLowerCase()+"|"+(+location.port||80));' +
      'me.onmessage({data:JSON.stringify({type:"challenge",app:"statspad",id:"0123456789abcdef",n:n,proof:pr})});},20);}' +
      'FakeWS.OPEN=1;FakeWS.CONNECTING=0;FakeWS.CLOSING=2;FakeWS.CLOSED=3;window.WebSocket=FakeWS;' +
      'window.__reply=function(n){window.__ws.onmessage({data:JSON.stringify({type:"handoff",n:n,ttl:120})});};');
    mode = 'ok';
    await p2.goto('http://127.0.0.1:8795/'); await p2.waitForTimeout(1500);
    var sent = await p2.evaluate(function () { return window.__sent.join(','); });
    ok2(/auth/.test(sent) && /handoff/.test(sent), w.name + ': the page signed in and asked for a handoff (' + sent + ')');
    await p2.evaluate(function () { var d = document.querySelector('#detc [data-tap=detclose]'); if (d) { d.click(); } });
    await p2.waitForTimeout(300);
    await p2.evaluate(function () { var a = document.querySelector('[data-tap=a2how]'); if (a) { a.click(); } });   // reopen the guide before the first reply
    await p2.waitForTimeout(300);
    sent = await p2.evaluate(function () { return window.__sent.filter(function (x) { return x === 'handoff'; }).length; });
    ok2(sent === 1, w.name + ': reopening the guide before the reply sends no second request (' + sent + ')');
    await p2.evaluate(function (n) { window.__reply(n); }, N1);
    var u = await p2.evaluate(function () { return location.hash; });
    ok2(u.indexOf('n=' + N1) >= 0 && u.indexOf('s=' + SID) >= 0, w.name + ': the reply puts its nonce in the address');
    ok2(await p2.evaluate(function () { return !document.querySelector('link[rel=manifest]'); }), w.name + ': manifest link removed while live');
    await p2.evaluate(function (n) { window.__reply(n); }, N2);          // a later reply (the PC ended the first nonce)
    u = await p2.evaluate(function () { return location.hash; });
    ok2(u.indexOf('n=' + N2) >= 0 && u.indexOf(N1) < 0, w.name + ': the latest reply wins');
    var tot = await p2.evaluate(function () { return window.__sent.join(','); });
    ok2(tot.indexOf('handoff:end') < 0, w.name + ': nothing ended early');
    await c2.close(); await b2.close();
  }
  console.log('handoff page checks OK (+' + NS + ' Safari-side checks)');
  await br.close(); srv.close();
}()).catch(function (e) { console.error(e); srv.close(); process.exit(1); });
