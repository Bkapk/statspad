// SPDX-License-Identifier: AGPL-3.0-or-later
// Parses every inline <script> in the pages, and every script file the pages load, as strict ES5 (Safari 9).
// Usage: node tools/check_es5.js [page.html|file.js ...]   (default: every web/*.html and web/*.js)
var fs = require('fs'), os = require('os'), path = require('path'), cp = require('child_process');
var web = path.join(__dirname, '..', 'web');
var files = process.argv.slice(2);
if (!files.length) files = fs.readdirSync(web).filter(function (f) { return /\.(html|js)$/.test(f); }).sort().map(function (f) { return path.join(web, f); });
var bad = 0;
files.forEach(function (file) {
  var html = fs.readFileSync(file, 'utf8');
  var re = /<script>([\s\S]*?)<\/script>/g, m, code = [];
  if (/\.js$/.test(file)) code.push(html);              // a script file (web/grid.js): all of it
  else while ((m = re.exec(html))) code.push(m[1]);
  var dir = fs.mkdtempSync(path.join(os.tmpdir(), 'statspad-es5-')), tmp = path.join(dir, 'page.js'), r;
  try {
    fs.writeFileSync(tmp, code.join('\n'));
    r = cp.spawnSync('npx', ['-y', 'acorn@8', '--ecma5', '--silent', '"' + tmp + '"'], { stdio: 'inherit', shell: true });
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });   // leave nothing behind in %TEMP%
  }
  console.log(path.basename(file) + ': ' + (r.status === 0 ? 'ES5 OK (' + code.length + ' script block)' : 'NOT ES5'));
  if (r.status !== 0) bad++;
});
process.exit(bad ? 1 : 0);
