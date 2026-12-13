#!/usr/bin/env python3
"""
Numpad + / - keys control Windows volume (tray app, no terminal)
------------------------------------------------------------------
Always remaps:
    numpad '+' (VK_ADD)      -> Volume Up
    numpad '-' (VK_SUBTRACT) -> Volume Down

Only the numpad keys are bound: the main-keyboard '+'/'=' and '-'
keys are never intercepted and type normally.

The original numpad '+' / '-' keystrokes are swallowed, so you
cannot type those characters on the numpad while this is active.
Right-click the tray icon to Pause (type those keys normally
again), toggle "Start on startup", or Exit.

Why a background app at all?
Windows has no built-in setting to assign arbitrary numpad '+'/'-'
keys to volume. Its built-in Volume Up/Down *media keys* do exist,
though, so this app simply translates numpad '+'/'-' into those
built-in media keys (VK_VOLUME_UP / VK_VOLUME_DOWN) and Windows
shows its native OSD.

Run it windowlessly with pythonw (no terminal):
    pythonw volume_keys.py
Double-clicking run.bat / the "Volume Keys" shortcut does the same.

Debugging in a terminal (not needed normally):
    python volume_keys.py --console        # same app, with console output
    python volume_keys.py --dry-run        # console; log instead of changing volume

Implementation: stdlib-only -- a WH_KEYBOARD_LL hook + SendInput for
the key translation, and a Shell_NotifyIcon tray icon for control.
"""

import argparse
import ctypes
import os
import sys
import time
import traceback
import winreg
from ctypes import wintypes
from pathlib import Path


