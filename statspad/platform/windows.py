# SPDX-License-Identifier: AGPL-3.0-or-later
"""Windows adapter: named mutex, kill-on-close job, hidden processes, port owner (netstat) and the Task Scheduler
task that starts Statspad at sign-in. It runs in the signed-in session, not as a service: Windows services live in
session 0, where SendInput, LockWorkStation, audio devices, the mic and the clipboard don't reach your desktop.
"""
import ctypes
import importlib
import json
import os
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import psutil

from . import absent, failed, ok

NO_WINDOW = 0x08000000           # CREATE_NO_WINDOW
DETACHED = 0x00000008            # DETACHED_PROCESS
NEW_GROUP = 0x00000200           # CREATE_NEW_PROCESS_GROUP
BREAKAWAY = 0x01000000           # CREATE_BREAKAWAY_FROM_JOB
k32 = ctypes.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None


def console_python():
    """python.exe of this environment (the server runs without a window but with its output piped)."""
    exe = Path(sys.executable)
    alt = exe.with_name("python.exe")
    return str(alt if exe.name.lower() == "pythonw.exe" and alt.exists() else exe)


def windowless_python():
    """pythonw.exe of this environment: no console window at all (the background supervisor)."""
    exe = Path(sys.executable)
    alt = exe.with_name("pythonw.exe")
    return str(alt if alt.exists() else exe)


def statspad_cmd(windowless=False):
    """The command that runs `statspad <command>` (append the command): from source this environment's python.exe
    (or pythonw.exe) -m statspad; in the installed app its statspad.exe."""
    from .. import paths
    if paths.frozen():
        return paths.launcher()
    return [windowless_python() if windowless else console_python(), "-m", "statspad"]


def message(title, text):
    """A plain OK box, for a command started without a console to print to."""
    ctypes.windll.user32.MessageBoxW(None, str(text), str(title), 0x40 | 0x10000)   # MB_ICONINFORMATION|SETFOREGROUND


ENV_KEY = "Environment"


def user_path():
    """The user's own PATH (HKCU\\Environment "Path") and its registry type: ("", REG_EXPAND_SZ) when unset."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, ENV_KEY) as k:
            value, kind = winreg.QueryValueEx(k, "Path")
    except FileNotFoundError:
        return "", winreg.REG_EXPAND_SZ
    if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
        raise OSError("the user PATH isn't text (registry type %d): not changing it" % kind)
    return value or "", kind


def set_user_path(value, kind):
    """Write the user's PATH and tell running programs (Explorer: new terminals) that the environment changed.
    An empty PATH removes the value rather than leaving an empty one."""
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, ENV_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if value:
            winreg.SetValueEx(k, "Path", 0, kind, value)
        else:
            try:
                winreg.DeleteValue(k, "Path")
            except FileNotFoundError:
                pass
    result = ctypes.c_size_t(0)
    # HWND_BROADCAST, WM_SETTINGCHANGE, lParam "Environment", SMTO_ABORTIFHUNG, 5 s
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, ctypes.c_wchar_p(ENV_KEY), 0x0002, 5000,
                                             ctypes.byref(result))


def alive(pid):
    if not pid:
        return False
    h = k32.OpenProcess(0x1000, False, int(pid))          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
    k32.CloseHandle(h)
    return bool(ok) and code.value == 259                  # STILL_ACTIVE


def identity(pid):
    """{'created': creation time (100 ns ticks), 'exe': image path, 'cmdline': command line} of a running process,
    or None. Used to tell our own background processes from an unrelated one that reused a stored PID."""
    if not pid:
        return None
    h = k32.OpenProcess(0x1000, False, int(pid))          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        t = [ctypes.c_ulonglong() for _ in range(4)]
        if not k32.GetProcessTimes(h, *(ctypes.byref(x) for x in t)):
            return None
        size = ctypes.c_ulong(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        exe = buf.value if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else ""
        return {"created": t[0].value, "exe": exe, "cmdline": _cmdline(h)}
    finally:
        k32.CloseHandle(h)


def _cmdline(h):
    """Command line through NtQueryInformationProcess(ProcessCommandLineInformation = 60), Windows 8.1+."""
    nt = ctypes.WinDLL("ntdll")
    need = ctypes.c_ulong(0)
    nt.NtQueryInformationProcess(h, 60, None, 0, ctypes.byref(need))
    if not need.value:
        return ""
    raw = ctypes.create_string_buffer(need.value)
    if nt.NtQueryInformationProcess(h, 60, raw, need, ctypes.byref(need)) != 0:
        return ""

    class UnicodeString(ctypes.Structure):
        _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort), ("Buffer", ctypes.c_void_p)]

    us = UnicodeString.from_buffer(raw)
    return ctypes.wstring_at(us.Buffer, us.Length // 2) if us.Buffer else ""


def listener(port):
    """PID listening on the port (IPv4 or IPv6, any address), or None. Asks the OS directly (psutil), no text to
    parse. Raises OSError when the list can't be read or a listener's owner can't be seen: never "free" then."""
    try:
        conns = psutil.net_connections(kind="tcp")
    except psutil.AccessDenied as e:
        raise OSError("not allowed to list the listening ports (%s)" % e)
    for c in conns:
        if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port:
            if c.pid is None:
                raise OSError("port %d is held, but Windows didn't say by which process" % port)
            return c.pid
    return None


