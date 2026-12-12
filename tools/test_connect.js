// SPDX-License-Identifier: AGPL-3.0-or-later
// Runs the page's pure connection logic (the connect-core block in web/index.html) in node and checks it.
// Usage: node tools/test_connect.js   (tests/test_connect.py runs it with the other tests)
var fs = require('fs'), path = require('path'), vm = require('vm'), assert = require('assert'), crypto = require('crypto');
var html = fs.readFileSync(path.join(__dirname, '..', 'web', 'index.html'), 'utf8');
var m = /\/\* connect-core:start[^\n]*\n([\s\S]*?)\/\* connect-core:end \*\//.exec(html);
if (!m) { console.error('connect-core block not found'); process.exit(1); }
var ctx = {};
vm.runInNewContext(m[1] + '\nthis.CC = CC;', ctx);
var CC = ctx.CC, n = 0;
function eq(a, b, msg) { assert.deepStrictEqual(JSON.parse(JSON.stringify(a)), b, msg); n++; }
var KEY = 'AbC_d-123456789xyz12', SID = 's0123456789abcdef';  // gitleaks:allow (fake test value)

// #k= handoff: the key and screen id, a pairing code and the page come from the fragment; nothing malformed
eq(CC.parseHash('#k=' + KEY + '&i=' + SID + '&p=media'), { k: KEY, i: SID, p: 'media' });
eq(CC.parseHash('#k=' + KEY + '&p=media'), { p: 'media' }, 'a key without its screen id is dropped');
eq(CC.parseHash('#i=' + SID), {}, 'an id without a key is dropped');
eq(CC.parseHash('#pair=123456'), { pair: '123456' });
eq(CC.parseHash('#k=short&i=' + SID), {}, 'too short for a key');
eq(CC.parseHash('#k=%3Cscript%3Ealert(1)%3C%2Fscript%3E&i=' + SID), {}, 'not key characters');
eq(CC.parseHash('#k=' + KEY + '&i=s<x>'), {}, 'not an id');
eq(CC.parseHash('#pair=12345&p=../x&k=%E0%A4%A'), {}, 'bad code, bad page, broken escape');
eq(CC.parseHash(''), {});
eq(CC.parseHash('#token=abc&x=1'), {}, 'unknown names ignored');

// the QR's pairing link: token, other LAN addresses (private only, at most 2), .local name, device id
var TOK = 'Q2l0eS1vZi1kcmVhbXMtMQ';
eq(CC.parseHash('#t=' + TOK + '&a=192.168.1.7,10.0.0.5&n=statspad-desk.local&id=0123456789abcdef'),
  { t: TOK, a: ['192.168.1.7', '10.0.0.5'], n: 'statspad-desk.local', id: '0123456789abcdef' });
eq(CC.parseHash('#t=' + TOK + 'x'), {}, 'a token is exactly 22 characters');
eq(CC.parseHash('#t=' + TOK.slice(0, 21) + '<'), {}, 'not token characters');
eq(CC.parseHash('#a=8.8.8.8,192.168.1.300,172.32.0.1,172.20.0.1,100.64.0.9,10.1.1.1').a, ['172.20.0.1', '100.64.0.9'],
  'public, malformed and non-private addresses are dropped; at most 2 kept');
eq(CC.parseHash('#n=evil.example.com'), {}, 'only a .local name');
eq(CC.parseHash('#n=<b>x</b>.local'), {}, 'no markup in the name');
eq(CC.parseHash('#id=XYZ'), {}, 'id is 16 hex digits');
// the proof the page sends and the key it unwraps match the PC (pairing.submit_link)
var LN = '00112233445566778899aabbccddeeff', LKEY = 'abcDEF_ghi-JKLmno12345';  // gitleaks:allow (fake test values)
eq(CC.linkProof(TOK, LN), crypto.createHmac('sha256', TOK).update('link|' + LN).digest('hex'));
var pad = crypto.createHmac('sha256', TOK).update('wrap|' + LN).digest();
var wrapped = Buffer.from(LKEY).map(function (c, i) { return c ^ pad[i]; }).toString('hex');
eq(CC.unwrap(TOK, LN, wrapped), LKEY, 'unwraps the key');
eq(CC.unwrap('R2l0eS1vZi1kcmVhbXMtMQ', LN, wrapped), null, 'another token gives garbage, refused');
eq(CC.unwrap(TOK, LN, 'zz'), null, 'malformed');
eq(CC.lanIp('192.168.0.1') && !CC.lanIp('1.1.1.1'), true);

