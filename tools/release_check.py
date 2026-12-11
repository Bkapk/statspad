# SPDX-License-Identifier: AGPL-3.0-or-later
"""Before a release builds: the tag, statspad/__init__.py and desktop/src-tauri/Cargo.toml name the same version,
and the tray app trusts a real update key, not the TEST key, takes only a signed newer version
(requireSignedVersion), is built without the test-updates feature and is the real app: identifier, productName and
binary name, never a local test identity such as "Statspad Dev" (docs/releasing.md). The installer ships LICENSE,
NOTICE and THIRD-PARTY-LICENSES.md, and the server build its full licence texts and no ASIO or foreign-CPU
PortAudio DLLs. A release is for the platforms in PLATFORMS only (Windows x64 and Apple silicon Macs): latest.json,
which every installed app trusts, names only those, each with a file of this release of the kind its updater
installs (KINDS: the .exe, the .app.tar.gz) and that file's signature, verified like the app verifies it
(tools/minisign_check.py: the key in tauri.conf.json, the bytes, and the version the signature is bound to), and no
larger than the app downloads. The workflow builds every one of them, on the runners listed for them only, runs on a
pushed v* tag only, and signs in jobs of their own (SIGNERS): sign (the updater key, environment "release") and
mac-sign (the Mac certificate, environment "mac-sign"). Each reads only its own secrets, no other job may name a
secret but GITHUB_TOKEN or run in an environment, no other workflow may use theirs, mac-sign builds nothing, can only
read the repo and runs on MAC_SIGN_RUNNER; sign uses only the actions in SIGN_ACTIONS, reaches GitHub through `gh release` only and attaches
only the files in SIGN_ASSETS, named one by one; every action of every job is pinned to a commit. The workflow is
read line by line, not parsed as YAML, so it must be plain block-style YAML with exactly the jobs in JOBS
(shape_problems); anything this reading can't vouch for is refused.

    python tools/release_check.py v0.1.0                     exit 0, or 1 with every problem printed
    python tools/release_check.py --bundle dist/sidecar/Statspad   the built server folder, after PyInstaller
    python tools/release_check.py --latest latest.json v0.1.0 [https://github.com/OWNER/REPO]
                                                             the draft's latest.json, next to its downloaded files

The release workflow (.github/workflows/release.yml) runs it first."""
import base64
import json
import re
import shlex
import sys
from pathlib import Path
from urllib.parse import unquote

try:
    from tools import minisign_check
except ImportError:                                  # run as python3 tools/release_check.py
    import minisign_check

ROOT = Path(__file__).resolve().parent.parent
# minisign key IDs that must never ship: the TEST key made for local update tests (outside the repo)
TEST_KEY_IDS = {"70A5CAA12CCF098F"}
TEST_FEATURE = "test-updates"      # Cargo feature: the updater honours a loopback STATSPAD_UPDATE_URL
ENDPOINT = "https://github.com/Bkapk/statspad/releases/latest/download/latest.json"
# what a release is: the installed app's identity (its install folder, single-instance lock and update channel follow
# from these), so a local test identity (packaging/dev-identity.json) can never be published
IDENTITY = {"identifier": "io.github.bkapk.statspad", "productName": "Statspad", "mainBinaryName": "statspad-app"}
# what the installer puts next to the app, from the repo root (tauri.conf.json bundle.resources)
LEGAL = ("LICENSE", "NOTICE", "THIRD-PARTY-LICENSES.md")
FULL_TEXTS = "THIRD-PARTY-LICENSES-FULL.txt"     # written by packaging/licenses.py at every server build
PORTAUDIO_OK = {"libportaudio64bit.dll", "libportaudio.dylib"}
# What a release ships and the updater may name in latest.json: Windows x64 and Apple silicon Macs (no Intel Mac
# build). The release stays a draft until the Mac device test (docs/device-test-macos.md) passes on its .dmg.
PLATFORMS = ("windows-x86_64", "darwin-aarch64")
# the names Tauri may also key an entry by, with the installer type: windows-x86_64-nsis, darwin-aarch64-app
INSTALLER_SUFFIXES = {"windows-x86_64": ("", "-nsis"), "darwin-aarch64": ("", "-app")}
# the file each platform's updater installs (tools/latest_json.py): Windows runs the NSIS installer, a Mac unpacks
# the .app from its .tar.gz; another kind would fail on every installed copy of that platform
KINDS = {"windows-x86_64": ".exe", "darwin-aarch64": ".app.tar.gz"}
# The runners a release may build on, per platform: GitHub's hosted images, named one by one, so a changed matrix row
# (ubuntu-latest, a self-hosted runner, an Intel Mac such as macos-13) fails here instead of building.
RUNNERS = {"windows-x86_64": ("windows-latest", "windows-2022", "windows-2025"),
           "darwin-aarch64": ("macos-latest", "macos-14", "macos-15")}