def single_instance(name):
    """Hold a named mutex for this process's lifetime. False when another copy already holds it."""
    k32.CreateMutexW(None, True, name)
    return ctypes.get_last_error() != 183                  # ERROR_ALREADY_EXISTS


def kill_on_close_job():
    """A job object that ends its processes when this one ends, however it ends (stop, Task Scheduler's End,
    a crash), so no orphan keeps the port."""
    class Basic(ctypes.Structure):
        _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", ctypes.c_uint32),
                    ("c", ctypes.c_size_t), ("d", ctypes.c_size_t), ("e", ctypes.c_uint32),
                    ("f", ctypes.c_size_t), ("g", ctypes.c_uint32), ("h", ctypes.c_uint32)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("p1", ctypes.c_size_t), ("p2", ctypes.c_size_t),
                    ("p3", ctypes.c_size_t), ("p4", ctypes.c_size_t)]

    k32.CreateJobObjectW.restype = ctypes.c_void_p
    job = k32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = Extended()
    # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, and BREAKAWAY_OK: only a child started with CREATE_BREAKAWAY_FROM_JOB
    # leaves the job (the update installer, which stops this supervisor and must outlive it)
    info.basic.LimitFlags = 0x2000 | 0x800
    k32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        return None
    return job


def add_to_job(job, proc):
    if job:
        k32.AssignProcessToJobObject(job, int(proc._handle))


def spawn_hidden(cmd, cwd, env):
    """A child with no console window, its output piped to us."""
    return subprocess.Popen(cmd, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, creationflags=NO_WINDOW)


def spawn_detached(cmd, cwd):
    """A process that outlives us (the background supervisor, the update installer)."""
    subprocess.Popen(cmd, cwd=str(cwd), creationflags=DETACHED | NEW_GROUP | BREAKAWAY, close_fds=True)


def kill_tree(pid):
    """(ok, taskkill's message). The caller still checks that the process really ended."""
    r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True,
                       creationflags=NO_WINDOW)
    return r.returncode == 0, (r.stdout or r.stderr or "").strip()


# ---------- autostart: a Task Scheduler task at sign-in ----------
TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Statspad on port {port}, hidden, in your session. Remove: statspad autostart off</Description></RegistrationInfo>
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled><UserId>{user}</UserId><Delay>PT15S</Delay></LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author"><UserId>{user}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>4</Priority>
    <RestartOnFailure><Interval>PT1M</Interval><Count>10</Count></RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{exe}</Command><Arguments>{args}</Arguments><WorkingDirectory>{root}</WorkingDirectory></Exec>
  </Actions>
