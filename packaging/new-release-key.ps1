# SPDX-License-Identifier: AGPL-3.0-or-later
# The release update key: the minisign key that signs every release, which every installed Statspad checks before
# it installs an update. Made once, on the maintainer's PC; see docs/releasing.md ("The release key").
#
#   powershell -ExecutionPolicy Bypass -File packaging\new-release-key.ps1 -Generate
#       makes the key pair with a long random password, keeps the private key and its password in Windows
#       Credential Manager (generic credentials "Statspad-release/updater-private-key" and
#       "Statspad-release/updater-key-password"), puts the public key in desktop\src-tauri\tauri.conf.json, and
#       deletes the temporary key files. Neither secret is ever printed or written anywhere else. It refuses to run
#       when the entries already exist, and when tauri.conf.json already trusts a release key (anything but the
#       TEST key) unless -Force is given: a new key means every installed copy must be updated by hand.
#       The password is on the generator's command line for about a second (Tauri's generator takes it no other
#       way), where another program running as the same Windows user could read it, and command-line auditing or
#       an EDR tool would log it: run -Generate where those are off, or treat the password as logged.
#   ... -Status                 says whether the two entries exist (never what they hold) and which key
#                               tauri.conf.json trusts
#   ... -Copy key|password      puts one secret on the clipboard for 45 seconds, then clears it: for the one
#                               encrypted backup (a password manager entry) and nothing else. The copy is marked
#                               to stay out of clipboard history (Win+V), cloud clipboard sync and clipboard
#                               monitors; still, check Win+V afterwards and clear it if the secret shows there
#   ... -SetGitHubSecrets       hands both to `gh secret set` in the "release" environment of the GitHub repo,
#                               through stdin (never on a command line); needs gh, signed in as the maintainer
#
# The TEST key (local update tests, outside the repo) is a different key and stays separate: dev builds made with
# build.ps1 -TestUpdates trust it, releases never do (tools\release_check.py refuses it).
param([switch]$Generate, [switch]$Status, [ValidateSet("", "key", "password")][string]$Copy = "",
      [switch]$SetGitHubSecrets, [switch]$Force, [string]$Repo = "Bkapk/statspad")
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Conf = Join-Path $Root "desktop\src-tauri\tauri.conf.json"
$KeyTarget = "Statspad-release/updater-private-key"
$PassTarget = "Statspad-release/updater-key-password"
$TestKeyId = "70A5CAA12CCF098F"   # the TEST key: local update tests only, never released

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class StatspadCredentials {
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct CREDENTIAL {
        public int Flags; public int Type; public string TargetName; public string Comment;
        public System.Runtime.InteropServices.ComTypes.FILETIME LastWritten;
        public int CredentialBlobSize; public IntPtr CredentialBlob; public int Persist;
        public int AttributeCount; public IntPtr Attributes; public string TargetAlias; public string UserName;
    }
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool CredWriteW(ref CREDENTIAL c, int flags);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool CredReadW(string target, int type, int flags, out IntPtr c);
    [DllImport("advapi32.dll")]
    static extern void CredFree(IntPtr p);
    const int GENERIC = 1, LOCAL_MACHINE = 2;

    public static void Write(string target, string user, string secret, string comment) {
        byte[] blob = Encoding.Unicode.GetBytes(secret);
        IntPtr p = Marshal.AllocHGlobal(blob.Length);
        try {
            Marshal.Copy(blob, 0, p, blob.Length);
            CREDENTIAL c = new CREDENTIAL();
            c.Type = GENERIC; c.TargetName = target; c.UserName = user; c.Comment = comment;
            c.CredentialBlobSize = blob.Length; c.CredentialBlob = p; c.Persist = LOCAL_MACHINE;
            if (!CredWriteW(ref c, 0)) throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
        } finally {
            for (int i = 0; i < blob.Length; i++) { Marshal.WriteByte(p, i, 0); blob[i] = 0; }
            Marshal.FreeHGlobal(p);
        }
    }

    public static string Read(string target) {
        IntPtr p;
        if (!CredReadW(target, GENERIC, 0, out p)) return null;
        try {
            CREDENTIAL c = (CREDENTIAL)Marshal.PtrToStructure(p, typeof(CREDENTIAL));
            byte[] blob = new byte[c.CredentialBlobSize];
            Marshal.Copy(c.CredentialBlob, blob, 0, blob.Length);
            return Encoding.Unicode.GetString(blob);
        } finally { CredFree(p); }
    }
}
"@

