"""Windows helpers for the launcher (ctypes and winreg, no extra dependency).

- Job Object with KILL_ON_JOB_CLOSE: every process of the launcher (the shell,
  its streaming server, ffmpeg and alass) ends with it, even when it is killed;
- process list, image path, and the owner of a listening TCP port;
- message boxes and a Windows notification;
- autostart entries (Run keys, Startup folder) of the official Stremio.

Windows only: importing this module elsewhere raises ImportError.
"""

from __future__ import annotations

import ctypes
import os
import socket
import struct
import subprocess
import sys
import time
import winreg
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

if sys.platform != "win32":
    raise ImportError("autosync.winsys is Windows only")

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)

CREATE_NO_WINDOW = 0x08000000
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 0x102

kernel32.CreateJobObjectW.restype = wintypes.HANDLE
kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
kernel32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
kernel32.QueryInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
                                               ctypes.POINTER(wintypes.DWORD))
kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD))
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
user32.MessageBoxW.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT)
iphlpapi.GetExtendedTcpTable.argtypes = (wintypes.LPVOID, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                                         wintypes.ULONG, ctypes.c_int, wintypes.ULONG)

INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value


# --- Job Object -------------------------------------------------------------

class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


_JOB_BASIC_PROCESS_ID_LIST = 3
_JOB_EXTENDED_LIMITS = 9
_KILL_ON_JOB_CLOSE = 0x2000


class Job:
    """A Job Object that kills its processes when its last handle closes.

    The launcher puts itself in it: children inherit the job, so the shell,
    its streaming server, ffmpeg and alass all end with the launcher, even if
    it is killed (the handle closes with the process)."""

    def __init__(self) -> None:
        self.handle = kernel32.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(self.handle, _JOB_EXTENDED_LIMITS, ctypes.byref(limits),
                                                ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())

    def add_current_process(self) -> None:
        if not kernel32.AssignProcessToJobObject(self.handle, kernel32.GetCurrentProcess()):
            raise ctypes.WinError(ctypes.get_last_error())

    def process_ids(self) -> list[int]:
        count = 1024

        class _List(ctypes.Structure):
            _fields_ = [("Assigned", wintypes.DWORD), ("Listed", wintypes.DWORD),
                        ("Ids", ctypes.c_size_t * count)]

        info = _List()
        if not kernel32.QueryInformationJobObject(self.handle, _JOB_BASIC_PROCESS_ID_LIST, ctypes.byref(info),
                                                  ctypes.sizeof(info), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return [int(info.Ids[i]) for i in range(info.Listed)]


# --- Processes ----------------------------------------------------------------

class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))


@dataclass
class ProcessInfo:
    pid: int
    parent: int
    name: str


def processes() -> list[ProcessInfo]:
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snapshot == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    found = []
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            found.append(ProcessInfo(entry.th32ProcessID, entry.th32ParentProcessID, entry.szExeFile))
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return found


def processes_named(name: str) -> list[ProcessInfo]:
    return [process for process in processes() if process.name.lower() == name.lower()]


def image_path(pid: int) -> str | None:
    if pid == 4:
        return "System"
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return buffer.value
    finally:
        kernel32.CloseHandle(handle)


kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(ctypes.c_ulonglong),) * 4
kernel32.GetSystemTimePreciseAsFileTime.argtypes = (ctypes.POINTER(ctypes.c_ulonglong),)


def process_age_ms(pid: int | None = None) -> float | None:
    """Milliseconds since the process was created (this one by default), or None."""
    handle = kernel32.GetCurrentProcess() if pid is None else         kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        created, ended, kernel, user, now = (ctypes.c_ulonglong() for _ in range(5))
        if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(ended), ctypes.byref(kernel),
                                        ctypes.byref(user)):
            return None
        kernel32.GetSystemTimePreciseAsFileTime(ctypes.byref(now))
        return (now.value - created.value) / 10_000  # FILETIME: 100 ns
    finally:
        if pid is not None:
            kernel32.CloseHandle(handle)


def kill_tree(pid: int, timeout_s: float = 10.0) -> bool:
    """Ends a process and its children (taskkill /T /F). True once it is gone."""
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], stdin=subprocess.DEVNULL,
                   capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=timeout_s)
    return wait_exit(pid, timeout_s)


def wait_exit(pid: int, timeout_s: float | None = None) -> bool:
    """Waits until the process ends. True once it is gone (or never existed)."""
    handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    if not handle:
        return True
    try:
        wait_ms = 0xFFFFFFFF if timeout_s is None else int(timeout_s * 1000)
        return kernel32.WaitForSingleObject(handle, wait_ms) == WAIT_OBJECT_0
    finally:
        kernel32.CloseHandle(handle)