</Task>
"""


def xml_escape(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def task_xml(port, workdir, args):
    """`args`: the argument list after the program, e.g. ["-m", "statspad", "supervise", "--data", DIR] (from
    source, the program is pythonw.exe) or ["supervise", "--data", DIR] (installed: statspad.exe)."""
    return TASK_XML.format(port=port, user=xml_escape(current_user()), exe=xml_escape(statspad_cmd(True)[0]),
                           args=xml_escape(subprocess.list2cmdline(args)), root=xml_escape(str(workdir)))


def current_user():
    n = ctypes.c_ulong(0)
    sec = ctypes.WinDLL("secur32")
    sec.GetUserNameExW(2, None, ctypes.byref(n))           # NameSamCompatible: DOMAIN\\user
    buf = ctypes.create_unicode_buffer(n.value + 1)
    sec.GetUserNameExW(2, buf, ctypes.byref(n))
    return buf.value


TASK_TIMEOUT = 20               # s for one schtasks / PowerShell call; longer is a failure, never "absent"
RUN = subprocess.run             # tests replace this


def _run(cmd):
    """(exit code, output) of a helper program, or (None, reason) when it couldn't run or timed out."""
    try:
        r = RUN(cmd, capture_output=True, text=True, creationflags=NO_WINDOW, timeout=TASK_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, "%s timed out after %d s" % (Path(cmd[0]).stem, TASK_TIMEOUT)
    except OSError as e:
        return None, "%s couldn't run: %s" % (Path(cmd[0]).stem, e)
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()


def schtasks(*args):
    return _run(["schtasks"] + list(args))


def _said(code, out):
    return out.splitlines()[-1][:200] if out else "exit code %s" % code


# Task Scheduler's own answer, through the ScheduledTasks module (no text to parse): the task as one JSON line
# (state, actions, triggers), or "ERR <error category>". The category is an enum name (ObjectNotFound), the same in
# every Windows language; schtasks' "cannot find the file" text is translated and can't tell missing from denied.
QUERY_PS = ("$ErrorActionPreference='Stop'; try { $t = Get-ScheduledTask -TaskPath '\\' -TaskName '@NAME@'; "
            "[pscustomobject]@{State=[string]$t.State; "
            "Actions=@($t.Actions | ForEach-Object { [pscustomobject]@{Kind=$_.CimClass.CimClassName; "
            "Execute=$_.Execute; Arguments=$_.Arguments; WorkingDirectory=$_.WorkingDirectory} }); "
            "Triggers=@($t.Triggers | ForEach-Object { [pscustomobject]@{Kind=$_.CimClass.CimClassName; "
            "UserId=$_.UserId; Delay=$_.Delay; Enabled=$_.Enabled} })} | ConvertTo-Json -Compress -Depth 4 "
            "} catch { 'ERR ' + $_.CategoryInfo.Category }")
# Registers the task from our XML. Errors come back as an exception: "ERR ..." and exit 1, never a quiet exit 0.
REGISTER_PS = ("$ErrorActionPreference='Stop'; try { $x = Get-Content -LiteralPath '@FILE@' -Raw -Encoding Unicode; "
               "Register-ScheduledTask -TaskPath '\\' -TaskName '@NAME@' -Xml $x -Force | Out-Null; 'REGISTERED' "
               "} catch { 'ERR ' + $_.CategoryInfo.Category + ': ' + $_.Exception.Message; exit 1 }")
TASK_STATES = ("Unknown", "Disabled", "Queued", "Ready", "Running")


def _ps(script, **subst):
    for k, v in subst.items():
        script = script.replace("@%s@" % k, str(v).replace("'", "''"))
    return _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script])


ROW_TEXT = {"Kind", "Execute", "Arguments", "WorkingDirectory", "UserId", "Delay"}