function Get-KeyId([string]$pubkey) {
    try { $text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($pubkey.Trim())) } catch { return $null }
    if ($text -match 'minisign public key:? ([0-9A-F]{16})') { return $Matches[1] }
    return $null
}

function Get-TrustedPubkey {
    $m = [regex]::Match([IO.File]::ReadAllText($Conf), '"pubkey":\s*"([^"]+)"')
    if (-not $m.Success) { throw "no updater pubkey in $Conf" }
    return $m.Groups[1].Value
}

function Set-TrustedPubkey([string]$pubkey) {
    if (-not (Get-KeyId $pubkey)) { throw "that isn't a minisign public key" }
    $text = [IO.File]::ReadAllText($Conf)
    $new = [regex]::Replace($text, '("pubkey":\s*")[^"]+(")', { param($m) $m.Groups[1].Value + $pubkey + $m.Groups[2].Value })
    if ($new -eq $text) { throw "the pubkey in $Conf didn't change" }
    [IO.File]::WriteAllText($Conf, $new, (New-Object Text.UTF8Encoding $false))
}

# Overwrite a file with random bytes, then delete it.
function Remove-Secret([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return }
    $len = (Get-Item -LiteralPath $path).Length
    $junk = New-Object byte[] ([Math]::Max($len, 1))
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($junk)
    [IO.File]::WriteAllBytes($path, $junk)
    Remove-Item -LiteralPath $path -Force
}