def _resource_dir() -> Path:
    """Where the .ico files live: _MEIPASS when frozen by PyInstaller,
    otherwise next to this script."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent


BASE_DIR = _resource_dir()
ACTIVE_ICON_PATH = BASE_DIR / "volume_keys.ico"
PAUSED_ICON_PATH = BASE_DIR / "volume_keys_paused.ico"

# ---------------------------------------------------------------- constants
WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_NULL = 0x0000
WM_USER = 0x0400
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_TRAYICON = WM_USER + 1
PM_REMOVE = 0x0001
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002

VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF

VK_ADD = 0x6B        # numpad '+'
VK_SUBTRACT = 0x6D   # numpad '-'
# NOTE: main-keyboard VK_OEM_PLUS (0xBB) / VK_OEM_MINUS (0xBD) are
# deliberately not bound -- only the numpad keys control volume.

VOLUME_UP_KEYS = {VK_ADD}
VOLUME_DOWN_KEYS = {VK_SUBTRACT}
REMAPPED_KEYS = VOLUME_UP_KEYS | VOLUME_DOWN_KEYS

# tray / menu constants
NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
MF_DISABLED = 0x00000002
MF_CHECKED = 0x00000008
TPM_RETURNCMD = 0x0100
TPM_RIGHTBUTTON = 0x0002
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
SM_CXSMICON = 49
SM_CYSMICON = 50
IDI_APPLICATION = 32512  # MAKEINTRESOURCE(32512)
MB_OK = 0x00000000
MB_ICONERROR = 0x00000010
ID_TOGGLE_PAUSE = 1001
ID_EXIT = 1002
ID_STARTUP = 1003
STARTUP_VALUE_NAME = "VolumeKeys"
STARTUP_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
TRAY_ICON_ID = 1
TRAY_CLASS_NAME = "VolumeKeysTrayWindow_v1"

# ---------------------------------------------------------------- Win32 setup
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

ULONG_PTR = ctypes.c_size_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LRESULT = ctypes.c_ssize_t
HHOOK = ctypes.c_void_p
HWND = ctypes.c_void_p
HMENU = ctypes.c_void_p
HICON = ctypes.c_void_p


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class INPUTUNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("ii", INPUTUNION),
    ]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", HWND),
        ("message", wintypes.UINT),
        ("wParam", WPARAM),
        ("lParam", LPARAM),
        ("time", wintypes.DWORD),
        ("pt", POINT),
        ("lPrivate", wintypes.DWORD),
    ]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", HICON),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", ctypes.c_wchar * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", HICON),
    ]


WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HWND, wintypes.UINT, WPARAM, LPARAM)
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, WPARAM, LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", ctypes.c_void_p),
        ("hIcon", HICON),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", ctypes.c_wchar_p),
        ("lpszClassName", ctypes.c_wchar_p),
    ]


# --- hook / input prototypes
user32.SetWindowsHookExW.restype = HHOOK
user32.SetWindowsHookExW.argtypes = [
    ctypes.c_int, HOOKPROC, ctypes.c_void_p, wintypes.DWORD,
]
user32.CallNextHookEx.restype = LRESULT
user32.CallNextHookEx.argtypes = [HHOOK, ctypes.c_int, WPARAM, LPARAM]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.UnhookWindowsHookEx.argtypes = [HHOOK]
user32.SendInput.restype = wintypes.UINT
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.PeekMessageW.restype = wintypes.BOOL
user32.PeekMessageW.argtypes = [
    ctypes.POINTER(MSG), HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT,
]
user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]

# --- tray / window prototypes
user32.DefWindowProcW.restype = LRESULT
user32.DefWindowProcW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
user32.RegisterClassW.restype = wintypes.ATOM
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.CreateWindowExW.restype = HWND
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, ctypes.c_wchar_p, ctypes.c_wchar_p, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    HWND, HMENU, ctypes.c_void_p, ctypes.c_void_p,
]
user32.DestroyWindow.restype = wintypes.BOOL
user32.DestroyWindow.argtypes = [HWND]
user32.IsWindow.restype = wintypes.BOOL
user32.IsWindow.argtypes = [HWND]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostMessageW.restype = wintypes.BOOL
user32.PostMessageW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [HWND]
user32.GetCursorPos.restype = wintypes.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.LoadImageW.restype = HICON
user32.LoadImageW.argtypes = [
    ctypes.c_void_p, ctypes.c_wchar_p, wintypes.UINT,
    ctypes.c_int, ctypes.c_int, wintypes.UINT,
]
user32.LoadIconW.restype = HICON
user32.LoadIconW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.DestroyIcon.restype = wintypes.BOOL
user32.DestroyIcon.argtypes = [HICON]
user32.RegisterWindowMessageW.restype = wintypes.UINT
user32.RegisterWindowMessageW.argtypes = [ctypes.c_wchar_p]
user32.CreatePopupMenu.restype = HMENU
user32.CreatePopupMenu.argtypes = []
user32.AppendMenuW.restype = wintypes.BOOL
user32.AppendMenuW.argtypes = [HMENU, wintypes.UINT, ctypes.c_size_t, ctypes.c_wchar_p]
user32.TrackPopupMenuEx.restype = wintypes.UINT
user32.TrackPopupMenuEx.argtypes = [
    HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, HWND, ctypes.c_void_p,
]
user32.DestroyMenu.restype = wintypes.BOOL
user32.DestroyMenu.argtypes = [HMENU]
user32.MessageBoxW.restype = ctypes.c_int
user32.MessageBoxW.argtypes = [HWND, ctypes.c_wchar_p, ctypes.c_wchar_p, wintypes.UINT]

shell32.Shell_NotifyIconW.restype = wintypes.BOOL
shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]

kernel32.GetModuleHandleW.restype = ctypes.c_void_p
kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
kernel32.CreateMutexW.restype = ctypes.c_void_p
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, ctypes.c_wchar_p]

# ------------------------------------------------------------------- state
DRY_RUN = False
CONSOLE_MODE = False
PAUSED = False
_tray_hwnd = None
_icon_active = None
_icon_paused = None
_TASKBAR_CREATED_MSG = 0


def send_media_key(vk: int) -> None:
    """Send a Volume Up/Down media-key press (down + up) via SendInput."""
    events = (INPUT * 2)()
    events[0].type = INPUT_KEYBOARD
    events[0].ii.ki.wVk = vk
    events[0].ii.ki.dwFlags = 0
    events[1].type = INPUT_KEYBOARD
    events[1].ii.ki.wVk = vk
    events[1].ii.ki.dwFlags = KEYEVENTF_KEYUP
    sent = user32.SendInput(2, events, ctypes.sizeof(INPUT))
    if sent != 2:
        err = ctypes.get_last_error()
        raise OSError(err, f"SendInput(VK=0x{vk:02X}) failed, last error {err}")


# ------------------------------------------------------------------- hook
def hook_proc(n_code: int, w_param: WPARAM, l_param: LPARAM) -> LRESULT:
    if n_code < 0:
        return user32.CallNextHookEx(None, n_code, w_param, l_param)

    if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN, WM_KEYUP, WM_SYSKEYUP):
        kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
        vk = kb.vkCode
        if vk in REMAPPED_KEYS and not PAUSED:
            # NOTE: we intentionally also handle *injected* events
            # (flags & LLKHF_INJECTED). Our output keys are
            # VK_VOLUME_UP/DOWN -- different VKs -- so there is no
            # re-entry loop, and synthetic numpad '+' presses still remap.
            if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                target = VK_VOLUME_UP if vk in VOLUME_UP_KEYS else VK_VOLUME_DOWN
                if DRY_RUN:
                    print(f"[dry-run] VK 0x{vk:02X} -> "
                          f"{'VOLUME_UP' if target == VK_VOLUME_UP else 'VOLUME_DOWN'}",
                          flush=True)
                else:
                    send_media_key(target)
            return 1  # swallow: don't let numpad '+'/'-' reach the focused app

    return user32.CallNextHookEx(None, n_code, w_param, l_param)


# Keep a global reference so the callback is never garbage-collected.
_hook_proc_ref = HOOKPROC(hook_proc)


def acquire_single_instance_mutex():
    """Prevent two copies running at once (which would double-step volume)."""
    handle = kernel32.CreateMutexW(
        None, False, "Local\\VolumePlusMinusKeys_SingleInstance_v1")
    if not handle:
        err = ctypes.get_last_error()
        raise OSError(err, f"CreateMutexW failed, last error {err}")
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        return None
    return handle  # keep referenced for process lifetime


# ------------------------------------------------------------------- tray
def _load_icon(path: Path):
    """Load an .ico at tray size; fall back to the generic app icon."""
    cx = user32.GetSystemMetrics(SM_CXSMICON) or 16
    cy = user32.GetSystemMetrics(SM_CYSMICON) or 16
    icon = user32.LoadImageW(None, str(path), IMAGE_ICON, cx, cy, LR_LOADFROMFILE)
    if not icon:
        icon = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
    return icon


def _tip_text() -> str:
    state = "PAUSED" if PAUSED else "ON"
    return f"Volume keys (numpad + / -): {state} - right-click for menu"


def _notify_data(flags: int) -> NOTIFYICONDATAW:
    nid = NOTIFYICONDATAW()
    nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
    nid.hWnd = _tray_hwnd
    nid.uID = TRAY_ICON_ID
    nid.uFlags = flags
    nid.uCallbackMessage = WM_TRAYICON
    nid.hIcon = _icon_paused if PAUSED else _icon_active
    nid.szTip = _tip_text()
    return nid


def add_tray_icon() -> None:
    nid = _notify_data(NIF_MESSAGE | NIF_ICON | NIF_TIP)
    if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
        err = ctypes.get_last_error()
        raise OSError(err, f"Shell_NotifyIconW(NIM_ADD) failed, last error {err}")


def modify_tray_icon() -> None:
    nid = _notify_data(NIF_ICON | NIF_TIP)
    shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))


def delete_tray_icon() -> None:
    if _tray_hwnd:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = _tray_hwnd
        nid.uID = TRAY_ICON_ID
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))


# Windows 11 hides every newly-registered tray icon in the overflow
# (the "^" flyout) unless it is "promoted". Visibility is stored per
# icon at HKCU\Control Panel\NotifyIconSettings\<id> as the DWORD
# IsPromoted (1 = always show on taskbar). Explorer creates our
# subkey on NIM_ADD (matched by ExecutablePath + tooltip + UID) with
# IsPromoted unset. We set it to 1 the first time we see our entry --
# but if it is explicitly 0, the user hid us in Settings on purpose,
# and we respect that instead of overriding them on every launch.
def try_promote_tray_icon() -> bool:
    """Best-effort promotion of our own icon. True when finished."""
    expected_exe = os.path.normpath(sys.executable).lower()
    try:
        root = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Control Panel\NotifyIconSettings",
            0, winreg.KEY_READ | winreg.KEY_SET_VALUE)
    except OSError:
        return True  # key absent (older Windows): nothing to promote
    try:
        index = 0
        while True:
            try:
                sub_name = winreg.EnumKey(root, index)
            except OSError:
                break
            index += 1
            try:
                sub = winreg.OpenKey(
                    root, sub_name, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE)
            except OSError:
                continue
            try:
                def _get(name):
                    try:
                        return winreg.QueryValueEx(sub, name)[0]
                    except OSError:
                        return None

                exe_path = _get("ExecutablePath")
                tooltip = _get("InitialTooltip") or ""
                uid = _get("UID")
                # Prefer an exact exe-path match; a tooltip-only match
                # counts only when Explorer has not filled in
                # ExecutablePath yet. Stale entries from a previous
                # host exe (same tooltip, different path) are skipped.
                ours_by_tooltip = tooltip.startswith("Volume keys") and not exe_path
                ours_by_exe = (
                    bool(exe_path)
                    and os.path.normpath(exe_path).lower() == expected_exe
                    and uid == TRAY_ICON_ID)
                if not (ours_by_tooltip or ours_by_exe):
                    continue
                promoted = _get("IsPromoted")
                if promoted is None:
                    winreg.SetValueEx(sub, "IsPromoted", 0, winreg.REG_DWORD, 1)
                    # Nudge Explorer to re-read visibility for the live icon.
                    modify_tray_icon()
                # 1 = already shown; 0 = user explicitly hid us: respect it.
                return True
            finally:
                winreg.CloseKey(sub)
    finally:
        winreg.CloseKey(root)
    return False


def _autostart_command() -> str:
    """Command line that launches this app at logon (windowless)."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    # Script mode: launch with pythonw so no terminal appears at logon.
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else exe
    return f'"{launcher}" "{Path(__file__).resolve()}"'


