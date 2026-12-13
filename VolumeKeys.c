/*
 * VolumeKeys - numpad '+' / '-' keys control Windows volume (native tray app)
 * ----------------------------------------------------------------------------
 * Always remaps:
 *     numpad '+' (VK_ADD)      -> Volume Up
 *     numpad '-' (VK_SUBTRACT) -> Volume Down
 * by translating them into Windows' built-in VK_VOLUME_UP / VK_VOLUME_DOWN
 * media keys (Windows shows its native volume OSD).
 *
 * Only the numpad keys are bound: the main-keyboard '+'/'=' (VK_OEM_PLUS)
 * and '-' (VK_OEM_MINUS) keys are never intercepted and type normally.
 *
 * Tray icon: right-click for a menu (status, Pause/Resume,
 * "Start on startup" checkable item backed by HKCU\...\Run, Exit);
 * double-click toggles pause. While paused, numpad '+'/'-' type normally.
 *
 * Single process, no runtime dependencies beyond Windows itself.
 * Build (Zig): see README.md.
 */

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <shellapi.h>
#include <strsafe.h>

/* ------------------------------------------------------------ constants */
#define WM_TRAYICON (WM_USER + 1)
#define TRAY_ICON_ID 1
#define TIMER_PROMOTE 1

#define ID_TOGGLE_PAUSE 1001
#define ID_EXIT 1002
#define ID_STARTUP 1003

#define ICON_ACTIVE_ID 1
#define ICON_PAUSED_ID 2

static const wchar_t *CLASS_NAME = L"VolumeKeysTrayWindow_v1";
static const wchar_t *RUN_KEY = L"Software\\Microsoft\\Windows\\CurrentVersion\\Run";
static const wchar_t *RUN_VALUE = L"VolumeKeys";
static const wchar_t *NIS_KEY = L"Control Panel\\NotifyIconSettings";

/* ------------------------------------------------------------ globals */
static HWND g_hwnd = NULL;
static HHOOK g_hook = NULL;
static HICON g_icon_active = NULL;
static HICON g_icon_paused = NULL;
static UINT g_taskbar_created = 0;
static BOOL g_paused = FALSE;
static int g_promote_attempts = 0;

/* ------------------------------------------------------------ tray icon */
static const wchar_t *TipText(void)
{
    return g_paused ? L"Volume keys (numpad + / -): PAUSED - right-click for menu"
                    : L"Volume keys (numpad + / -): ON - right-click for menu";
}

static void FillNotifyIconData(NOTIFYICONDATAW *nid, UINT flags)
{
    ZeroMemory(nid, sizeof(*nid));
    nid->cbSize = sizeof(*nid);
    nid->hWnd = g_hwnd;
    nid->uID = TRAY_ICON_ID;
    nid->uFlags = flags;
    nid->uCallbackMessage = WM_TRAYICON;
    nid->hIcon = g_paused ? g_icon_paused : g_icon_active;
    StringCchCopyW(nid->szTip, ARRAYSIZE(nid->szTip), TipText());
}

static BOOL AddTrayIcon(void)
{
    NOTIFYICONDATAW nid;
    FillNotifyIconData(&nid, NIF_MESSAGE | NIF_ICON | NIF_TIP);
    return Shell_NotifyIconW(NIM_ADD, &nid);
}

static void ModifyTrayIcon(void)
{
    NOTIFYICONDATAW nid;
    FillNotifyIconData(&nid, NIF_ICON | NIF_TIP);
    Shell_NotifyIconW(NIM_MODIFY, &nid);
}

static void DeleteTrayIcon(void)
{
    NOTIFYICONDATAW nid;
    ZeroMemory(&nid, sizeof(nid));
    nid.cbSize = sizeof(nid);
    nid.hWnd = g_hwnd;
    nid.uID = TRAY_ICON_ID;
    Shell_NotifyIconW(NIM_DELETE, &nid);
}

static HICON LoadTrayIcon(int resource_id, const wchar_t *file_name)
{
    HINSTANCE inst = (HINSTANCE)GetModuleHandleW(NULL);
    HICON icon = LoadIconW(inst, MAKEINTRESOURCEW(resource_id));
    if (icon) return icon;
    /* Fallback: .ico file next to the exe. */
    wchar_t path[MAX_PATH];
    DWORD len = GetModuleFileNameW(NULL, path, MAX_PATH);
    if (len == 0 || len >= MAX_PATH) return LoadIconW(NULL, MAKEINTRESOURCEW(32512));
    wchar_t *slash = wcsrchr(path, L'\\');
    if (!slash) return LoadIconW(NULL, MAKEINTRESOURCEW(32512));
    StringCchCopyW(slash + 1, MAX_PATH - (slash + 1 - path), file_name);
    int cx = GetSystemMetrics(SM_CXSMICON);
    int cy = GetSystemMetrics(SM_CYSMICON);
    icon = (HICON)LoadImageW(NULL, path, IMAGE_ICON, cx, cy, LR_LOADFROMFILE);
    return icon ? icon : LoadIconW(NULL, MAKEINTRESOURCEW(32512));
}