# Run a program with `secret` on its stdin (no trailing newline); its output is not shown.
function Send-Stdin([string]$exe, [string[]]$arguments, [string]$secret) {
    $psi = New-Object Diagnostics.ProcessStartInfo
    $psi.FileName = $exe
    $psi.Arguments = ($arguments | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -join ' '
    $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
    $psi.RedirectStandardInput = $true; $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
    # .NET builds the stdin writer from the console's input encoding when the process starts; a UTF-8 console
    # (code page 65001) writes a BOM first, which GitHub would store as part of the secret and break the key
    $prevIn = [Console]::InputEncoding
    [Console]::InputEncoding = New-Object Text.UTF8Encoding $false
    try { $p = [Diagnostics.Process]::Start($psi) } finally { [Console]::InputEncoding = $prevIn }
    $p.StandardInput.Write($secret); $p.StandardInput.Close()
    $err = $p.StandardError.ReadToEnd(); $null = $p.StandardOutput.ReadToEnd(); $p.WaitForExit()
    if ($p.ExitCode) { throw "$exe failed ($($p.ExitCode)): $($err.Trim())" }
}

if ($Status) {
    foreach ($t in $KeyTarget, $PassTarget) {
        $s = [StatspadCredentials]::Read($t)
        Write-Host ("{0}: {1}" -f $t, $(if ($s) { "stored" } else { "missing" }))
        $s = $null
    }
    $kid = Get-KeyId (Get-TrustedPubkey)
    $test = if ($kid -eq $TestKeyId) { " (the TEST key: not releasable yet)" } else { "" }
    Write-Host "tauri.conf.json trusts update key $kid$test"
    return
}

if ($Copy) {
    $s = [StatspadCredentials]::Read($(if ($Copy -eq "key") { $KeyTarget } else { $PassTarget }))
    if (-not $s) { throw "no $Copy in Credential Manager (run -Generate first)" }
    # Windows Forms needs a single-threaded apartment; Windows PowerShell 5.1 runs in one unless told otherwise.
    if ([Threading.Thread]::CurrentThread.GetApartmentState() -ne "STA") { throw "run this in Windows PowerShell without -MTA" }
    Add-Type -AssemblyName System.Windows.Forms
    # The text plus the formats Windows reads before it keeps a copy: clipboard history (Win+V) and cloud sync
    # skip it when CanIncludeInClipboardHistory / CanUploadToCloudClipboard hold a 0 DWORD, and well-behaved
    # clipboard managers skip anything carrying ExcludeClipboardContentFromMonitorProcessing.
    $data = New-Object Windows.Forms.DataObject
    $data.SetData([Windows.Forms.DataFormats]::UnicodeText, $s)
    foreach ($f in "ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory", "CanUploadToCloudClipboard") {
        $data.SetData($f, (New-Object IO.MemoryStream (, [byte[]](0, 0, 0, 0))))
    }
    try {
        [Windows.Forms.Clipboard]::SetDataObject($data, $true)
        Write-Host "The $Copy is on the clipboard for 45 seconds: paste it into the backup entry now."
        Start-Sleep -Seconds 45
    } finally {
        # clear it unless something else was copied since (then the secret is gone from the clipboard already)
        if ([Windows.Forms.Clipboard]::GetText() -eq $s) { [Windows.Forms.Clipboard]::Clear() }
        $s = $null; $data = $null
    }
    Write-Host "Clipboard cleared. Open Win+V: if clipboard history shows the $Copy anyway, delete that entry."
    return
}

if ($SetGitHubSecrets) {
    $key = [StatspadCredentials]::Read($KeyTarget); $pass = [StatspadCredentials]::Read($PassTarget)
    if (-not $key -or -not $pass) { throw "the release key isn't in Credential Manager (run -Generate first)" }
    $gh = (Get-Command gh -ErrorAction Stop).Source
    Send-Stdin $gh @("secret", "set", "TAURI_SIGNING_PRIVATE_KEY", "--env", "release", "--repo", $Repo) $key
    Send-Stdin $gh @("secret", "set", "TAURI_SIGNING_PRIVATE_KEY_PASSWORD", "--env", "release", "--repo", $Repo) $pass
    $key = $null; $pass = $null
    Write-Host "Set TAURI_SIGNING_PRIVATE_KEY and TAURI_SIGNING_PRIVATE_KEY_PASSWORD in $Repo, environment release."
    return
}

if (-not $Generate) {
    Write-Host "Nothing to do: -Generate, -Status, -Copy key|password or -SetGitHubSecrets (see the top of this file)."
    return
}

# ---------- -Generate ----------
foreach ($t in $KeyTarget, $PassTarget) {
    if ([StatspadCredentials]::Read($t)) {
        throw "$t already exists: this PC already has a release key. Replacing it strands every installed copy " +
              "(docs/releasing.md, 'If the key is lost or leaked'); delete the entry by hand only if that's meant."
    }
}
$trusted = Get-KeyId (Get-TrustedPubkey)
if ($trusted -and $trusted -ne $TestKeyId -and -not $Force) {
    throw "tauri.conf.json already trusts release key $trusted. A new key strands every installed copy " +
          "(docs/releasing.md, 'If the key is lost or leaked'); add -Force only if that's meant."
}
$tmp = Join-Path $env:LOCALAPPDATA ("statspad-release-key-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory $tmp | Out-Null
$keyFile = Join-Path $tmp "release.key"
$bytes = New-Object byte[] 32
[Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
$password = [Convert]::ToBase64String($bytes).TrimEnd("=").Replace("+", "-").Replace("/", "_")
[Array]::Clear($bytes, 0, $bytes.Length)
try {
    Push-Location (Join-Path $Root "desktop")
    try {
        if (-not (Test-Path "node_modules\@tauri-apps\cli")) {
            npm ci --no-audit --no-fund *> $null
            if ($LASTEXITCODE) { throw "npm ci failed" }
        }
        # The password is an argument for about a second (Tauri's generator takes it no other way); nothing is
        # shown. node runs the CLI directly, so only that one process carries it (npx would add a cmd.exe and a
        # second node process with the same command line).
        node node_modules\@tauri-apps\cli\tauri.js signer generate --ci -w $keyFile -p $password *> $null
        if ($LASTEXITCODE) { throw "tauri signer generate failed" }
    } finally { Pop-Location }
    $key = [IO.File]::ReadAllText($keyFile).Trim()
    $pub = [IO.File]::ReadAllText("$keyFile.pub").Trim()
    $kid = Get-KeyId $pub
    if (-not $kid) { throw "the generator wrote no minisign public key" }

    [StatspadCredentials]::Write($KeyTarget, "statspad-release", $key, "Statspad release update key (minisign, private)")
    [StatspadCredentials]::Write($PassTarget, "statspad-release", $password, "Password of the Statspad release update key")
    if ([StatspadCredentials]::Read($KeyTarget) -ne $key -or [StatspadCredentials]::Read($PassTarget) -ne $password) {
        throw "Credential Manager didn't keep the key: nothing was changed in tauri.conf.json"
    }
    Set-TrustedPubkey $pub
} finally {
    Remove-Secret $keyFile
    Remove-Secret "$keyFile.pub"
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    $key = $null; $password = $null
}
Write-Host "Release update key $kid made."
Write-Host "  Private key and password: Windows Credential Manager, $KeyTarget and $PassTarget"
Write-Host "  Public key: desktop\src-tauri\tauri.conf.json (commit it; the TEST key stays for local tests only)"
Write-Host "Next (docs/releasing.md): make the one encrypted backup (-Copy key, then -Copy password), then"
Write-Host "-SetGitHubSecrets when the GitHub repo and its release environment exist."