def is_autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_RUN_KEY, 0,
                            winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, STARTUP_VALUE_NAME)
            return True
    except OSError:
        return False


def set_autostart(enabled: bool) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_RUN_KEY, 0,
                        winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, STARTUP_VALUE_NAME, 0, winreg.REG_SZ,
                              _autostart_command())
        else:
            try:
                winreg.DeleteValue(key, STARTUP_VALUE_NAME)
            except FileNotFoundError:
                pass


def toggle_autostart() -> None:
    """Flip the 'start on startup' setting, reporting failures."""
    enabled = not is_autostart_enabled()
    try:
        set_autostart(enabled)
    except OSError as exc:
        if CONSOLE_MODE:
            print(f"Could not update startup setting: {exc}", file=sys.stderr)
        else:
            user32.MessageBoxW(
                None, f"Could not update the startup setting:\n{exc}",
                "Volume Keys", MB_OK | MB_ICONERROR)
        return
    if CONSOLE_MODE:
        print(f"Start on startup: {'ON' if enabled else 'OFF'}", flush=True)


def set_paused(paused: bool) -> None:
    global PAUSED
    PAUSED = paused
    modify_tray_icon()
    if CONSOLE_MODE:
        print(f"{'Paused' if PAUSED else 'Active'}: "
              f"numpad +/- {'passed through' if PAUSED else 'control volume'}", flush=True)