# The release workflow's jobs, exactly these (each once). The workflow is read line by line, not with a YAML parser,
# so it must stay in plain block style for that reading to be the one GitHub makes (shape_problems).
JOBS = ("check", "build", "mac-sign", "sign", "sums")
# The only actions the sign job (which holds the signing key) may run, each pinned to a commit.
SIGN_ACTIONS = ("actions/checkout", "actions/setup-node", "actions/download-artifact")
# The only actions the mac-sign job (which holds the Mac certificate) may run, each pinned to a commit.
MAC_SIGN_ACTIONS = ("actions/checkout", "actions/download-artifact", "actions/upload-artifact")
MAC_SIGN_RUNNER = "macos-15"
# the check job's step, as written: fetch main, then stop unless it has the tagged commit
ON_MAIN = ('          git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main\n'
           '          git merge-base --is-ancestor "$GITHUB_SHA" origin/main || '
           '{ echo "The tagged commit isn\'t on main: merge it, then tag."; exit 1; }\n')
# What mac-sign never runs: it signs what build made, installs nothing and talks to nobody.
MAC_SIGN_NEVER = ("tauri build", "tauri.js", "cargo ", "PyInstaller", "uv ", "pip ", "npm ", "npx ", "brew ", "curl ",
                  "wget ", "gh ", "--deep")
# The only gh commands the sign job runs (the upload ones attach SIGN_ASSETS only, attach_problems); and nothing in
# it talks to GitHub another way.
SIGN_GH = ("create", "upload", "download")
SIGN_NO_HTTP = ("curl", "wget", "Invoke-WebRequest", "Invoke-RestMethod", "api.github.com", "uploads.github.com")
# What the sign job attaches to the draft, named one by one ($v: the version): the Windows installer, the Mac .dmg
# and updater archive, the updater signatures, and latest.json. Never a pattern such as assets/*: nothing else that
# lands in the folder is published.
SIGN_ASSETS = frozenset({"assets/Statspad-Setup-$v.exe", "assets/Statspad-Setup-$v.exe.sig",
                         "assets/Statspad-$v-aarch64.dmg", "assets/Statspad-$v-aarch64.app.tar.gz",
                         "assets/Statspad-$v-aarch64.app.tar.gz.sig", "assets/latest.json"})
# The secret every job may use (the workflow's own token); the sign job may also use the signing key and password.
OPEN_SECRETS = frozenset({"GITHUB_TOKEN"})
SIGN_SECRETS = OPEN_SECRETS | {"TAURI_SIGNING_PRIVATE_KEY", "TAURI_SIGNING_PRIVATE_KEY_PASSWORD"}
MAC_SIGN_SECRETS = OPEN_SECRETS | {"MAC_SIGN_CERT", "MAC_SIGN_CERT_PASSWORD"}
# the signing jobs: the environment each must run in, and the secrets it may read
SIGNERS = {"sign": ("release", SIGN_SECRETS), "mac-sign": ("mac-sign", MAC_SIGN_SECRETS)}
# The largest installer the app downloads (MAX_DOWNLOAD in desktop/src-tauri/src/updates.rs): every installed copy
# would refuse a larger one, so a release refuses it first.
MAX_INSTALLER = 256 * 1024 * 1024