# --- TCP listeners ------------------------------------------------------------

class _Tcp4Row(ctypes.Structure):
    _fields_ = [("state", wintypes.DWORD), ("localAddr", wintypes.DWORD), ("localPort", wintypes.DWORD),
                ("remoteAddr", wintypes.DWORD), ("remotePort", wintypes.DWORD), ("pid", wintypes.DWORD)]


class _Tcp6Row(ctypes.Structure):
    _fields_ = [("localAddr", ctypes.c_ubyte * 16), ("localScope", wintypes.DWORD), ("localPort", wintypes.DWORD),
                ("remoteAddr", ctypes.c_ubyte * 16), ("remoteScope", wintypes.DWORD),
                ("remotePort", wintypes.DWORD), ("state", wintypes.DWORD), ("pid", wintypes.DWORD)]


@dataclass
class Listener:
    address: str
    port: int
    pid: int


def _table(family: int, row_type) -> list:
    size = wintypes.DWORD(0)
    listener_table = 3  # TCP_TABLE_OWNER_PID_LISTENER
    iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False, family, listener_table, 0)
    for _ in range(3):
        buffer = ctypes.create_string_buffer(size.value + 4096)
        size = wintypes.DWORD(len(buffer))
        result = iphlpapi.GetExtendedTcpTable(buffer, ctypes.byref(size), False, family, listener_table, 0)
        if result == 0:
            count = struct.unpack_from("I", buffer, 0)[0]
            offset = ctypes.sizeof(wintypes.DWORD)
            # Rows are DWORD aligned after the count.
            return [row_type.from_buffer_copy(buffer, offset + i * ctypes.sizeof(row_type)) for i in range(count)]
        if result != 122:  # ERROR_INSUFFICIENT_BUFFER
            break
    return []


def listeners(port: int) -> list[Listener]:
    found = []
    for row in _table(socket.AF_INET, _Tcp4Row):
        if socket.ntohs(row.localPort & 0xFFFF) == port:
            found.append(Listener(socket.inet_ntoa(struct.pack("<I", row.localAddr)), port, row.pid))
    for row in _table(socket.AF_INET6, _Tcp6Row):
        if socket.ntohs(row.localPort & 0xFFFF) == port:
            found.append(Listener(socket.inet_ntop(socket.AF_INET6, bytes(row.localAddr)), port, row.pid))
    return found


def port_free(host: str, port: int) -> bool:
    """True when nothing listens on host:port (or on every address) and it can be bound."""
    if any(listener.address in (host, "0.0.0.0", "::") for listener in listeners(port)):
        return False
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR), 1)
        probe.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def port_owner(port: int) -> str:
    """Who holds the port, for a message: name, PID and path."""
    for listener in listeners(port):
        if listener.pid == 4:
            return "System (PID 4) : le service HTTP de Windows (http.sys, IIS ou une réservation d'URL)"
        path = image_path(listener.pid)
        name = Path(path).name if path else "processus inconnu"
        return f"{name} (PID {listener.pid}{', ' + path if path and path != name else ''})"
    return "un processus inconnu (aucun écouteur visible : port réservé ou exclu par Windows ?)"


def wait_ports_closed(host: str, ports: list[int], timeout_s: float) -> list[int]:
    """Ports still listening after timeout_s (empty when all are closed)."""
    deadline = time.monotonic() + timeout_s
    while True:
        still = [port for port in ports
                 if any(listener.address in (host, "0.0.0.0", "::") for listener in listeners(port))]
        if not still or time.monotonic() > deadline:
            return still
        time.sleep(0.2)


# --- Messages -----------------------------------------------------------------

MB_OK = 0x0
MB_YESNO = 0x4
MB_ICONERROR = 0x10
MB_ICONQUESTION = 0x20
MB_ICONWARNING = 0x30
MB_ICONINFORMATION = 0x40
_MB_FRONT = 0x10000 | 0x40000  # MB_SETFOREGROUND | MB_TOPMOST
IDYES = 6


def message(text: str, title: str, icon: int = MB_ICONERROR) -> None:
    user32.MessageBoxW(None, text, title, MB_OK | icon | _MB_FRONT)


def ask(text: str, title: str, icon: int = MB_ICONQUESTION) -> bool:
    return user32.MessageBoxW(None, text, title, MB_YESNO | icon | _MB_FRONT) == IDYES