def _rows(v):
    """A list of objects whose known fields are text or null (Enabled: true, false or null). Anything else, such
    as a null row, is an answer we can't read."""
    return isinstance(v, list) and all(
        isinstance(r, dict) and all(r.get(k) is None or isinstance(r[k], str) for k in ROW_TEXT & set(r)) and
        r.get("Enabled") in (None, True, False) for r in v)


def task_query(name):
    """ok (detail: the task's state; .info: its actions and triggers) when the task exists, absent when Task
    Scheduler says it doesn't, else failed."""
    code, out = _ps(QUERY_PS, NAME=name)
    if code is None:
        return failed("couldn't read the autostart task: %s" % out)
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if code == 0 and len(lines) == 1:
        if lines[0] == "ERR ObjectNotFound":
            return absent()
        try:
            info = json.loads(lines[0])
        except ValueError:
            info = None
        if isinstance(info, dict) and info.get("State") in TASK_STATES and _rows(info.get("Actions")) and \
                _rows(info.get("Triggers")):
            r = ok(info["State"])
            r.info = info
            return r
    return failed("couldn't read the autostart task: %s" % (_said(code, out) if out else "no answer"))


TASK_NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


def _wanted(xml):
    """What our task XML asks for: the one action and the one logon trigger."""
    root = ET.fromstring(xml.encode("utf-16"))
    ex = root.find("t:Actions/t:Exec", TASK_NS)
    tr = root.find("t:Triggers/t:LogonTrigger", TASK_NS)
    get = lambda el, tag: (el.findtext("t:" + tag, default="", namespaces=TASK_NS) or "").strip()
    return {"exe": get(ex, "Command"), "args": get(ex, "Arguments"), "workdir": get(ex, "WorkingDirectory"),
            "user": get(tr, "UserId"), "delay": get(tr, "Delay")}


def _same_user(a, b):
    a, b = (a or "").lower(), (b or "").lower()
    return bool(a) and (a == b or a.split("\\")[-1] == b.split("\\")[-1])


def definition_problem(info, want):
    """None when the registered task does what we wrote, else what differs."""
    acts, trigs = info.get("Actions") or [], info.get("Triggers") or []
    if len(acts) != 1 or len(trigs) != 1:
        return "it has %d action(s) and %d trigger(s), not 1 and 1" % (len(acts), len(trigs))
    a, t = acts[0], trigs[0]
    if a.get("Kind") != "MSFT_TaskExecAction" or a.get("Execute") != want["exe"] or \
            (a.get("Arguments") or "") != want["args"] or (a.get("WorkingDirectory") or "") != want["workdir"]:
        return "its program or arguments aren't the ones Statspad wrote"
    if t.get("Kind") != "MSFT_TaskLogonTrigger" or t.get("Enabled") is not True or \
            (t.get("Delay") or "") != want["delay"] or not _same_user(t.get("UserId"), want["user"]):
        return "its sign-in trigger isn't the one Statspad wrote"
    return None


def task_create(name, xml):
    """Registers (or replaces) the task, then reads it back: ok only when Task Scheduler shows exactly our program,
    arguments, folder and sign-in trigger. An error, an unreadable answer or a different definition (an older task
    left in place) is failed."""
    try:
        want = _wanted(xml)
    except ET.ParseError as e:
        return failed("the task definition is invalid: %s" % e)
    f = Path(tempfile.gettempdir()) / ("statspad-task-%d.xml" % os.getpid())
    try:
        f.write_text(xml, encoding="utf-16")
    except OSError as e:
        return failed("couldn't write the task file: %s" % e)
    try:
        code, out = _ps(REGISTER_PS, FILE=f, NAME=name)
    finally:
        try:
            f.unlink()
        except OSError:
            pass
    if code != 0 or out.strip().splitlines()[-1:] != ["REGISTERED"]:
        return failed("Task Scheduler didn't take the task: %s" % (out if code is None else _said(code, out)))
    after = task_query(name)                        # the registered definition is the proof, not the exit code
    if not after.is_ok:
        return failed("couldn't confirm the task: %s" % (after.reason or "it isn't there afterwards"))
    problem = definition_problem(after.info, want)
    if problem:
        return failed("the task Task Scheduler has isn't the one Statspad wrote: %s" % problem)
    if after.detail == "Disabled":                  # our XML enables it; still disabled means it won't run at sign-in
        return failed("Task Scheduler has the task, but it is disabled, so it won't start at sign-in")
    return ok(after.detail)