def key_id(pubkey):
    """The minisign key ID in a Tauri updater pubkey (base64 of minisign's .pub file), or None."""
    try:
        text = base64.b64decode(pubkey, validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    m = re.search(r"minisign public key:? ([0-9A-F]{16})", text)
    return m.group(1) if m else None


def problems(tag, root=ROOT):
    out = []
    m = re.match(r"^v(\d+\.\d+\.\d+)$", tag or "")
    if not m:
        return ["the tag %r isn't vX.Y.Z" % tag]
    want = m.group(1)
    py = re.search(r'^__version__ = "([^"]+)"', (root / "statspad" / "__init__.py").read_text(encoding="utf-8"), re.M)
    if not py or py.group(1) != want:
        out.append("statspad/__init__.py says %s, the tag %s" % (py.group(1) if py else "nothing", want))
    cargo_text = (root / "desktop" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8")
    cargo = re.search(r'^version = "([^"]+)"', cargo_text, re.M)
    if not cargo or cargo.group(1) != want:
        out.append("desktop/src-tauri/Cargo.toml says %s, the tag %s" % (cargo.group(1) if cargo else "nothing", want))
    conf = json.loads((root / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    if conf.get("version") not in (None, want):
        out.append("tauri.conf.json says version %s" % conf.get("version"))
    for field, real in IDENTITY.items():
        if conf.get(field) != real:
            out.append("tauri.conf.json %s is %r, not the release's %r (a test identity can't be released)"
                       % (field, conf.get(field), real))
    up = conf.get("plugins", {}).get("updater", {})
    kid = key_id(up.get("pubkey", ""))
    if not kid:
        out.append("tauri.conf.json has no minisign pubkey for the updater")
    elif kid in TEST_KEY_IDS:
        out.append("tauri.conf.json still trusts the TEST update key %s: put the real public key there "
                   "(docs/releasing.md)" % kid)
    if up.get("endpoints") != [ENDPOINT]:
        out.append("the updater's endpoints must be exactly [%s]" % ENDPOINT)
    if up.get("dangerousInsecureTransportProtocol"):
        out.append("the updater allows plain http")
    if up.get("requireSignedVersion") is not True:
        out.append("the updater must have requireSignedVersion: true (a signed, newer version only)")
    # the test-updates feature (a loopback update URL from the environment) must stay out of a release build
    if TEST_FEATURE in default_features(cargo_text):
        out.append("Cargo.toml turns on the %s feature by default: release builds must be made without it"
                   % TEST_FEATURE)
    build_features = (conf.get("build") or {}).get("features") or []
    if not isinstance(build_features, list) or TEST_FEATURE in build_features or \
            any(TEST_FEATURE in features(cargo_text).get(f, ()) for f in build_features if isinstance(f, str)):
        out.append("tauri.conf.json build.features turns on %s: release builds must be made without it" % TEST_FEATURE)
    resources = (conf.get("bundle") or {}).get("resources") or {}
    for name in LEGAL:
        if not isinstance(resources, dict) or resources.get("../../" + name) != name:
            out.append("tauri.conf.json bundle.resources must ship %s (\"../../%s\": \"%s\")" % (name, name, name))
    if (root / "packaging" / "statspad.spec").is_file():      # a full checkout (the unit tests use a few files)
        for name in LEGAL:
            if not (root / name).is_file():
                out.append("%s is missing at the repo root" % name)
        if (root / "NOTICE").is_file() and "[YEAR]" in (root / "NOTICE").read_text(encoding="utf-8"):
            out.append("NOTICE still has a [YEAR] placeholder")
        spec = (root / "packaging" / "statspad.spec").read_text(encoding="utf-8")
        if "PORTAUDIO_KEEP" not in spec or "licenses.write(" not in spec:
            out.append("packaging/statspad.spec must filter PortAudio's DLLs and write %s" % FULL_TEXTS)
    wf = root / ".github" / "workflows" / "release.yml"
    if wf.is_file():
        wf_text = wf.read_text(encoding="utf-8")
        out += workflow_problems(wf_text)
        if re.search(r"test-updates|TestUpdates", wf_text):
            out.append("the release workflow builds with %s" % TEST_FEATURE)
        out += runner_problems(wf_text)
    out += environment_problems(root)
    return out


def environment_problems(root=ROOT):
    """No workflow but release.yml may run in a signing environment (SIGNERS: "release", "mac-sign"), where the keys
    live: every `environment:` in another workflow names another environment, literally (an expression could spell
    "release")."""
    out = []
    folder = root / ".github" / "workflows"
    files = sorted(p for p in folder.glob("*") if p.suffix in (".yml", ".yaml") and p.name != "release.yml") \
        if folder.is_dir() else []
    for wf in files:
        lines = wf.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            m = re.match(r"""^(\s*)(?:-\s+)?["']?environment["']?\s*:\s*(.*?)\s*(?:#.*)?$""", line)
            if not m:
                continue
            name = m.group(2)
            if not name:                                         # environment:\n  name: x
                indent = len(m.group(1))
                for nxt in lines[i + 1:]:
                    if nxt.strip() and len(nxt) - len(nxt.lstrip(" ")) <= indent:
                        break
                    n = re.match(r"""^\s*["']?name["']?\s*:\s*(.*?)\s*(?:#.*)?$""", nxt)
                    if n:
                        name = n.group(1)
                        break
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name.lower() in {e for e, _ in SIGNERS.values()}:
                out.append("%s runs a job in the environment %s: only release.yml's signing jobs may use \"release\" "
                           "or \"mac-sign\", and other workflows name theirs plainly" % (wf.name, name or "(none named)"))
    return out


def _values(text, key):
    """Every value of `key:` in a workflow's text (a mapping key or a list item's first key), comments and quotes
    removed; commented-out lines don't count."""
    found = re.findall(r"^[ \t]*(?:-[ \t]*)?%s:[ \t]*(.*?)[ \t]*$" % re.escape(key), text, re.M)
    return [re.sub(r"(^|\s)#.*$", "", v).strip().strip("\"'") for v in found]


def runner_problems(wf_text):
    """The jobs that build the app (the `build` job, and any that runs `tauri build`) run only on a runner listed
    in RUNNERS for the platforms in PLATFORMS: their runs-on, or every `os` of their matrix when runs-on is
    ${{ matrix.os }}. Anything else (Linux, self-hosted, an Intel Mac, an expression) fails. The `build` job builds
    for every platform in PLATFORMS."""
    allowed = [r for p in PLATFORMS for r in RUNNERS.get(p, ())]
    out = []
    for name, text in jobs(wf_text).items():
        if name != "build" and not re.search(r"tauri(?:\.js)? build", text):
            continue
        runs_on = _values(text, "runs-on")
        if len(runs_on) != 1:
            out.append("the release workflow's %s job must name one runs-on" % name)
            continue
        if re.fullmatch(r"\$\{\{\s*matrix\.os\s*\}\}", runs_on[0]):
            runners = _values(text, "os")
            if not runners:
                out.append("the release workflow's %s job runs on ${{ matrix.os }} with no os in its matrix" % name)
        else:
            runners = runs_on
        for r in runners:
            if r not in allowed:
                out.append("the release workflow's %s job runs on %s, but a release is built on %s only (%s; "
                           "docs/releasing.md)" % (name, r or "nothing", ", ".join(allowed), ", ".join(PLATFORMS)))
        if name == "build":
            for p in PLATFORMS:
                if not set(runners) & set(RUNNERS.get(p, ())):
                    out.append("the release workflow's build job builds nothing for %s (a row on %s)"
                               % (p, ", ".join(RUNNERS.get(p, ()))))
    return out


_NODE = re.compile(r"^( *)((?:- +)*)(?:([A-Za-z0-9_][A-Za-z0-9_.-]*):(?= |$) *(.*)|(.+))$")
_BLOCK = re.compile(r"^[|>][+-]?(?: +#.*)?$")              # | or > with a chomping sign, no indentation number
_FLOW_LIST = re.compile(r"""^\[ *(?:(?:"[^"\\{}\[\]]*"|'[^'{}\[\]]*'|[A-Za-z0-9_.*/-]+) *(?:, *|(?=\])))*\](?: +#.*)?$""")


def _yaml_lines(text):
    """The workflow's lines as (number, line, kind, match): kind "node" for a block-style `key: value` or list item
    (match: indent, dashes, key, value, bare item), "scalar" for the inside of a | or > block (a # there is part of
    the string, and GitHub expands ${{ }} in it), "comment" for a line that is only a comment outside such a block,
    "blank", or "odd" for anything this line-by-line reading can't vouch for (shape_problems refuses those)."""
    out, block = [], None
    for n, line in enumerate(text.splitlines(), 1):
        indent = len(line) - len(line.lstrip(" "))
        if block is not None and (not line.strip() or indent > block):
            out.append((n, line, "scalar", None))
            continue
        block = None
        stripped = line.strip()
        if not stripped:
            out.append((n, line, "blank", None))
        elif line[:len(line) - len(line.lstrip())].replace(" ", ""):            # a tab in the indentation
            out.append((n, line, "odd", None))
        elif stripped.startswith("#"):
            out.append((n, line, "comment", None))
        else:
            m = _NODE.match(line)
            if not m or (m.group(5) is not None and not m.group(2)):
                out.append((n, line, "odd", None))                  # a quoted or complex key, a continued scalar
                continue
            out.append((n, line, "node", m))
            value = m.group(4) if m.group(3) else m.group(5)
            if value and _BLOCK.match(value):
                block = len(m.group(1)) + len(m.group(2))           # the scalar's lines are indented past its key
    return out


def _code(text):
    """A workflow's text without the lines that are only comments (outside a | or > block, where a # is text). What
    follows a value on its line stays: a # in a quoted value isn't a comment, so nothing there is skipped."""
    return "\n".join("" if kind == "comment" else line for _, line, kind, _ in _yaml_lines(text))


def shape_problems(wf_text):
    """The release workflow is plain block-style YAML, so the line-by-line reading in this file is the one GitHub
    makes: every line a `key: value` or `- item` with a plain key, no flow style ({...}, or [...] in a job), anchor,
    alias, tag or explicit key, no key twice at the top, and exactly the jobs in JOBS, each once, at two spaces with
    its keys at four."""
    out, seen_top, seen_jobs = [], set(), []
    section, job_first = None, False
    for n, line, kind, m in _yaml_lines(wf_text):
        if kind == "odd":
            out.append("the release workflow's line %d isn't plain block-style YAML (%s): write it as `key: value` "
                       "or `- item`, with a plain key" % (n, line.strip()[:60]))
            continue
        if kind != "node":
            continue
        indent, dashes, key = len(m.group(1)), m.group(2), m.group(3)
        value = (m.group(4) if key else m.group(5)) or ""
        if indent == 0 and not dashes:
            if key in seen_top:
                out.append("the release workflow names %s: twice at its top level" % key)
            seen_top.add(key)
            section = key
        elif section == "jobs" and indent == 2 and not dashes:
            if key not in JOBS or re.sub(r"^#.*", "", value):
                out.append("the release workflow has a job %s at line %d: its jobs are exactly %s, in block style"
                           % (key or value, n, ", ".join(JOBS)))
            seen_jobs.append(key)
            job_first = True
            continue
        elif section == "jobs" and job_first and indent != 4:
            out.append("the release workflow's job keys at line %d aren't indented four spaces" % n)
        job_first = False
        if value and value[0] in "&*!?%@`|>" and not _BLOCK.match(value):
            out.append("the release workflow's line %d uses an anchor, alias, tag, explicit key or block indentation "
                       "number (%s): plain values only" % (n, value[:40]))
        elif value[:1] == "{" or (value[:1] == "[" and (section == "jobs" or not _FLOW_LIST.match(value))):
            out.append("the release workflow's line %d is in flow style (%s): block style only, in a job"
                       % (n, value[:40]))
    if sorted(seen_jobs) != sorted(JOBS):
        out.append("the release workflow has the jobs %s: its jobs are exactly %s, each once"
                   % (", ".join(seen_jobs) or "none", ", ".join(JOBS)))
    return out


def secret_refs(text):
    """What a piece of a workflow reads from the secrets context: each name it names (upper case, as GitHub matches
    them regardless of case), and "*" for anything that hands over more than one named secret (toJSON(secrets),
    secrets[...], `secrets: inherit` or a secrets: map for another workflow)."""
    code = _code(text)
    refs = []
    exprs = re.findall(r"\$\{\{(.*?)\}\}", code, re.S)
    exprs += re.findall(r"^[ \t]*(?:-[ \t]*)?if:[ \t]*(.*)$", code, re.M)      # an if: needs no ${{ }}
    for e in exprs:
        for m in re.finditer(r"\bsecrets\b(\s*\.\s*([A-Za-z0-9_-]+))?", e, re.I):
            refs.append(m.group(2).upper() if m.group(2) else "*")
    if re.search(r"^[ \t]*secrets[ \t]*:", code, re.M | re.I):
        refs.append("*")
    return refs


def jobs(wf_text):
    """The workflow's jobs: {name: its text}, read by indentation (two spaces under `jobs:`)."""
    found, name = {}, None
    in_jobs = False
    for line in wf_text.splitlines():
        if re.match(r"^jobs:\s*$", line):
            in_jobs = True
            continue
        if in_jobs and re.match(r"^\S", line):
            in_jobs, name = False, None
        m = re.match(r"^  ([A-Za-z0-9_-]+):\s*(#.*)?$", line) if in_jobs else None
        if m:
            name = m.group(1)
            found[name] = ""
        elif name:
            found[name] += line + "\n"
    return found


def workflow_problems(wf_text):
    """The release workflow keeps the signing keys away from the build: the job that builds (and runs code from
    PyPI, npm and crates.io) never sees them. No job but the signing ones (SIGNERS) reads a secret other than
    GITHUB_TOKEN (in any case of letters, and never the whole secrets context), each only its own, and nothing at the
    workflow's top level does. Only they run in an environment, each in its own. mac-sign: mac_sign_problems. The sign
    job builds nothing (its npm install runs no package scripts), runs
    only the actions in SIGN_ACTIONS, runs gh only as `gh release` SIGN_GH and nothing in SIGN_NO_HTTP, and attaches
    only the files in SIGN_ASSETS. Every job's actions are pinned to a commit. The uv cache is off. The workflow's
    shape comes first (shape_problems): the rest reads it line by line."""
    out = shape_problems(wf_text)
    js = jobs(wf_text)
    if "sign" not in js:
        return out + ["the release workflow has no `sign` job (signing runs apart from the build, docs/releasing.md)"]
    top = re.split(r"^jobs:", wf_text, maxsplit=1, flags=re.M)[0]
    for name, text in [("top level", top)] + list(js.items()):
        environment, allowed = SIGNERS.get(name, (None, OPEN_SECRETS))
        where = "top level" if name == "top level" else "%s job" % name
        bad = sorted({r for r in secret_refs(text) if r not in allowed})
        foreign = [w for w, owner in (("TAURI_SIGNING", "sign"), ("MAC_SIGN_CERT", "mac-sign"))
                   if name != owner and re.search(r"%s(?!_SHA1)" % w, _code(text), re.I)]
        if bad or foreign:
            out.append("the release workflow's %s names the signing secrets or another secret (%s): the sign job may "
                       "read only %s, the mac-sign job only %s, no other job any"
                       % (where, ", ".join(bad or foreign), ", ".join(sorted(SIGN_SECRETS - OPEN_SECRETS)),
                          ", ".join(sorted(MAC_SIGN_SECRETS - OPEN_SECRETS))))
        if name == "top level":
            continue
        env = re.search(r"^    environment:\s*(\S+)", text, re.M)
        if environment and (not env or env.group(1) != environment):
            out.append("the release workflow's %s job must run in the \"%s\" environment" % (name, environment))
        elif not environment and env:
            out.append("the release workflow's %s job runs in an environment: only the signing jobs may" % name)
    out += trigger_problems(wf_text)
    out += on_main_problems(js)
    out += mac_sign_problems(js)
    sign = js["sign"]
    for builds in ("tauri build", "tauri.js build", "cargo ", "PyInstaller", "uv sync", "pip install"):
        if builds in sign:
            out.append("the release workflow's sign job builds (%s): it only signs what the build job made" % builds)
    for npm in re.findall(r"npm (?:ci|install)[^\n]*", sign):
        if "--ignore-scripts" not in npm:
            out.append("the release workflow's sign job runs npm package scripts (%s): add --ignore-scripts" % npm)
    for name, text in js.items():                        # every action pinned: what the build makes gets signed
        for used in _values(_code(text), "uses"):
            action, _, ref = used.partition("@")
            pinned = re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+", action) and re.fullmatch(r"[0-9a-f]{40}", ref)
            limited = {"sign": SIGN_ACTIONS, "mac-sign": MAC_SIGN_ACTIONS}.get(name)
            if limited and (action not in limited or not pinned):
                out.append("the release workflow's %s job uses %s: only %s, each pinned to a commit"
                           % (name, used, ", ".join(limited)))
            elif not pinned:
                out.append("the release workflow's %s job uses %s: every action is pinned to a commit (owner/name@"
                           "<40-character SHA>)" % (name, used))
    code = re.sub(r"\\\n[ \t]*", " ", _code(sign))
    for m in re.finditer(r"\bgh\b(?:\s+(\S+)\s+(\S+))?", code):
        if (m.group(1), m.group(2)) not in {("release", c) for c in SIGN_GH}:
            out.append("the release workflow's sign job runs %s: gh only as gh release %s, named in the step"
                       % (" ".join(m.group(0).split()), "/".join(SIGN_GH)))
    for word in SIGN_NO_HTTP:
        if re.search(r"(?<![\w.-])%s(?![\w-])" % re.escape(word), code, re.I):
            out.append("the release workflow's sign job uses %s: it reaches GitHub through gh release only" % word)
    out += attach_problems(sign)
    if wf_text.count("astral-sh/setup-uv@") != wf_text.count("enable-cache: false"):
        out.append("the release workflow must turn the uv cache off (enable-cache: false) wherever it sets up uv")
    return out


def trigger_problems(wf_text):
    """The release runs on a pushed v* tag and nothing else: no pull_request, no fork's event, no manual start."""
    m = re.search(r"^on:[ \t]*$\n(.*?)(?=^\S|\Z)", _code(wf_text) + "\n", re.M | re.S)
    lines = [l.rstrip() for l in (m.group(1) if m else "").splitlines() if l.strip()]
    if lines != ["  push:", '    tags: ["v*"]']:
        return ["the release workflow's trigger must be exactly a push of tags v* (no pull_request or other event)"]
    return []


def on_main_problems(js):
    """Only a commit that is on main is released: the check job fails otherwise (ON_MAIN), and every later job waits
    for it, so a v* tag on another branch never reaches a signing key."""
    out = []
    check = _code(js.get("check", ""))
    full_history = re.search(r"^          fetch-depth: 0(?:[ \t]+#.*|[ \t]*)$", check, re.M)
    skippable = re.search(r"^\s*(?:- )?(?:if|continue-on-error):", check, re.M)
    if ON_MAIN not in check or not full_history or skippable:
        out.append("the release workflow's check job must fail unless the tagged commit is on main (full history, "
                   "git merge-base --is-ancestor, no `if:` or continue-on-error)")
    for job, before in (("build", "check"), ("mac-sign", "build"), ("sign", "mac-sign")):
        text = _code(js.get(job, ""))
        if _values(text, "needs") != [before] or re.search(r"^    if:", text, re.M):
            out.append("the release workflow's %s job must have `needs: %s` and no job-level `if:`" % (job, before))
    return out


def mac_sign_problems(js):
    """The mac-sign job only signs: it reads the repo and nothing more, runs on MAC_SIGN_RUNNER, runs none of
    MAC_SIGN_NEVER, deletes its keychain even when signing fails, and the sign job takes the Mac files it made."""
    if "mac-sign" not in js:
        return ["the release workflow has no `mac-sign` job (docs/releasing.md, the Mac signing identity)"]
    text = _code(js["mac-sign"])
    out = []
    if not re.search(r"^    permissions:\n      contents: read\n    [a-z]", text, re.M):
        out.append("the release workflow's mac-sign job must have permissions: contents: read, and nothing else")
    if _values(text, "runs-on") != [MAC_SIGN_RUNNER]:
        out.append("the release workflow's mac-sign job must run on %s" % MAC_SIGN_RUNNER)
    for word in MAC_SIGN_NEVER:
        if re.search(r"(?<![\w.-])%s" % re.escape(word), text):
            out.append("the release workflow's mac-sign job runs %s: it only signs what the build job made"
                       % word.strip())
    if not re.search(r"^        if: always\(\)\n        run: sh packaging/mac-sign\.sh cleanup$", text, re.M):
        out.append("the release workflow's mac-sign job must delete its keychain in an `if: always()` step")
    if "installer-macos-signed" not in js.get("sign", "") or \
            re.search(r"name: installer-macos[ \t]*$", js.get("sign", ""), re.M):
        out.append("the release workflow's sign job must take the Mac files mac-sign made (installer-macos-signed)")
    return out


def attach_problems(sign):
    """The sign job's `gh release create/upload` attach exactly SIGN_ASSETS, each named, no pattern."""
    code = re.sub(r"\\\n[ \t]*", " ", _code(sign))                   # one line per shell command
    cmds = [m.group(0) for m in re.finditer(r"\bgh\s+release\s+(?:create|upload)\b[^\n]*", code)]
    if not cmds:
        return ["the release workflow's sign job doesn't create the draft release (gh release create)"]
    out = []
    for cmd in cmds:
        try:
            args = shlex.split(cmd)
        except ValueError as e:
            out.append("the release workflow's sign job: can't read %r: %s" % (cmd, e))
            continue
        files = {a for a in args if a == "assets" or a.startswith("assets/")}
        if any(c in a for a in args for c in "*?[") or files != SIGN_ASSETS:
            out.append("the release workflow's sign job attaches %s: it must name exactly %s"
                       % (", ".join(sorted(files)) or "no file", ", ".join(sorted(SIGN_ASSETS))))
    return out


def latest_problems(path, tag, repo_url=None, pubkey=None, root=ROOT):
    """latest.json as the draft release has it, with the release's files downloaded next to it: this version, the
    platforms in PLATFORMS and no other (each must be there), and per entry a URL to a file of this very release
    (when repo_url, e.g. https://github.com/OWNER/REPO, is given) of the kind that platform installs (KINDS), that is
    attached to it, and a signature of that file by pubkey (default: the one tauri.conf.json trusts) bound to this
    version."""
    path = Path(path)
    if pubkey is None:
        try:
            conf = json.loads((root / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
            pubkey = conf["plugins"]["updater"]["pubkey"]
        except (OSError, ValueError, KeyError, TypeError) as e:
            return ["can't read the updater's public key from tauri.conf.json: %s" % e]
    try:
        latest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return ["can't read %s: %s" % (path, e)]
    out = []
    if not re.match(r"^v\d+\.\d+\.\d+$", tag or ""):
        return ["the tag %r isn't vX.Y.Z" % tag]
    if not isinstance(latest, dict):
        return ["latest.json isn't an object"]
    if latest.get("version") != tag[1:]:
        out.append("latest.json says version %s, the tag %s" % (latest.get("version"), tag))
    platforms = latest.get("platforms")
    if not isinstance(platforms, dict) or not platforms:
        return out + ["latest.json names no installer"]
    allowed = {p + s: p for p in PLATFORMS for s in INSTALLER_SUFFIXES.get(p, ("",))}
    for name, entry in platforms.items():
        if name not in allowed:
            out.append("latest.json names %s, but a release is for %s only (docs/releasing.md)"
                       % (name, ", ".join(PLATFORMS)))
            continue
        if not isinstance(entry, dict) or not str(entry.get("signature") or "").strip():
            out.append("latest.json: %s has no signature" % name)
            continue
        url = str(entry.get("url") or "")
        file = path.parent / unquote(url.rsplit("/", 1)[-1])
        kind = KINDS[allowed[name]]
        if repo_url and not url.startswith("%s/releases/download/%s/" % (repo_url.rstrip("/"), tag)):
            out.append("latest.json: %s points at %s, not a file of this release" % (name, url))
        elif not file.name.endswith(kind):
            out.append("latest.json: %s names %s, but its updater installs a %s file" % (name, file.name, kind))
        elif not file.is_file():
            out.append("latest.json: %s names %s, which isn't attached to the release" % (name, url))
        elif file.stat().st_size > MAX_INSTALLER:
            out.append("latest.json: %s names %s, %d bytes: larger than the %d the app downloads (MAX_DOWNLOAD)"
                       % (name, file.name, file.stat().st_size, MAX_INSTALLER))
        else:
            try:
                minisign_check.check(file.read_bytes(), str(entry["signature"]), pubkey, tag[1:])
            except (OSError, minisign_check.Bad) as e:
                out.append("latest.json: %s's signature of %s: %s" % (name, file.name, e))
    for p in PLATFORMS:
        if p not in platforms:
            out.append("latest.json has no %s entry" % p)
    return out


def bundle_problems(folder):
    """The built server folder (dist/sidecar/Statspad): the licences are there, and no PortAudio DLL but this
    platform's plain one (no ASIO build, no other CPU type)."""
    folder = Path(folder)
    out = []
    for name in LEGAL + (FULL_TEXTS,):
        if not (folder / name).is_file():
            out.append("the server build has no %s" % name)
    full = folder / FULL_TEXTS
    if full.is_file():
        text = full.read_text(encoding="utf-8", errors="replace")
        for part in ("CPython", "Python packages in the server", "Rust crates in the desktop app"):
            if part not in text:
                out.append("%s has no %s section" % (FULL_TEXTS, part))
    for dll in folder.rglob("libportaudio*"):
        if dll.name not in PORTAUDIO_OK:
            out.append("the server build ships %s (ASIO or another CPU type)" % dll.relative_to(folder).as_posix())
    return out


def features(cargo_text):
    """Cargo.toml's [features] table: {name: [what it turns on]} (enough TOML for that table's one-line or
    multi-line string arrays)."""
    m = re.search(r"^\[features\][ \t]*$(.*?)(?=^\[|\Z)", cargo_text, re.M | re.S)
    if not m:
        return {}
    out = {}
    for name, body in re.findall(r'^[ \t]*"?([A-Za-z0-9_-]+)"?[ \t]*=[ \t]*\[(.*?)\]', m.group(1), re.M | re.S):
        body = re.sub(r"#[^\n]*", "", body)
        out[name] = re.findall(r'"([^"]+)"', body)
    return out


def default_features(cargo_text):
    """Every feature the default build turns on, following features that turn on others."""
    table, seen, todo = features(cargo_text), set(), list(features(cargo_text).get("default", []))
    while todo:
        f = todo.pop()
        if f not in seen:
            seen.add(f)
            todo.extend(table.get(f, []))
    return seen


def main(argv):
    if len(argv) == 2 and argv[0] == "--bundle":
        bad = bundle_problems(argv[1])
    elif len(argv) in (3, 4) and argv[0] == "--latest":
        bad = latest_problems(argv[1], argv[2], argv[3] if len(argv) == 4 else None)
        if not bad:
            print("latest.json: %s for %s, all from this release, each signature verified with the app's key"
                  % (argv[2], ", ".join(PLATFORMS)))
    elif len(argv) == 1:
        bad = problems(argv[0])
    else:
        print("usage: release_check.py vX.Y.Z | --bundle DIR | --latest FILE vX.Y.Z [REPO_URL]", file=sys.stderr)
        return 2
    for p in bad:
        print("release check: %s" % p, file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
