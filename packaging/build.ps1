# SPDX-License-Identifier: AGPL-3.0-or-later
# Builds the Windows installer: the server with PyInstaller (dist\sidecar\Statspad), then the tray app with Tauri,
# which bundles it and makes the NSIS installer -> dist\Statspad-Setup-<version>.exe (+ .sig and latest.json).
#
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1                       # unsigned: no updater files
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -KeyFile <minisign key>   # + .sig and latest.json
#
# Signing: -KeyFile (or $env:TAURI_SIGNING_PRIVATE_KEY, a path or the key itself) and the key's password in
# $env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD. Release builds run in CI (.github/workflows/release.yml); see
# docs/releasing.md.
#
# Versions: a checkout between releases says __version__ = "0.9.0.dev0"; it builds as the dev build 0.9.0-dev.0
# (file name, About and the installer all say 0.9.0-dev.N; dev builds never update themselves). A release checkout
# says "0.9.0" and builds 0.9.0.
#   -Dev 3           the dev build 0.9.0-dev.3 (the number of Cargo.toml's version), from a temporary copy
#   -Version 0.9.1   any X.Y.Z or X.Y.Z-dev.N, from a temporary copy (the checkout is never changed)
#
# Local update tests only (docs/releasing.md, "Testing an update"):
#   -TestUpdates     the tray app's test-updates feature (STATSPAD_UPDATE_URL may point it at a loopback server)
#                    and the TEST public key (desktop\src-tauri\tests\fixtures\updater\TEST-pubkey.txt)
#   -BaseUrl URL     where latest.json says the installer is (default: the GitHub release of that version)
#   -DevIdentity     the separate test identity "Statspad Dev" (packaging\dev-identity.json): its own identifier,
#                    install folder, data folder, port 8797, no keychain, no autostart, no PATH entry, and never
#                    the real release. Dev versions only; tools\release_check.py refuses it for a release.
#
# Needs: uv, Rust (cargo), Node.js (npm). Tauri's CLI comes from desktop\package-lock.json; Tauri downloads NSIS
# itself on the first build.
param([string]$Version = "", [int]$Dev = -1, [switch]$TestUpdates, [string]$KeyFile = "", [string]$BaseUrl = "",
      [switch]$SidecarOnly, [switch]$DevIdentity)
$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent $PSScriptRoot
$Out = Join-Path $Repo "dist"

function Get-SourceVersion($root) {
    $line = Select-String -Path (Join-Path $root "statspad\__init__.py") -Pattern '^__version__ = "([^"]+)"'
    if (-not $line) { throw "no __version__ in statspad\__init__.py" }
    return $line.Matches[0].Groups[1].Value
}

$src = $Repo
$have = Get-SourceVersion $Repo
$cargoVer = (Select-String -Path (Join-Path $Repo "desktop\src-tauri\Cargo.toml") -Pattern '^version = "([^"]+)"').Matches[0].Groups[1].Value
if ($cargoVer -ne ($have -replace '\.dev\d+$', '')) { throw "desktop\src-tauri\Cargo.toml says $cargoVer, statspad\__init__.py says $have" }
if ($Dev -ge 0) {
    if ($Version) { throw "-Dev and -Version: one or the other" }
    $Version = "$cargoVer-dev.$Dev"
} elseif (-not $Version -and $have -match '^(\d+\.\d+\.\d+)\.dev(\d+)$') {
    $Version = "$($Matches[1])-dev.$($Matches[2])"     # between releases: a dev build, never a release number
}
if ($Version -and $Version -ne $have) {
    if ($Version -notmatch '^\d{1,4}\.\d{1,4}\.\d{1,4}(-dev\.\d{1,6})?$') { throw "-Version must be X.Y.Z or X.Y.Z-dev.N" }
    $src = Join-Path ([IO.Path]::GetTempPath()) ("statspad-build-" + $Version)
    if (Test-Path $src) { Remove-Item -Recurse -Force $src }
    New-Item -ItemType Directory $src | Out-Null
    foreach ($d in "statspad", "web", "packaging") {
        robocopy (Join-Path $Repo $d) (Join-Path $src $d) /E /XD __pycache__ build /NFL /NDL /NJH /NJS /NP | Out-Null
        if ($LASTEXITCODE -ge 8) { throw "copying $d failed" }
    }
    foreach ($f in "LICENSE", "NOTICE", "THIRD-PARTY-LICENSES.md") { Copy-Item (Join-Path $Repo $f) (Join-Path $src $f) }
    $init = Join-Path $src "statspad\__init__.py"
    $text = [IO.File]::ReadAllText($init) -replace '__version__ = "[^"]+"', ('__version__ = "' + $Version + '"')
    [IO.File]::WriteAllText($init, $text)
    Write-Host "TEST build $Version from a copy in $src (the checkout says $have)"
}
$ver = Get-SourceVersion $src
if ($ver -notmatch '^(\d+)\.(\d+)\.(\d+)(-dev\.\d+)?$') { throw "version $ver isn't X.Y.Z or X.Y.Z-dev.N" }
$isDev = $ver -match '-dev\.'
if ($DevIdentity -and -not $isDev) { throw "-DevIdentity builds dev versions only (X.Y.Z-dev.N), never a release" }
$env:STATSPAD_TAURI_DIR = Join-Path $Repo "desktop\src-tauri"   # packaging\licenses.py: the tray app's crates

# ---------- 1. the server (PyInstaller, one folder) ----------
$build = Join-Path $src "packaging\build"
New-Item -ItemType Directory -Force $build | Out-Null
# statspad.exe's version resource is made by packaging\statspad.spec (packaging\version_info.py)