RUNNING = ("Running", "Queued")


def task_run(name):
    """ok when Task Scheduler shows the task running afterwards, else failed."""
    code, out = schtasks("/Run", "/TN", name)
    after = task_query(name)
    if code == 0 and after.is_ok and after.detail in RUNNING:
        return ok(after.detail)
    return failed("Task Scheduler didn't start the task: %s" % (
        _said(code, out) if code != 0 else after.reason or "its state is %s" % after.detail))


STOPPED = ("Ready", "Disabled")    # the only states that prove the task isn't running (Unknown proves nothing)
END_WAIT = 10                      # s to wait for Task Scheduler to show a stopped state after /End
_sleep, _clock = time.sleep, time.monotonic      # tests replace these


def task_end(name):
    """ok when Task Scheduler shows the task Ready or Disabled (ended now, or it wasn't running), absent when there
    is no task, failed otherwise: Running, Queued and Unknown are ended and then polled until a stopped state shows,
    up to END_WAIT; a state that stays unknown, can't be read, or a refused or timed-out end is failed."""
    q = task_query(name)
    if not q.is_ok or q.detail in STOPPED:
        return q                                    # absent, failed, or verified not running: nothing to end
    code, out = schtasks("/End", "/TN", name)
    deadline = _clock() + END_WAIT
    while True:
        after = task_query(name)
        if after.is_absent or (after.is_ok and after.detail in STOPPED):
            return after
        if _clock() >= deadline:
            break
        _sleep(0.5)
    return failed("Task Scheduler didn't end the task: %s" % (
        _said(code, out) if code != 0 else after.reason or "it is still %s" % after.detail))


def task_delete(name):
    """ok when deleted, absent when there was no task (Task Scheduler says so), failed otherwise. Either way it is
    Task Scheduler's answer afterwards that counts."""
    before = task_query(name)
    if not before.is_ok:
        return before                               # absent: nothing to delete; failed: don't act on an unknown
    code, out = schtasks("/Delete", "/TN", name, "/F")
    after = task_query(name)
    if after.is_absent:
        return ok(reason=out) if code == 0 else after
    return failed("Task Scheduler didn't delete the task: %s" % (
        _said(code, out) if code != 0 else after.reason or "it is still there"))


# ---------- features (platform.features()): the server's Windows calls, one place ----------
NAME = "Windows"
KEYCHAIN = "Windows Credential Manager"
OWN_KEYS_IN_FILE = False
AUDIO_NEEDS = "Needs the Windows audio packages"


def audio_backend():
    """Master volume, mute and outputs through pycaw (Core Audio over COM)."""
    importlib.import_module("pycaw.pycaw")     # fails here, with the reason, when the package is missing
    from .windows_pc import PycawAudio
    return PycawAudio()


def windows_backend():
    from .windows_pc import Win32Windows
    return Win32Windows()


def clipboard_backend():
    from .windows_pc import Win32Clipboard
    return Win32Clipboard()


def input_backend():
    try:
        ctypes.windll.user32  # noqa: B018
    except AttributeError:
        return None, "Not on this OS"
    from .windows_input import Win32Input
    return Win32Input(), None


def media_backend():
    """The Windows media session (GlobalSystemMediaTransportControls). Its `available` is False without the winrt
    packages; the media task then doesn't start."""
    from .windows_media import Media
    return Media()