// moving: key and id only ever go in the fragment, never in the query string
var url = CC.moveUrl('192.168.1.35', 8790, KEY, SID, 'home');
eq(url, 'http://192.168.1.35:8790/#k=' + KEY + '&i=' + SID + '&p=home');
eq(url.indexOf('?'), -1);
eq(CC.moveUrl('fe80::1', 8790, KEY, SID), 'http://[fe80::1]:8790/#k=' + KEY + '&i=' + SID);
eq(CC.parseHash('#' + url.split('#')[1]), { k: KEY, i: SID, p: 'home' }, 'round trip');

// the ring search: nearest first, the whole /24 once, no .0/.255, skips the address that failed
var r = CC.ring('192.168.1.20', ['192.168.1.20']);
eq(r.slice(0, 4), ['192.168.1.19', '192.168.1.21', '192.168.1.18', '192.168.1.22']);
eq(r.length, 253);
eq(r.indexOf('192.168.1.0') + r.indexOf('192.168.1.255'), -2);
var uniq = {}; r.forEach(function (a) { uniq[a] = 1; }); eq(Object.keys(uniq).length, 253);
eq(CC.ring('10.0.0.1', [])[0], '10.0.0.1');
eq(CC.ring('10.0.0.254', []).slice(0, 3), ['10.0.0.254', '10.0.0.253', '10.0.0.252']);
eq(CC.ring('statspad-pc.local', []), []);
eq(CC.ring('300.1.1.1', []), []);
// 150 nearest come before the pause: from .20 that reaches up to .150; .160 waits for the second batch
eq(r.slice(0, 150).indexOf('192.168.1.44') >= 0, true);
eq(r[149], '192.168.1.151');
eq(r.slice(0, 150).indexOf('192.168.1.160') >= 0, false);

// ports: the last known one and this page's own first, then 8790-8799; never 8765 (iPad Control Deck v2)
var RANGE = [8790, 8791, 8792, 8793, 8794, 8795, 8796, 8797, 8798, 8799];
eq(CC.portList(8790, 8790), RANGE, 'the usual case: the whole range, once each');
eq(CC.portList(8792, 8790), [8792].concat(RANGE.filter(function (p) { return p !== 8792; })), 'last known port first');
eq(CC.portList(51234, 8790), [51234].concat(RANGE), 'a port outside the range (the OS gave it) is kept');
eq(CC.portList(undefined, 80), [80].concat(RANGE));
eq(CC.portList(8765, 8765), RANGE, '8765 is never asked');
eq(CC.portList('x', 0).length, 10);
// the nearby search: every address at the first port before any other port; every pair once
var sw = CC.sweep(['10.0.0.2', '10.0.0.3'], [8791, 8790, 8792]);
eq(sw.slice(0, 2), [{ host: '10.0.0.2', port: 8791 }, { host: '10.0.0.3', port: 8791 }]);
eq(sw.length, 6);
eq(CC.sweep(r, CC.portList(8790, 8790)).length, 2530, 'the whole /24 at all ten ports');
eq(CC.sweep(r, CC.portList(8790, 8790)).slice(0, 253).every(function (t) { return t.port === 8790; }), true);
// a moved PC: the key goes to the new origin in the fragment, for the new port
eq(CC.moveUrl('192.168.1.35', 8792, KEY, SID, 'home'), 'http://192.168.1.35:8792/#k=' + KEY + '&i=' + SID + '&p=home');