# A toast needs an AppUserModelID registered with Windows: Windows PowerShell's.
_TOAST_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
_TOAST_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$title = [Security.SecurityElement]::Escape($env:AUTOSYNC_TOAST_TITLE)
$text = [Security.SecurityElement]::Escape($env:AUTOSYNC_TOAST_TEXT)
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml("<toast><visual><binding template='ToastGeneric'><text>$title</text><text>$text</text></binding></visual></toast>")
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:AUTOSYNC_TOAST_APP).Show($toast)
"""


def notify(title: str, text: str, timeout_s: float = 20.0) -> bool:
    """Windows notification (toast). False if it could not be shown."""
    env = {**os.environ, "AUTOSYNC_TOAST_TITLE": title, "AUTOSYNC_TOAST_TEXT": text,
           "AUTOSYNC_TOAST_APP": _TOAST_APP_ID}
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _TOAST_SCRIPT],
            stdin=subprocess.DEVNULL, capture_output=True, env=env, creationflags=CREATE_NO_WINDOW, timeout=timeout_s)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


# --- Autostart ----------------------------------------------------------------

_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_WOW = r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run"
_APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved"


@dataclass
class AutostartEntry:
    # "run" (Run key) or "folder" (Startup folder); scope "user" or "machine".
    kind: str
    scope: str
    name: str
    command: str

    @property
    def label(self) -> str:
        where = {("run", "user"): "registre, HKCU Run", ("run", "machine"): "registre, HKLM Run",
                 ("folder", "user"): "dossier Démarrage", ("folder", "machine"): "dossier Démarrage commun"}
        return f"{self.name} ({where[(self.kind, self.scope)]})"


def _approved_enabled(scope_key, kind: str, name: str) -> bool:
    sub = "Run" if kind == "run" else "StartupFolder"
    try:
        with winreg.OpenKey(scope_key, f"{_APPROVED}\\{sub}") as key:
            data, _ = winreg.QueryValueEx(key, name)
    except OSError:
        return True
    # Task Manager writes 02 (enabled) or 03 (disabled) in the first byte.
    return not (isinstance(data, bytes) and data and data[0] & 1)


def stremio_autostart(exclude: tuple[str, ...] = ()) -> list[AutostartEntry]:
    """Enabled autostart entries that start Stremio, other than ours."""
    found = []

    def keep(text: str) -> bool:
        lowered = text.lower()
        return "stremio" in lowered and not any(word.lower() in lowered for word in exclude)

    for root, scope, path in ((winreg.HKEY_CURRENT_USER, "user", _RUN), (winreg.HKEY_LOCAL_MACHINE, "machine", _RUN),
                              (winreg.HKEY_LOCAL_MACHINE, "machine", _RUN_WOW)):
        try:
            with winreg.OpenKey(root, path) as key:
                index = 0
                while True:
                    try:
                        name, value, _ = winreg.EnumValue(key, index)
                    except OSError:
                        break
                    index += 1
                    if keep(f"{name} {value}") and _approved_enabled(root, "run", name):
                        found.append(AutostartEntry("run", scope, name, str(value)))
        except OSError:
            continue
    folders = (
        ("user", winreg.HKEY_CURRENT_USER, Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\Startup"),
        ("machine", winreg.HKEY_LOCAL_MACHINE,
         Path(os.environ.get("PROGRAMDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\StartUp"),
    )
    for scope, root, folder in folders:
        if not folder.is_dir():
            continue
        for item in folder.iterdir():
            if keep(item.name) and _approved_enabled(root, "folder", item.name):
                found.append(AutostartEntry("folder", scope, item.name, str(item)))
    return found


def disable_autostart(entry: AutostartEntry) -> None:
    """Disables a user entry the way Task Manager does (reversible there)."""
    if entry.scope != "user":
        raise PermissionError("entrée machine : à désactiver dans le Gestionnaire des tâches (droits administrateur)")
    sub = "Run" if entry.kind == "run" else "StartupFolder"
    filetime = int((time.time() + 11644473600) * 10_000_000)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"{_APPROVED}\\{sub}") as key:
        winreg.SetValueEx(key, entry.name, 0, winreg.REG_BINARY, bytes([3, 0, 0, 0]) + struct.pack("<Q", filetime))


def global_environment(names: tuple[str, ...]) -> dict[str, str]:
    """Variables among names set for the user or the machine (not just this process)."""
    found = {}
    for root, path in ((winreg.HKEY_CURRENT_USER, "Environment"),
                       (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
        try:
            with winreg.OpenKey(root, path) as key:
                for name in names:
                    try:
                        value, _ = winreg.QueryValueEx(key, name)
                        found[name] = str(value)
                    except OSError:
                        pass
        except OSError:
            continue
    return found
