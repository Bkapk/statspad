# SPDX-License-Identifier: AGPL-3.0-or-later
# Installs Statspad on Windows: downloads the newest installer from the GitHub release, checks its SHA-256 against
# the release's SHA256SUMS (an integrity check: the download is complete and uncorrupted; it doesn't prove who
# published it, because SHA256SUMS comes from the same place), and runs it (per user, no admin). Without an installer for this PC it falls back to
# `uv tool install` from the same release's source. See docs/install.md.
#
#   powershell -ExecutionPolicy Bypass -File install.ps1              # newest release, the installer's own pages
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Silent      # no pages (autostart on, as in a default install)
#   powershell -ExecutionPolicy Bypass -File install.ps1 -FromSource  # uv instead of the installer
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Version X.Y.Z  # a specific release instead of the newest
#
# It never runs anything it didn't verify, and sends nothing but the downloads themselves.
param([switch]$Silent, [switch]$FromSource, [string]$Version = "")
$ErrorActionPreference = "Stop"
$Repo = "Bkapk/statspad"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

function Get-Release {
    $api = if ($Version) { "https://api.github.com/repos/$Repo/releases/tags/v$Version" } else { "https://api.github.com/repos/$Repo/releases/latest" }
    try { return Invoke-RestMethod -UseBasicParsing -Uri $api -Headers @{ "User-Agent" = "statspad-install" } }
    catch { throw "Couldn't read the Statspad release from GitHub ($api): $($_.Exception.Message)" }
}

function Get-File($url, $path) {
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $path -Headers @{ "User-Agent" = "statspad-install" }
}

function Install-FromSource($tag) {
    $uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
    if (-not $uv) {
        throw "uv isn't installed. Install it (https://docs.astral.sh/uv/getting-started/installation/), then run this again with -FromSource."
    }
    Write-Host "Installing Statspad $tag from source with uv..."
    & $uv tool install --force --python 3.11 "git+https://github.com/$Repo@$tag"
    if ($LASTEXITCODE) { throw "uv tool install failed" }
    Write-Host "Done. Run: statspad setup"
}

$rel = Get-Release
$tag = $rel.tag_name
if ($tag -notmatch '^v\d+\.\d+\.\d+$') { throw "The release's tag '$tag' isn't vX.Y.Z." }
if ($FromSource) { Install-FromSource $tag; return }

$ver = $tag.Substring(1)
$name = "Statspad-Setup-$ver.exe"
$exe = $rel.assets | Where-Object { $_.name -eq $name } | Select-Object -First 1
$sums = $rel.assets | Where-Object { $_.name -eq "SHA256SUMS" } | Select-Object -First 1
if (-not $exe -or -not $sums) {
    Write-Host "The release $tag has no Windows installer (or no SHA256SUMS): installing from source instead."
    Install-FromSource $tag
    return
}

$dir = Join-Path ([IO.Path]::GetTempPath()) ("statspad-install-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory $dir | Out-Null
try {
    $setup = Join-Path $dir $name
    Write-Host "Downloading $name..."
    Get-File $exe.browser_download_url $setup
    Get-File $sums.browser_download_url (Join-Path $dir "SHA256SUMS")
    $line = Get-Content (Join-Path $dir "SHA256SUMS") | Where-Object { $_ -match ("^([0-9a-f]{64}) [ *]" + [Regex]::Escape($name) + "$") } | Select-Object -First 1
    if (-not $line -or $line -notmatch '^([0-9a-f]{64}) ') { throw "SHA256SUMS doesn't list ${name}: not running it." }
    $want = $Matches[1]
    $got = (Get-FileHash -Algorithm SHA256 $setup).Hash.ToLower()
    if ($got -ne $want) { throw "$name doesn't match SHA256SUMS (got $got, expected $want): not running it." }
    Write-Host "SHA-256 OK ($got). Starting the installer..."
    Write-Host "Windows may say it protected your PC (the installer isn't code-signed yet): More info, then Run anyway."
    $p = Start-Process -FilePath $setup -ArgumentList $(if ($Silent) { @("/S") } else { @() }) -Wait -PassThru
    if ($p.ExitCode) { throw "The installer ended with code $($p.ExitCode)." }
    Write-Host "Statspad $ver is installed. Its icon is in the notification area; open a new terminal for the statspad command."
} finally {
    Remove-Item -Recurse -Force $dir -ErrorAction SilentlyContinue
}