// last addresses: newest first, IPv4 only, no repeats, at most 4
eq(CC.remember(['192.168.1.20', '192.168.1.21'], ['192.168.1.35', '192.168.1.20', 'pc.local']),
   ['192.168.1.35', '192.168.1.20', '192.168.1.21']);
eq(CC.remember(['1.1.1.1', '1.1.1.2', '1.1.1.3', '1.1.1.4'], ['1.1.1.5']).length, 4);

// a first filter only (the id is public): another id, another app, or no known id is never ours
eq(CC.isOurs({ app: 'statspad', id: 'abc' }, 'abc'), true);
eq(CC.isOurs({ app: 'statspad', id: 'other' }, 'abc'), false);
eq(CC.isOurs({ app: 'something', id: 'abc' }, 'abc'), false);
eq(CC.isOurs(null, 'abc'), false);
eq(CC.isOurs({ app: 'statspad', id: 'x' }, undefined), false, 'not known yet: nothing is ours');
eq(CC.isOurs({ app: 'statspad', id: '' }, ''), false);

// Home Screen handoff: #h=&n=&s= only counts as a whole, and n as a .local name still works
var HH = 'ab'.repeat(32), HN = 'cd'.repeat(16), HS = 's0123456789abcdef';
eq(CC.parseHash('#h=' + HH + '&n=' + HN + '&s=' + HS), { h: HH, hn: HN, hs: HS }, 'handoff fragment');
eq(CC.parseHash('#h=' + HH + '&n=' + HN), {}, 'no screen id: dropped');
eq(CC.parseHash('#h=' + HH + '&s=' + HS), {}, 'no nonce: dropped');
eq(CC.parseHash('#n=' + HN + '&s=' + HS), {}, 'no h: dropped');
eq(CC.parseHash('#h=' + HH.slice(1) + '&n=' + HN + '&s=' + HS), {}, 'h is 64 hex');
eq(CC.parseHash('#h=' + HH + '&n=' + HN.slice(1) + '&s=' + HS), {}, 'n is 32 hex');
eq(CC.parseHash('#h=' + HH + '&n=' + HN + '&s=x<y>'), {}, 'bad screen id');
eq(CC.parseHash('#t=' + TOK + '&n=statspad-desk.local'), { t: TOK, n: 'statspad-desk.local' }, '.local name unaffected');
// the same HMACs the PC computes (pairing.handoff_key, submit_resume), and the key unwraps with h
eq(CC.handoffKey(KEY, HN), crypto.createHmac('sha256', KEY).update('handoff|' + HN).digest('hex'));
var HC = 'ef'.repeat(16);
eq(CC.resumeProof(HH, HN, HC), crypto.createHmac('sha256', HH).update('resume|' + HN + '|' + HC).digest('hex'));
var hpad = crypto.createHmac('sha256', HH).update('wrap|' + HC).digest(), hw = '';
for (var hi = 0; hi < 22; hi++) { hw += ('0' + (LKEY.charCodeAt(hi) ^ hpad[hi]).toString(16)).slice(-2); }
eq(CC.unwrap(HH, HC, hw), LKEY, 'child key unwraps with h');
eq(CC.unwrap(HH.replace(/a/g, 'b'), HC, hw), null, 'another h refuses');