def speech_engine():
    """Windows' own OneCore voices (tts.py's engine after Piper). Raises when there are none."""
    from .windows_tts import OneCore
    return OneCore()


def boost_thread():
    """Above-normal priority for the calling thread (the Remote glide), so steps stay on time when the PC is busy."""
    try:
        k = ctypes.windll.kernel32
        k.SetThreadPriority(k.GetCurrentThread(), 2)
    except (AttributeError, OSError):
        pass


def gpu_sources():
    return ("nvml", "lhm")


def press(vks, ext):
    """Key down in order, up in reverse (keybd_event). ext: the virtual keys sent with the extended flag."""
    user32 = ctypes.windll.user32
    for vk in vks:
        user32.keybd_event(vk, 0, 1 if vk in ext else 0, 0)
    for vk in reversed(vks):
        user32.keybd_event(vk, 0, (1 if vk in ext else 0) | 2, 0)


def lock():
    """Lock the PC. Injected Win+L is ignored by Windows (winlogon only takes it from a real keyboard), so this
    calls LockWorkStation, which works from any process in the signed-in user's session."""
    if not ctypes.windll.user32.LockWorkStation():
        raise OSError("LockWorkStation failed (error %d)" % ctypes.GetLastError())


def launch(cmd, cwd=None):
    """A launch button: the program and its arguments, no shell."""
    subprocess.Popen(cmd, shell=False, cwd=cwd)


def open_url(url):
    """The default browser opens an http(s) URL that statspad/macros.py already cleaned: ShellExecute through
    os.startfile, never `cmd /c start` (cmd would read & and ^ in the address)."""
    os.startfile(url)


def apps():
    """{name: shortcut path} of the Start menu's apps (the .lnk files in both Programs folders)."""
    out = {}
    for base in (os.environ.get("ProgramData"), os.environ.get("APPDATA")):
        if not base:
            continue
        root = Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        for dirpath, _, files in os.walk(root):
            for f in sorted(files):
                if f.lower().endswith(".lnk") and not f.lower().startswith(("uninstall", "remove ")):
                    out.setdefault(f[:-4], os.path.join(dirpath, f))
    return out


def open_app(path):
    """Start an app from a shortcut path that apps() returned."""
    os.startfile(str(path))


def open_accessibility_settings():
    raise OSError("Only on macOS")


def open_screen_recording_settings():
    raise OSError("Only on macOS")


FIREWALL_NAMES = ("Statspad", "statspad.exe")   # install.md's rule; the name Windows' own prompt gives the app
FIREWALL_TIMEOUT = 2


def firewall_rule():
    """Is there an inbound Windows Firewall rule for Statspad? ok(name), absent() or failed(reason). netsh's exit
    code says it (0: a rule with that name exists, 1: none), not its translated text. Only reads; changes nothing."""
    for name in FIREWALL_NAMES:
        try:
            r = RUN(["netsh", "advfirewall", "firewall", "show", "rule", "name=%s" % name, "dir=in"],
                    capture_output=True, text=True, creationflags=NO_WINDOW, timeout=FIREWALL_TIMEOUT)
        except subprocess.TimeoutExpired:
            return failed("netsh didn't answer within %d s" % FIREWALL_TIMEOUT)
        except OSError as e:
            return failed("netsh couldn't run: %s" % e)
        if r.returncode == 0:
            return ok(name)
    return absent()


def open_folder(path):
    """Show a folder in Explorer (the app window's "Open data folder"). Only an existing folder, never a file."""
    import os
    if not os.path.isdir(path):
        raise OSError("%s isn't a folder" % path)
    os.startfile(path)                      # a folder opens in Explorer; nothing is run


def autostart():
    """W1's Task Scheduler task (`statspad autostart on|off`, a copy run from source): get() and set(on) return an
    Op. The installed app uses the tray app's own entry instead (statspad/shell.py)."""
    from ..cli import TaskAutostart
    return TaskAutostart()