/* ------------------------------------------------- start-on-startup (Run) */
static BOOL IsAutostartEnabled(void)
{
    HKEY key;
    if (RegOpenKeyExW(HKEY_CURRENT_USER, RUN_KEY, 0, KEY_QUERY_VALUE, &key) != ERROR_SUCCESS)
        return FALSE;
    wchar_t buf[MAX_PATH];
    DWORD size = sizeof(buf);
    DWORD type = 0;
    LSTATUS st = RegQueryValueExW(key, RUN_VALUE, NULL, &type, (BYTE *)buf, &size);
    RegCloseKey(key);
    return st == ERROR_SUCCESS;
}

static void SetAutostart(BOOL enabled)
{
    HKEY key;
    if (RegOpenKeyExW(HKEY_CURRENT_USER, RUN_KEY, 0,
                      KEY_READ | KEY_SET_VALUE, &key) != ERROR_SUCCESS)
        return;
    if (enabled) {
        wchar_t exe[MAX_PATH];
        wchar_t cmd[MAX_PATH + 4];
        GetModuleFileNameW(NULL, exe, MAX_PATH);
        StringCchPrintfW(cmd, ARRAYSIZE(cmd), L"\"%s\"", exe);
        RegSetValueExW(key, RUN_VALUE, 0, REG_SZ, (const BYTE *)cmd,
                       (DWORD)((wcslen(cmd) + 1) * sizeof(wchar_t)));
    } else {
        RegDeleteValueW(key, RUN_VALUE);
    }
    RegCloseKey(key);
}

static void ToggleAutostart(void)
{
    BOOL enabled = !IsAutostartEnabled();
    SetAutostart(enabled);
    if (IsAutostartEnabled() != enabled) {
        MessageBoxW(NULL, L"Could not update the startup setting.",
                    L"Volume Keys", MB_OK | MB_ICONERROR);
    }
}

/* ------------------------------------------- tray icon promotion (Win11)
 * Windows 11 hides new tray icons in the overflow flyout unless the
 * per-icon entry at HKCU\Control Panel\NotifyIconSettings\<id> has
 * IsPromoted=1. Explorer creates our entry on NIM_ADD (matched by
 * ExecutablePath/tooltip/UID) with IsPromoted unset; we set it to 1,
 * but respect an explicit 0 (user hid us in Settings on purpose). */
static BOOL QueryStringValue(HKEY key, const wchar_t *name, wchar_t *buf, DWORD cch)
{
    DWORD type = 0, size = cch * sizeof(wchar_t);
    if (RegQueryValueExW(key, name, NULL, &type, (BYTE *)buf, &size) != ERROR_SUCCESS)
        return FALSE;
    if (type != REG_SZ) return FALSE;
    buf[cch - 1] = L'\0';
    return TRUE;
}

