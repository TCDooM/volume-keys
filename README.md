<p align="center">
  <img src="docs/icon.png" alt="VolumeKeys tray icon" width="128">
</p>

# VolumeKeys

**Make the numpad `+` and `-` keys control your Windows volume.**

A minimal volume control for Windows, with a minimal memory footprint:
VolumeKeys is a single native tray app — one `VolumeKeys.exe` of
~100 KB that takes up about 1.6 MB of private memory while running.
No console window, no runtime to install (no Python, no .NET), and
just one process — no interpreter idling in the background behind it.

Pressing numpad `+` raises the volume, pressing numpad `-` lowers
it, via Windows' built-in Volume Up/Down media keys — complete with
the native volume OSD. The main-keyboard `+`/`=` and `-` keys are
not bound and type normally.

## Download & run

Grab `VolumeKeys.exe` from the
[latest release](https://github.com/TCDooM/volume-keys/releases/latest/download/VolumeKeys.exe)
and double-click it. A speaker icon appears in the system tray on the
taskbar (the app promotes itself out of the overflow `^` flyout).

No installer, nothing else to install.

## Tray icon controls

| Action | Effect |
|---|---|
| Right-click icon | Menu: status, **Pause/Resume**, **Start on startup** (checkable), **Exit** |
| Double-click icon | Toggle Pause / Resume |
| Hover icon | Tooltip showing ACTIVE/PAUSED state |

- **Pause** stops the remapping (icon turns grey with a red slash):
  numpad `+` / `-` type normally again.
- **Start on startup** (checked = on) registers the app in the standard
  per-user `HKCU\...\Run` key so it launches at every logon — no admin
  rights needed, and unticking removes it. The entry always stores the
  exe's current path, so move the exe and toggle it off/on to update it.
- **Exit** quits completely.

Running it twice is safe: a second copy detects the first and exits.

### About "built-in Windows hotkeys"

Windows has no built-in setting to assign arbitrary numpad `+`/`-`
keys to volume. Its Volume Up/Down *media-key* support is built in,
though, and that's what does the actual volume change here — this
app just translates numpad `+`/`-` into those built-in media keys
(`VK_VOLUME_UP` / `VK_VOLUME_DOWN`).

## Mapping

| Key | Effect |
|---|---|
| Numpad `+` (`VK_ADD`) | Volume up |
| Numpad `-` (`VK_SUBTRACT`) | Volume down |

Only the numpad keys are bound. The main-keyboard `+`/`=` and `-`
keys are never intercepted and type normally (including `=` and `_`).

While active, the numpad keys are always captured, so the focused app
never receives numpad `+` or `-`. Pause or Exit from the tray to type
them on the numpad.

## Build from source (native)

Requires [Zig](https://ziglang.org) (used only as a C compiler +
resource compiler; the resulting exe has no Zig/runtime dependency):

```powershell
python -m pip install ziglang

# compile icons + manifest into a resource object
python -m ziglang rc /:output-format coff /fovolume_keys_res.o volume_keys.rc

# build the app
python -m ziglang cc -target x86_64-windows-gnu -mwindows -municode `
  "-Wl,--subsystem,windows" -Os -s VolumeKeys.c volume_keys_res.o `
  -o VolumeKeys.exe -luser32 -lshell32 -ladvapi32 -lkernel32
```

Source layout:

- `VolumeKeys.c` — the shipped app: low-level keyboard hook
  (`WH_KEYBOARD_LL`) → media keys via `SendInput`; `Shell_NotifyIcon`
  tray icon; startup toggle via `HKCU\...\Run`; Windows 11 notification
  promotion (`IsPromoted`) so the icon shows on the taskbar.
- `volume_keys.rc` / `VolumeKeys.manifest` — embedded tray icons and
  the Per-Monitor-V2 DPI manifest.
- `volume_keys.py` — the original Python prototype of the same app,
  kept for reference/debugging (`python volume_keys.py --console`,
  `--dry-run`). The shipped exe is the native build above.

## License

MIT — see [LICENSE](LICENSE).
