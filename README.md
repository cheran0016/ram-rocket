# RAM Rocket

A one-click PC speed-up app for Windows. Press the icon, the rocket lifts off, and RAM Rocket frees memory behind the scenes — plus a tidy dark panel for deep cleaning, startup control, and disk space.

Built with Python and tkinter. No accounts, no network calls, no telemetry.

![Rocket launch bay](docs/rocket-bay.png)

## Features

- **One-click launch** — double-click the desktop icon: a borderless launch bay with a rocket, flickering flame, smoke and streaking stars. Memory is released while the rocket climbs, "Freed X MB · 28% used" appears at the top, and the panel settles in.
- **Boost Now** — flushes the Windows standby cache and asks idle background programs to hand back RAM they aren't using. Nothing is closed or killed.
- **Deep Clean** — boost + DNS cache flush + temp folder cleanup in one run.
- **Game Mode** — finds the busiest program, raises it to High priority, and boosts.
- **Memory tab** — top 10 programs by RAM right now, with bars, plus one-click Trim idle.
- **Clean tab** — disk cleanup with a scan first: temp files (older than 24h), browser caches, Windows Update leftovers, thumbnail cache, Recycle Bin, Windows.old, and Downloads shown view-only. Tick what you want and confirm — locked files are skipped, nothing is forced.
- **Startup tab** — every program that starts with Windows, with an on/off switch per row (the same switch Task Manager uses).
- **Space tab** — scans the biggest folders on C: and in your user folder; also lists known junk apps with an Uninstall button that opens their own uninstaller.
- **Living panel** — live RAM usage bar, CPU/RAM readout with a small history graph, numbers counting up on the result, hover and press feedback on every button, and a sliding underline on the tabs.
- **Settings** — three themes (Mint, Amber, Ice), takeoff sound, close-to-tray, start with Windows, auto-boost every N minutes.
- **Tray icon** — click to reopen; right-click for Boost now, Deep clean, Quit.

## Download & run

1. Download `RAM-Rocket.exe` from the [latest release](../../releases/latest) (or from `dist/` in this repo).
2. Double-click it. That's it.

Run it **as administrator** (right-click → Run as administrator) for the full effect: standby cache flush, DNS flush, Windows Update leftovers, Windows.old, and All-users startup switches. Without admin the panel says "Limited mode" and everything else still works.

## What each action really does

| Action | Effect |
|---|---|
| Boost | `NtSetSystemInformation(MemoryPurgeStandbyList)` for the standby cache (admin), then `EmptyWorkingSet` on idle background programs. Skips kernel/system processes and dwm. |
| Deep Clean | Boost + `ipconfig /flushdns` (admin) + delete unlocked temp files older than 24h. |
| Game Mode | raises the highest-CPU program to High priority, then boosts; click again to restore Normal. |
| Clean tab | scans category sizes, deletes only what you tick after you confirm. Recycle Bin via `SHEmptyRecycleBinW`. |
| Startup tab | writes the same `StartupApproved` registry values Task Manager writes — entries stay installed, just don't launch at boot. |
| Space tab | folder size scan with a time budget; sizes marked `+` are lower bounds. |

## Safety

- Nothing is ever killed or closed.
- Only unlocked temp/cache files are deleted, and only after the confirmation dialog.
- Boost skips system processes, the desktop compositor, and itself.
- Settings are stored in `%APPDATA%\RAMRocket\settings.json`.

## Build from source

```
pip install psutil pystray pillow pyinstaller
python make_icon.py
python -m PyInstaller --onefile --windowed --name "RAM-Rocket" --icon rocket.ico --paths . --hidden-import pystray._win32 booster_app.py
```

Run from source: `python booster_app.py` (or `python booster_app.py --tray` to start hidden in the tray).

## Project layout

```
booster_app.py    window, rocket animation, tabs, settings, tray, sound
booster_core.py   engine: memory trim, temp/disk cleanup, startup entries,
                  folder sizes, game mode, junk apps
make_icon.py      draws rocket.ico
rocket.ico        app icon
dist/RAM-Rocket.exe   prebuilt single-file app
```

## License

MIT — see [LICENSE](LICENSE).
