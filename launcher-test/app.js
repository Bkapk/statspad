// Throwaway test: can an installed HTTPS page talk to a PC on the LAN over plain http:// and ws://?
'use strict';
const $ = id => document.getElementById(id);
const rows = {
  secure: 'Secure page', app: 'Opened as an app', perm: 'Local network permission',
  http: 'Reach the PC (http)', image: 'Load a picture', live: 'Live data (ws)',
};
const result = {};
let run = 0, sock, prompt;

for (const [id, name] of Object.entries(rows)) {
  const li = document.createElement('li');
  li.append(document.createElement('b'), name, document.createElement('small'));
  li.id = id;
  $('list').append(li);
  show(id, 'wait', '');
}

function show(id, state, detail) {
  result[id] = state + (detail ? ' (' + detail + ')' : '');
  $(id).className = state;
  $(id).firstChild.textContent = { ok: 'OK', bad: 'Failed', wait: 'Waiting' }[state];
  $(id).lastChild.textContent = detail;
}

// Private IPv4 only: Chrome's plain-http exemption needs a private address, and a link must not aim this elsewhere.
function address(text) {
  const m = /^(?:http:\/\/)?(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3}):(\d{1,5})\/?$/.exec(text.trim());
  if (!m) { return null; }
  const [a, b, c, d, port] = m.slice(1).map(Number);
  if (a > 255 || b > 255 || c > 255 || d > 255 || port < 1 || port > 65535) { return null; }
  if (!(a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168))) { return null; }
  return [a, b, c, d].join('.') + ':' + port;
}

async function permission() {
  for (const name of ['local-network', 'local-network-access']) {     // Chrome renamed it
    try { return (await navigator.permissions.query({ name })).state; } catch (e) { /* unknown name */ }
  }
  return 'not known to this browser';
}

async function connect(pc) {
  const mine = ++run;
  if (sock) { sock.close(); }
  for (const id of ['perm', 'http', 'image', 'live']) { show(id, 'wait', ''); }
  try {
    const r = await fetch('http://' + pc + '/hello', { cache: 'no-store' });
    if (!r.ok) { throw new Error('HTTP ' + r.status); }
    const name = (await r.json()).name;
    if (mine !== run) { return; }
    show('http', 'ok', name);
  } catch (e) {
    if (mine !== run) { return; }
    show('http', 'bad', String(e));
  }
  const p = await permission();
  if (mine !== run) { return; }
  show('perm', p === 'granted' ? 'ok' : p === 'denied' ? 'bad' : 'wait', p);
  live(pc, mine);
  try {
    const r = await fetch('http://' + pc + '/picture', { cache: 'no-store' });
    if (!r.ok) { throw new Error('HTTP ' + r.status); }
    const blob = await r.blob();
    if (mine !== run) { return; }
    URL.revokeObjectURL($('art').src);
    $('art').src = URL.createObjectURL(blob);
    await $('art').decode();
    show('image', 'ok', '');
  } catch (e) {
    if (mine === run) { show('image', 'bad', String(e)); }
  }
}

function live(pc, mine) {
  let n = 0;
  try { sock = new WebSocket('ws://' + pc + '/ws'); } catch (e) { show('live', 'bad', String(e)); return; }
  sock.onmessage = ev => { if (mine === run) { show('live', 'ok', ++n + ' updates, PC clock ' + ev.data); } };
  sock.onclose = ev => { if (mine === run) { show('live', 'bad', 'closed after ' + n + ' updates, code ' + ev.code); } };
}

$('form').addEventListener('submit', ev => {
  ev.preventDefault();
  const pc = address($('pc').value);
  $('pc').setCustomValidity(pc ? '' : 'Use the address the PC shows, like 192.168.1.20:8799');
  if (!$('pc').reportValidity()) { return; }
  localStorage.setItem('pc', pc);
  connect(pc);
});
$('pc').addEventListener('input', () => $('pc').setCustomValidity(''));

window.addEventListener('beforeinstallprompt', ev => { ev.preventDefault(); prompt = ev; $('install').hidden = false; });
window.addEventListener('appinstalled', () => { $('install').hidden = true; });
$('install').addEventListener('click', () => { $('install').hidden = true; prompt.prompt(); });

$('copy').addEventListener('click', async () => {
  const text = Object.entries(rows).map(([id, name]) => name + ': ' + result[id]).join('\n') + '\n' + navigator.userAgent;
  try { await navigator.clipboard.writeText(text); $('copy').textContent = 'Copied'; }
  catch (e) { $('copy').textContent = 'Could not copy. Take a screenshot instead.'; }
});

show('secure', isSecureContext ? 'ok' : 'bad', '');
const app = matchMedia('(display-mode: standalone)').matches;
show('app', app ? 'ok' : 'wait', app ? '' : 'in a browser tab');

// A link only fills the address in; connecting to a new PC takes a tap.
// 'linked' keeps it for the installed app, which opens without the link. Install comes first: once a page has talked
// to plain http, Chrome counts it as not secure and won't install it.
const saved = address(localStorage.getItem('pc') || ''), linked = address(new URLSearchParams(location.hash.slice(1)).get('pc') || '');
if (linked) { localStorage.setItem('linked', linked); }
$('pc').value = linked || saved || address(localStorage.getItem('linked') || '') || '';
if (saved && (!linked || linked === saved)) { connect(saved); }