static BOOL TryPromoteTrayIcon(void)
{
    wchar_t module_path[MAX_PATH];
    GetModuleFileNameW(NULL, module_path, MAX_PATH);

    HKEY root;
    if (RegOpenKeyExW(HKEY_CURRENT_USER, NIS_KEY, 0,
                      KEY_READ | KEY_SET_VALUE, &root) != ERROR_SUCCESS)
        return TRUE; /* key absent (older Windows): nothing to do */

    BOOL done = FALSE;
    DWORD index = 0;
    wchar_t sub_name[256];
    for (;;) {
        DWORD name_len = ARRAYSIZE(sub_name);
        if (RegEnumKeyExW(root, index++, sub_name, &name_len, NULL, NULL, NULL, NULL)
                != ERROR_SUCCESS)
            break;
        HKEY sub;
        if (RegOpenKeyExW(root, sub_name, 0, KEY_READ | KEY_SET_VALUE, &sub) != ERROR_SUCCESS)
            continue;

        wchar_t exe_path[MAX_PATH], tooltip[256];
        BOOL has_exe = QueryStringValue(sub, L"ExecutablePath", exe_path, MAX_PATH);
        BOOL has_tip = QueryStringValue(sub, L"InitialTooltip", tooltip, 256);
        DWORD uid = 0, uid_size = sizeof(uid), uid_type = 0;
        BOOL has_uid = RegQueryValueExW(sub, L"UID", NULL, &uid_type,
                                        (BYTE *)&uid, &uid_size) == ERROR_SUCCESS
                       && uid_type == REG_DWORD;

        BOOL ours_by_tooltip = has_tip && wcsncmp(tooltip, L"Volume keys", 11) == 0;
        BOOL ours_by_exe = has_exe && has_uid && uid == TRAY_ICON_ID
                           && _wcsicmp(exe_path, module_path) == 0;
        /* Prefer an exact exe-path match. A tooltip-only match counts
         * only when Explorer has not filled in ExecutablePath yet;
         * stale entries from a previous host exe (same tooltip,
         * different path) must be skipped, not treated as done. */
        BOOL ours = ours_by_exe || (ours_by_tooltip && !has_exe);
        if (ours) {
            DWORD promoted = 0, p_size = sizeof(promoted), p_type = 0;
            LSTATUS st = RegQueryValueExW(sub, L"IsPromoted", NULL, &p_type,
                                          (BYTE *)&promoted, &p_size);
            if (st != ERROR_SUCCESS) {
                DWORD one = 1;
                RegSetValueExW(sub, L"IsPromoted", 0, REG_DWORD,
                               (const BYTE *)&one, sizeof(one));
                ModifyTrayIcon(); /* nudge Explorer to re-read visibility */
            }
            /* present (1 = shown, or 0 = user hid us): either way, done */
            done = TRUE;
            RegCloseKey(sub);
            break;
        }
        RegCloseKey(sub);
    }
    RegCloseKey(root);
    return done;
}

/* ------------------------------------------------------------ menu */
static void SetPaused(BOOL paused)
{
    g_paused = paused;
    ModifyTrayIcon();
}

static void ShowContextMenu(HWND hwnd)
{
    HMENU menu = CreatePopupMenu();
    if (!menu) return;

    AppendMenuW(menu, MF_STRING | MF_DISABLED, 0,
                g_paused ? L"Volume keys: PAUSED" : L"Volume keys: ACTIVE");
    AppendMenuW(menu, MF_SEPARATOR, 0, NULL);
    AppendMenuW(menu, MF_STRING, ID_TOGGLE_PAUSE,
                g_paused ? L"Resume (numpad + / -)" : L"Pause (numpad + / -)");
    AppendMenuW(menu, MF_STRING | (IsAutostartEnabled() ? MF_CHECKED : 0),
                ID_STARTUP, L"Start on startup");
    AppendMenuW(menu, MF_SEPARATOR, 0, NULL);
    AppendMenuW(menu, MF_STRING, ID_EXIT, L"Exit");

    POINT pt;
    GetCursorPos(&pt);
    SetForegroundWindow(hwnd); /* required for correct dismissal */
    UINT cmd = TrackPopupMenuEx(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON,
                                pt.x, pt.y, hwnd, NULL);
    PostMessageW(hwnd, WM_NULL, 0, 0);
    DestroyMenu(menu);

    if (cmd == ID_TOGGLE_PAUSE) SetPaused(!g_paused);
    else if (cmd == ID_STARTUP) ToggleAutostart();
    else if (cmd == ID_EXIT) DestroyWindow(hwnd);
}

/* ------------------------------------------------------------ window */
static LRESULT CALLBACK WindowProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam)
{
    if (msg == WM_TRAYICON) {
        UINT mouse_msg = (UINT)(lParam & 0xFFFF);
        if (mouse_msg == WM_RBUTTONUP || mouse_msg == WM_CONTEXTMENU)
            ShowContextMenu(hwnd);
        else if (mouse_msg == WM_LBUTTONDBLCLK)
            SetPaused(!g_paused);
        return 0;
    }
    if (g_taskbar_created != 0 && msg == g_taskbar_created) {
        AddTrayIcon(); /* Explorer restarted: re-add our icon */
        return 0;
    }
    if (msg == WM_COMMAND) {
        UINT cmd = (UINT)(wParam & 0xFFFF);
        if (cmd == ID_TOGGLE_PAUSE) SetPaused(!g_paused);
        else if (cmd == ID_STARTUP) ToggleAutostart();
        else if (cmd == ID_EXIT) DestroyWindow(hwnd);
        return 0;
    }
    if (msg == WM_TIMER && wParam == TIMER_PROMOTE) {
        if (TryPromoteTrayIcon() || ++g_promote_attempts > 60)
            KillTimer(hwnd, TIMER_PROMOTE);
        return 0;
    }
    if (msg == WM_CLOSE) {
        DestroyWindow(hwnd);
        return 0;
    }
    if (msg == WM_DESTROY) {
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wParam, lParam);
}