$sidecar = Join-Path $Out "sidecar"
Push-Location $Repo
try {
    uv sync --locked --group build
    if ($LASTEXITCODE) { throw "uv sync failed" }
    $py = Join-Path $Repo ".venv\Scripts\python.exe"
    & $py -m PyInstaller --noconfirm --clean --log-level WARN --distpath $sidecar --workpath (Join-Path $build "pyi") `
        (Join-Path $src "packaging\statspad.spec")
    if ($LASTEXITCODE) { throw "PyInstaller failed" }
} finally { Pop-Location }

$exe = Join-Path $sidecar "Statspad\statspad.exe"
& (Join-Path $Repo ".venv\Scripts\python.exe") (Join-Path $Repo "tools\release_check.py") --bundle (Join-Path $sidecar "Statspad")
if ($LASTEXITCODE) { throw "the server build is missing its licences or ships PortAudio DLLs it shouldn't" }
$said = (& $exe version) -join ""
if ($said -ne "statspad $ver") { throw "statspad.exe version said '$said', not 'statspad $ver'" }
foreach ($f in "_internal\statspad\web\index.html", "_internal\statspad\web\setup.html", "_internal\statspad\web\app.html",
               "_internal\statspad\config.example.json", "_internal\piper_tts\espeak-ng-data\phontab") {
    if (-not (Test-Path (Join-Path $sidecar "Statspad\$f"))) { throw "missing from the build: $f" }
}
Write-Host "Built the server: $sidecar\Statspad ($ver)"
if ($SidecarOnly) { return }

# ---------- 2. the tray app and the installer (Tauri, NSIS) ----------
if ($KeyFile) { $env:TAURI_SIGNING_PRIVATE_KEY = (Resolve-Path $KeyFile).Path }
$signed = [bool]$env:TAURI_SIGNING_PRIVATE_KEY
$conf = @{ version = $ver }
if (-not $signed) { $conf.bundle = @{ createUpdaterArtifacts = $false } }
if ($TestUpdates) {
    # a local update test trusts the TEST key only, whatever key tauri.conf.json has
    $testPub = Join-Path $Repo "desktop\src-tauri\tests\fixtures\updater\TEST-pubkey.txt"
    $conf.plugins = @{ updater = @{ pubkey = ([IO.File]::ReadAllText($testPub).Trim()) } }
}
$confFile = Join-Path $build "tauri.build.json"
[IO.File]::WriteAllText($confFile, ($conf | ConvertTo-Json -Compress -Depth 5))
$tauriArgs = @("tauri", "build", "--bundles", "nsis", "--config", $confFile)
$product = "Statspad"
if ($DevIdentity) {
    # merged after the version file (Tauri merges --config files in order)
    $tauriArgs += @("--config", (Join-Path $Repo "packaging\dev-identity.json"))
    $product = "Statspad Dev"
    Write-Host "TEST IDENTITY: Statspad Dev (io.github.bkapk.statspad.dev): install it only where that's allowed"
}
$tauriArgs += @("--ci")
if ($TestUpdates) { $tauriArgs += @("--features", "test-updates") }
Push-Location (Join-Path $Repo "desktop")
try {
    if (-not (Test-Path "node_modules\@tauri-apps\cli")) {
        npm ci --no-audit --no-fund
        if ($LASTEXITCODE) { throw "npm ci failed" }
    }
    $env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
    npx @tauriArgs
    if ($LASTEXITCODE) { throw "tauri build failed" }
} finally { Pop-Location }

$nsis = Join-Path $Repo "desktop\src-tauri\target\release\bundle\nsis"
$made = Join-Path $nsis "${product}_${ver}_x64-setup.exe"
if (-not (Test-Path $made)) { throw "no installer at $made" }
New-Item -ItemType Directory -Force $Out | Out-Null
$name = ($product -replace ' ', '-') + "-Setup-$ver.exe"     # Statspad-Setup-0.9.0-dev.3.exe, Statspad-Dev-Setup-...
$setup = Join-Path $Out $name
Copy-Item -Force $made $setup
$hash = (Get-FileHash -Algorithm SHA256 $setup).Hash.ToLower()
"$hash  $name" | Set-Content -Encoding ascii "$setup.sha256"
Write-Host "Installer: $setup"
Write-Host ("Size: {0:N1} MB  SHA-256: {1}" -f ((Get-Item $setup).Length / 1MB), $hash)
if (-not $signed) { Write-Host "Unsigned for updates (no TAURI_SIGNING_PRIVATE_KEY): no .sig, no latest.json."; return }

# the updater's files: the minisign signature of this exact installer, and latest.json naming it
Copy-Item -Force "$made.sig" "$setup.sig"
$url = if ($BaseUrl) { $BaseUrl.TrimEnd("/") + "/$name" } else { "https://github.com/Bkapk/statspad/releases/download/v$ver/$name" }
$latest = [ordered]@{
    version = $ver
    notes = "Statspad ${ver}: https://github.com/Bkapk/statspad/releases/tag/v$ver"
    pub_date = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    platforms = [ordered]@{ "windows-x86_64" = [ordered]@{ signature = [IO.File]::ReadAllText("$setup.sig").Trim(); url = $url } }
}
$latestFile = if ($DevIdentity) { "latest-dev.json" } else { "latest.json" }
[IO.File]::WriteAllText((Join-Path $Out $latestFile), ($latest | ConvertTo-Json -Depth 4))
Write-Host "Updater files: $setup.sig, $Out\$latestFile ($url)"