def show_context_menu(hwnd) -> None:
    menu = user32.CreatePopupMenu()
    if not menu:
        return
    try:
        status = "Volume keys: PAUSED" if PAUSED else "Volume keys: ACTIVE"
        user32.AppendMenuW(menu, MF_STRING | MF_DISABLED, 0, status)
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(
            menu, MF_STRING, ID_TOGGLE_PAUSE,
            "Resume (numpad + / -)" if PAUSED else "Pause (numpad + / -)")
        startup_flags = MF_STRING | (MF_CHECKED if is_autostart_enabled() else 0)
        user32.AppendMenuW(menu, startup_flags, ID_STARTUP, "Start on startup")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, ID_EXIT, "Exit")
        pt = POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        # Required so the menu dismisses correctly on outside click.
        user32.SetForegroundWindow(hwnd)
        cmd = user32.TrackPopupMenuEx(
            menu, TPM_RETURNCMD | TPM_RIGHTBUTTON, pt.x, pt.y, hwnd, None)
        user32.PostMessageW(hwnd, WM_NULL, 0, 0)
    finally:
        user32.DestroyMenu(menu)

    if cmd == ID_TOGGLE_PAUSE:
        set_paused(not PAUSED)
    elif cmd == ID_STARTUP:
        toggle_autostart()
    elif cmd == ID_EXIT:
        user32.DestroyWindow(hwnd)