/* ------------------------------------------------------------ keyboard hook */
static void SendMediaKey(WORD vk)
{
    INPUT in[2];
    ZeroMemory(in, sizeof(in));
    in[0].type = INPUT_KEYBOARD;
    in[0].ki.wVk = vk;
    in[1].type = INPUT_KEYBOARD;
    in[1].ki.wVk = vk;
    in[1].ki.dwFlags = KEYEVENTF_KEYUP;
    SendInput(2, in, sizeof(INPUT));
}

static LRESULT CALLBACK LowLevelKeyboardProc(int nCode, WPARAM wParam, LPARAM lParam)
{
    if (nCode >= 0 && !g_paused &&
        (wParam == WM_KEYDOWN || wParam == WM_SYSKEYDOWN ||
         wParam == WM_KEYUP || wParam == WM_SYSKEYUP)) {
        const KBDLLHOOKSTRUCT *kb = (const KBDLLHOOKSTRUCT *)lParam;
        WORD target = 0;
        /* Numpad only: VK_OEM_PLUS/VK_OEM_MINUS (main keyboard) pass through. */
        if (kb->vkCode == VK_ADD)
            target = VK_VOLUME_UP;
        else if (kb->vkCode == VK_SUBTRACT)
            target = VK_VOLUME_DOWN;
        if (target) {
            if (wParam == WM_KEYDOWN || wParam == WM_SYSKEYDOWN)
                SendMediaKey(target);
            return 1; /* swallow: don't let numpad '+'/'-' reach the focused app */
        }
    }
    return CallNextHookEx(g_hook, nCode, wParam, lParam);
}

/* ------------------------------------------------------------ entry point */
int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR cmd_line, int show)
{
    (void)prev; (void)cmd_line; (void)show;

    HANDLE mutex = CreateMutexW(NULL, FALSE, L"Local\\VolumePlusMinusKeys_SingleInstance_v1");
    if (!mutex) return 1;
    if (GetLastError() == ERROR_ALREADY_EXISTS) return 0;

    g_taskbar_created = RegisterWindowMessageW(L"TaskbarCreated");

    WNDCLASSW wc;
    ZeroMemory(&wc, sizeof(wc));
    wc.lpfnWndProc = WindowProc;
    wc.hInstance = inst;
    wc.lpszClassName = CLASS_NAME;
    if (!RegisterClassW(&wc) && GetLastError() != ERROR_CLASS_ALREADY_EXISTS) {
        MessageBoxW(NULL, L"Could not register the tray window class.",
                    L"Volume Keys", MB_OK | MB_ICONERROR);
        return 1;
    }
    /* WS_POPUP and never shown: a purely hidden window owning the tray icon. */
    g_hwnd = CreateWindowExW(0, CLASS_NAME, L"Volume Keys", WS_POPUP,
                             0, 0, 0, 0, NULL, NULL, inst, NULL);
    if (!g_hwnd) {
        MessageBoxW(NULL, L"Could not create the tray window.",
                    L"Volume Keys", MB_OK | MB_ICONERROR);
        return 1;
    }

    g_icon_active = LoadTrayIcon(ICON_ACTIVE_ID, L"volume_keys.ico");
    g_icon_paused = LoadTrayIcon(ICON_PAUSED_ID, L"volume_keys_paused.ico");

    if (!AddTrayIcon()) {
        MessageBoxW(NULL, L"Could not add the tray icon.",
                    L"Volume Keys", MB_OK | MB_ICONERROR);
        DestroyWindow(g_hwnd);
        return 1;
    }
    SetTimer(g_hwnd, TIMER_PROMOTE, 250, NULL);

    g_hook = SetWindowsHookExW(WH_KEYBOARD_LL, LowLevelKeyboardProc, inst, 0);
    if (!g_hook) {
        MessageBoxW(NULL, L"Could not install the keyboard hook.",
                    L"Volume Keys", MB_OK | MB_ICONERROR);
        DeleteTrayIcon();
        DestroyWindow(g_hwnd);
        return 1;
    }

    MSG msg;
    while (GetMessageW(&msg, NULL, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }

    UnhookWindowsHookEx(g_hook);
    DeleteTrayIcon();
    if (g_hwnd && IsWindow(g_hwnd)) DestroyWindow(g_hwnd);
    CloseHandle(mutex);
    return 0;
}
