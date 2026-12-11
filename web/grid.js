/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Statspad's Home grid, shared by the dashboard (index.html) and the PC app's Home layout page (app.html), so the
   preview and the screen can't disagree. Strict ES5 for Safari 9 (tools/check_es5.js checks it): no CSS Grid there,
   so tiles get absolute positions from here.

   A layout is an ordered list of tiles {id, w, h} in cells (an older {id, size} of small, medium or large still
   works). Tiles fill rows first-fit from the top left, in list order: the same list always packs the same way.
   Modes:
     land    a tablet in landscape: 6 columns, about 4 rows fill the screen
     port    a tablet upright: 4 columns; the page scrolls
     phone1  a phone upright: 1 column; every tile full width, its height kept (one-row tiles may be shorter: PHEIGHT)
     phone2  a phone sideways: 2 columns; a tile 1 column wide (2 when it is full width on a tablet), its height kept
   A tile is never wider than the columns it gets. */
var Grid = (function () {
  'use strict';
  var NAMED = { small: [1, 1], medium: [2, 1], large: [2, 2] };
  var PHEIGHT = { lock: 112, uptime: 112, volume: 124, audio: 124, talk: 124 };   /* one-column phone heights, px */
  var COLS = { land: 6, port: 4, phone1: 1, phone2: 2 };

  /* [w, h] of a tile: its cells, else its old size name, else 1x1 */
  function cells(t) {
    if (t && typeof t.w === 'number' && typeof t.h === 'number' && t.w >= 1 && t.h >= 1) { return [Math.floor(t.w), Math.floor(t.h)]; }
    return NAMED[t && t.size] || NAMED.small;
  }
  /* the face a tile draws: 1x1 small; one row, two or more wide medium; two rows or more large */
  function face(w, h) { return w === 1 && h === 1 ? 'small' : h === 1 ? 'medium' : 'large'; }
  function isPhone(mode) { return mode === 'phone1' || mode === 'phone2'; }
  /* the exact cell a tile's face is drawn for, from its placed w x h (tiles without a face for it use `face`):
     a strip (4 or more wide, one high) is '6x1'. A phone draws small/medium/large ('2x1', '2x2'), except a tile that is
     1 wide and tall anywhere ('1x2'), which fits its one column as it is. */
  var FACECELL = { small: '2x1', medium: '2x1', large: '2x2' };
  function cell(w, h, w0, phone, f) {
    if (phone) { return w0 === 1 && h > 1 ? '1x2' : FACECELL[f]; }
    return h === 1 && w >= 4 ? '6x1' : w + 'x' + h;
  }

  /* first-fit packing: {items: [{id, w, h, r, c, face, cell}], rows} */
  function pack(list, mode) {
    var cols = COLS[mode] || 6, phone = isPhone(mode), occ = [], out = [], rows = 0, i, r, c, y, x, found;
    function free(r0, c0, w, h) {
      if (c0 + w > cols) { return false; }
      for (y = r0; y < r0 + h; y++) { for (x = c0; x < c0 + w; x++) { if (occ[y] && occ[y][x]) { return false; } } }
      return true;
    }
    for (i = 0; i < (list || []).length; i++) {
      var d = cells(list[i]), f = face(d[0], d[1]), h = d[1];
      var w = phone ? (d[0] >= 6 ? cols : 1) : Math.min(d[0], cols);
      found = false;
      for (r = 0; !found; r++) { for (c = 0; c < cols; c++) { if (free(r, c, w, h)) { found = true; break; } } }
      r--;
      for (y = r; y < r + h; y++) { occ[y] = occ[y] || []; for (x = c; x < c + w; x++) { occ[y][x] = true; } }
      if (phone && f === 'small') { f = 'medium'; }                /* a full-width small tile draws its wider face */
      out.push({ id: list[i].id, w: w, h: h, r: r, c: c, face: f, cell: cell(w, h, d[0], phone, f) });
      rows = Math.max(rows, r + h);
    }
    return { items: out, rows: rows };
  }

  /* pixel boxes inside a Home area W x H (H matters only in landscape):
     {items: [{id, w, h, r, c, face, cell, x, y, width, height}], cols, gap, cw, rh, rows, height} */
  function place(list, W, H, mode) {
    var cols = COLS[mode] || 6, phone = isPhone(mode), gap = phone ? 12 : 14, pk = pack(list, mode), i, t, y = 0;
    var cw = (W - (cols - 1) * gap) / cols, rh = phone ? 150 : mode === 'port' ? cw * 0.92 : Math.min(cw, (H - 3 * gap) / 4);
    for (i = 0; i < pk.items.length; i++) {
      t = pk.items[i];
      t.x = Math.round(t.c * (cw + gap));
      t.y = Math.round(t.r * (rh + gap));
      t.width = Math.round(t.w * cw + (t.w - 1) * gap);
      t.height = Math.round(t.h * rh + (t.h - 1) * gap);
      if (cols === 1) { t.height = t.h > 1 ? t.height : PHEIGHT[t.id] || rh; t.y = y; y += t.height + gap; }  /* a single list: each tile at its own height */
    }
    var full = cols === 1 ? y - gap : pk.rows * (rh + gap) - gap;
    return { items: pk.items, cols: cols, gap: gap, cw: cw, rh: rh, rows: pk.rows, height: Math.max(0, Math.round(full)) };
  }

  return { NAMED: NAMED, PHEIGHT: PHEIGHT, COLS: COLS, cells: cells, face: face, cell: cell, pack: pack, place: place };
}());