def window_proc(hwnd, msg, w_param, l_param) -> LRESULT:
    if msg == WM_TRAYICON:
        mouse_msg = l_param & 0xFFFF
        if mouse_msg in (WM_RBUTTONUP, WM_CONTEXTMENU):
            show_context_menu(hwnd)
        elif mouse_msg == WM_LBUTTONDBLCLK:
            set_paused(not PAUSED)
        return 0
    if _TASKBAR_CREATED_MSG and msg == _TASKBAR_CREATED_MSG:
        # Explorer restarted: re-add the tray icon that it dropped.
        add_tray_icon()
        return 0
    if msg == WM_COMMAND:
        cmd_id = w_param & 0xFFFF
        if cmd_id == ID_TOGGLE_PAUSE:
            set_paused(not PAUSED)
        elif cmd_id == ID_STARTUP:
            toggle_autostart()
        elif cmd_id == ID_EXIT:
            user32.DestroyWindow(hwnd)
        return 0
    if msg == WM_CLOSE:
        user32.DestroyWindow(hwnd)
        return 0
    if msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, w_param, l_param)


_window_proc_ref = WNDPROC(window_proc)


def create_tray_window():
    global _tray_hwnd, _TASKBAR_CREATED_MSG
    _TASKBAR_CREATED_MSG = user32.RegisterWindowMessageW("TaskbarCreated")
    hmod = kernel32.GetModuleHandleW(None)
    wc = WNDCLASSW()
    wc.lpfnWndProc = _window_proc_ref
    wc.hInstance = hmod
    wc.lpszClassName = TRAY_CLASS_NAME
    if not user32.RegisterClassW(ctypes.byref(wc)):
        err = ctypes.get_last_error()
        if err != 1410:  # ERROR_CLASS_ALREADY_EXISTS
            raise OSError(err, f"RegisterClassW failed, last error {err}")
    # Style 0 and never shown: a purely hidden window that owns the tray icon.
    # (WS_POPUP matches pystray, the reference tray implementation.)
    hwnd = user32.CreateWindowExW(
        0, TRAY_CLASS_NAME, "Volume Keys", 0x80000000, 0, 0, 0, 0, None, None, hmod, None)
    if not hwnd:
        err = ctypes.get_last_error()
        raise OSError(err, f"CreateWindowExW failed, last error {err}")
    _tray_hwnd = hwnd
    return hwnd


