// SPDX-License-Identifier: AGPL-3.0-or-later
// The installable Android app only (go.statspad.app, tools/build_app.py; the PC never serves this): keeps a copy of the
// app's own files, so it opens when the internet is down. The newest version first, the copy when there is no answer in
// 3 s. Requests to the PC are never touched or stored.
self.addEventListener('install', function (e) {
  e.waitUntil(caches.open('app').then(function (c) { return c.addAll(['/', '/grid.js']); }));
  self.skipWaiting();
});
self.addEventListener('activate', function (e) { e.waitUntil(self.clients.claim()); });
self.addEventListener('fetch', function (e) {
  var q = e.request, u = new URL(q.url);
  if (q.method !== 'GET' || u.origin !== self.location.origin) { return; }
  var key = q.mode === 'navigate' ? '/' : u.pathname;
  e.respondWith(caches.open('app').then(function (c) {
    var net = fetch(q, { cache: 'no-cache' }).then(function (r) {
      if (!r.ok) { return r; }
      return c.put(key, r.clone()).then(function () { return r; });
    });
    var slow = new Promise(function (ok) { setTimeout(ok, 3000); }).then(function () { return c.match(key); });
    net['catch'](function () {});                              // answered below
    return Promise.race([net['catch'](function () { return c.match(key); }), slow]).then(function (r) { return r || net; });
  }));
});