// SHA-256 and HMAC-SHA256 in ES5 agree with node's crypto (FIPS 180-2 and RFC 4231 vectors, plus random input)
// setup.html carries its own copy of the same block (SHA-256 .. hmac, up to store()): same vectors
var shtml = fs.readFileSync(path.join(__dirname, '..', 'web', 'setup.html'), 'utf8');
var sm = /(var K256 = [\s\S]*?)\n\s*function store\(/.exec(shtml);
if (!sm) { console.error('setup.html SHA-256 block not found'); process.exit(1); }
var sctx = {};
vm.runInNewContext(sm[1] + '\nthis.sha256hex = function (s) { return hex(sha256(utf8(s))); }; this.hmac = hmac;', sctx);
[['index.html', CC], ['setup.html', sctx]].forEach(function (impl) {
  var L = impl[0], H = impl[1];
  eq(H.sha256hex(''), 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855', L);
  eq(H.sha256hex('abc'), 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad', L);
  eq(H.sha256hex('abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq'),
     '248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1', L);
  eq(H.hmac('Jefe', 'what do ya want for nothing?'), '5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843', L);
  for (var i = 0; i < 40; i++) {
    var k = crypto.randomBytes(i * 3).toString('base64'), msg = crypto.randomBytes(i * 7).toString('hex') + 'é✓';
    eq(H.hmac(k, msg), crypto.createHmac('sha256', Buffer.from(k, 'utf8')).update(msg, 'utf8').digest('hex'), L + ' hmac ' + i);
  }
});

// nonces: 128 bits from the CSPRNG, or nothing (then the page never moves its key)
var nn = CC.nonce(crypto.webcrypto);
eq(/^[0-9a-f]{32}$/.test(nn), true);
eq(CC.nonce(crypto.webcrypto) !== nn, true);
eq(CC.nonce(null), null);
eq(CC.nonce({}), null);
eq(CC.nonce({ getRandomValues: function () { throw new Error('no'); } }), null);

// the proof: only an answer for this nonce, this host and this port counts (same formula as statspad/pairing.py)
function pyProof(key, nonce, host, port) {
  var pk = crypto.createHmac('sha256', key).update('proof').digest('hex');
  return crypto.createHmac('sha256', pk).update(nonce + '|' + host + '|' + port).digest('hex');
}
var N = 'ab'.repeat(16), good = { app: 'statspad', id: 'x', proof: pyProof(KEY, N, '192.168.1.35', 8790) };
eq(CC.proofOk(good, KEY, N, '192.168.1.35', 8790), true);
eq(CC.proofOk(good, KEY, N, '192.168.1.36', 8790), false, 'relayed: signed for another address');
eq(CC.proofOk(good, KEY, N, '192.168.1.35', 8791), false, 'another port');
eq(CC.proofOk(good, KEY, 'cd'.repeat(16), '192.168.1.35', 8790), false, 'an old answer for another nonce');
eq(CC.proofOk(good, 'another-key-123456789', N, '192.168.1.35', 8790), false, 'another screen');
eq(CC.proofOk({ app: 'statspad', id: 'x' }, KEY, N, '192.168.1.35', 8790), false, 'no proof at all');
eq(CC.proofOk(good, KEY, null, '192.168.1.35', 8790), false, 'no nonce');
eq(CC.proofOk({ app: 'statspad', proof: pyProof(KEY, N, '192.168.1.35', 80) }, KEY, N, '192.168.1.35', 80), true);

// before signing in: another Statspad that took the old address is never answered (and the pairing is kept)
var other = { app: 'statspad', id: 'y', proof: pyProof('the-other-pcs-key-0001', N, '192.168.1.35', 8790) };
eq(CC.verdict(good, 'x', KEY, N, '192.168.1.35', 8790), 'ours');
eq(CC.verdict(good, '', KEY, N, '192.168.1.35', 8790), 'ours', 'new browser, id not known yet: the proof decides');
eq(CC.verdict(other, 'x', KEY, N, '192.168.1.35', 8790), 'other', 'a different device id');
eq(CC.verdict(other, '', KEY, N, '192.168.1.35', 8790), 'unproven', 'id unknown and no valid proof');
eq(CC.verdict(dict(good, { id: 'y' }), 'x', KEY, N, '192.168.1.35', 8790), 'other', 'right proof, wrong id');
eq(CC.verdict({ app: 'statspad', id: 'x' }, 'x', KEY, N, '192.168.1.35', 8790), 'unproven', 'same id, no proof');
eq(CC.verdict(good, 'x', KEY, N, '192.168.1.36', 8790), 'unproven', 'relayed');
eq(CC.verdict({ app: 'other' }, 'x', KEY, N, '192.168.1.35', 8790), 'none');
eq(CC.verdict(null, 'x', KEY, N, '192.168.1.35', 8790), 'none');
function dict(a, b) { return Object.assign({}, a, b); }

// socket messages act only on the current socket, in order: proven challenge -> auth result -> data/revoked
var fresh = { current: true, proven: false, signed: false }, proven = dict(fresh, { proven: true }),
  signed = dict(proven, { signed: true }), stale = dict(signed, { current: false });
var UNPAIRED = { type: 'auth', ok: false, error: 'unpaired' }, REVOKED = { type: 'revoked' };
eq(CC.sockStep(fresh, { type: 'challenge', n: N }, 'ours'), 'answer');
eq(CC.sockStep(fresh, { type: 'challenge', n: N }, 'unproven'), 'refuse', 'unproven challenge: never answered');
eq(CC.sockStep(fresh, { type: 'challenge', n: N }, 'other'), 'refuse');
eq(CC.sockStep(proven, { type: 'challenge', n: N }, 'ours'), 'ignore', 'a second challenge');
eq(CC.sockStep(fresh, UNPAIRED), 'ignore', 'unpaired before the proof: the key stays');
eq(CC.sockStep(fresh, REVOKED), 'ignore', 'revoked before sign-in: the key stays');
eq(CC.sockStep(proven, REVOKED), 'ignore', 'revoked before the auth result');
eq(CC.sockStep(proven, UNPAIRED), 'failed', 'the proven PC says unpaired: forget');
eq(CC.sockStep(proven, { type: 'auth', ok: true }), 'signed');
eq(CC.sockStep(signed, UNPAIRED), 'ignore', 'a second auth result');
eq(CC.sockStep(signed, REVOKED), 'revoked');
eq(CC.sockStep(signed, { type: 'stats' }), 'data');
eq(CC.sockStep(fresh, { type: 'stats' }), 'ignore', 'no data before sign-in');
eq(CC.sockStep(stale, UNPAIRED), 'ignore', 'stale socket: unpaired ignored');
eq(CC.sockStep(stale, REVOKED), 'ignore', 'stale socket: revoked ignored');
eq(CC.sockStep(dict(proven, { current: false }), UNPAIRED), 'ignore');
eq(CC.sockStep(stale, { type: 'challenge', n: N }, 'ours'), 'ignore');
eq(CC.sockStep(fresh, {}), 'ignore');
eq(CC.sockStep(null, REVOKED), 'ignore');

// manual address in the doctor
eq(CC.parseAddr(' http://192.168.1.20:8791/x ', 8790), { host: '192.168.1.20', port: 8791 });
eq(CC.parseAddr('pc.local', 8790), { host: 'pc.local', port: 8790 });
eq(CC.parseAddr('[fe80::1]:8790', 80), { host: 'fe80::1', port: 8790 });
eq(CC.parseAddr('bad host!', 8790), null);
eq(CC.parseAddr('1.2.3.4:99999', 8790), null);

// the installable app: its PC is at a private address and port, and the pairing link survives the hand-over
eq(CC.appAddr('192.168.1.20:8790'), { host: '192.168.1.20', port: 8790 });
['8.8.8.8:80', '100.64.1.2:8790', 'pc.local:8790', '192.168.1.20', '192.168.1.20:0', '192.168.1.20:70000', '192.168.1.999:80', '', null].forEach(function (v) {
  eq(CC.appAddr(v), null, String(v));
});
var TOK = 'A'.repeat(22), LINK = CC.parseHash('#t=' + TOK + '&a=10.0.0.5&n=statspad-pc.local&id=0123456789abcdef');
eq(JSON.stringify(CC.parseHash(CC.appHash('192.168.1.20:8790', LINK))), JSON.stringify(dict({ at: '192.168.1.20:8790' }, LINK)));
eq(CC.parseHash(CC.appHash('192.168.1.20:8790', { pair: '123456' })), { at: '192.168.1.20:8790', pair: '123456' });
eq(CC.parseHash(CC.appHash('192.168.1.20:8790', null)), { at: '192.168.1.20:8790' });
eq(CC.parseHash('#at=evil.example:80'), {});

console.log('connect-core OK (' + n + ' checks)');