# ------------------------------------------------------------------- errors
def report_fatal(message: str) -> None:
    """Surface a fatal error the same way in both modes (console or tray)."""
    if CONSOLE_MODE:
        print(f"Error: {message}", file=sys.stderr, flush=True)
    else:
        user32.MessageBoxW(None, message, "Volume Keys", MB_OK | MB_ICONERROR)


def log_exception() -> None:
    """Append a traceback to volume_keys.log next to the exe/script."""
    try:
        log_dir = (Path(sys.executable).parent
                   if getattr(sys, "frozen", False) else BASE_DIR)
        log_path = log_dir / "volume_keys.log"
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write("\n--- volume_keys error ---\n")
            traceback.print_exc(file=fh)
    except Exception:
        pass


# ------------------------------------------------------------------- main
def main() -> int:
    global DRY_RUN, CONSOLE_MODE, PAUSED, _icon_active, _icon_paused
    parser = argparse.ArgumentParser(
        description="Make numpad '+' and '-' control Windows volume.")
    parser.add_argument(
        "--console", action="store_true",
        help="run in a terminal with console output and no tray icon")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="console mode: intercept numpad +/- and log them instead of changing volume")
    parser.add_argument(
        "--start-paused", action="store_true",
        help="start tray app paused (numpad +/- type normally until resumed)")
    args = parser.parse_args()

    DRY_RUN = args.dry_run
    CONSOLE_MODE = args.console or args.dry_run
    PAUSED = args.start_paused

    _mutex = acquire_single_instance_mutex()
    if _mutex is None:
        if CONSOLE_MODE:
            print("volume_keys.py is already running; exiting.", file=sys.stderr)
        return 0

    hook = None
    try:
        hmod = kernel32.GetModuleHandleW(None)
        hook = user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, _hook_proc_ref, hmod, 0)
        if not hook:
            err = ctypes.get_last_error()
            raise OSError(err, f"Failed to install keyboard hook (error {err})")

        if not CONSOLE_MODE:
            _icon_active = _load_icon(ACTIVE_ICON_PATH)
            _icon_paused = _load_icon(PAUSED_ICON_PATH)
            create_tray_window()
            add_tray_icon()
            message = (_tip_text() + ". Double-click icon to pause/resume.")
        else:
            message = ("Volume keys active: numpad + -> Volume Up, "
                       "numpad - -> Volume Down."
                       if not PAUSED else
                       "Volume keys started PAUSED (numpad +/- type normally).")
            if DRY_RUN:
                message += " [dry-run: volume will not change]"
            message += " Press Ctrl+C in this window to stop."

        if CONSOLE_MODE:
            print(message, flush=True)

        msg = MSG()
        promote_done = CONSOLE_MODE  # only tray mode needs promotion
        promote_deadline = time.monotonic() + 15.0
        next_promote_at = 0.0
        try:
            while True:
                if not promote_done:
                    now = time.monotonic()
                    if now >= next_promote_at:
                        promote_done = try_promote_tray_icon()
                        next_promote_at = now + 0.25
                    if now > promote_deadline:
                        promote_done = True  # give up quietly; icon still works in overflow
                if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    if msg.message == WM_QUIT:
                        break
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                else:
                    time.sleep(0.01)
        except KeyboardInterrupt:
            if CONSOLE_MODE:
                print("\nStopped.")
    except Exception as exc:  # unexpected: report instead of dying silently
        log_exception()
        report_fatal(f"{exc}\n\nDetails written to volume_keys.log "
                     f"next to {Path(__file__).name}.")
        return 1
    finally:
        if hook:
            user32.UnhookWindowsHookEx(hook)
        if not CONSOLE_MODE and _tray_hwnd:
            delete_tray_icon()
            if user32.IsWindow(_tray_hwnd):
                user32.DestroyWindow(_tray_hwnd)
            for icon in (_icon_active, _icon_paused):
                if icon:
                    user32.DestroyIcon(icon)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
