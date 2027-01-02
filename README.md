<p align="center">
  <img src="docs/logo.png" alt="systracker" width="76" height="76" />
</p>

<h1 align="center">systracker</h1>

<p align="center">
  A quiet, fast Windows 11 system monitor with real temps and customizable taskbar meters.<br/>
  <a href="https://mayberozolsky.github.io/systracker/">Project Page</a> ·
  <a href="https://github.com/mayberozolsky/systracker/releases/latest">Download Latest</a> ·
  <a href="CHANGELOG.md">Changelog</a>
</p>

<p align="center">
  <a href="https://github.com/mayberozolsky/systracker/releases/latest"><img src="https://img.shields.io/github/v/release/mayberozolsky/systracker?style=flat-square&color=4cc2ff" alt="Latest Release" /></a>
  <img src="https://img.shields.io/badge/windows-10%20%2F%2011%20x64-27272a?style=flat-square" alt="Windows 10/11 x64" />
  <img src="https://img.shields.io/badge/license-MIT-27272a?style=flat-square" alt="MIT License" />
</p>

---

Task Manager still won't show you your CPU temperature (or your GPU hotspot), and keeping a 350 MB gaming suite running in the background just to see why your fans spun up feels ridiculous.

I built **systracker** to be the monitor I actually want open all day: one clean dark Windows 11 window that tells you what's chewing through your CPU, RAM, and GPU, how long it's been running, and how hot your hardware is — plus crisp little color-coded numbers right in your taskbar tray — while sitting at roughly **16 MB of RAM** and **0.25% CPU**.

## Screenshots

![systracker main window](docs/screenshot.png)

<details>
<summary>More screenshots (Settings, RGB tray picker &amp; Corner Mini Widget)</summary>
<br/>

![Settings and multi-icon RGB picker](docs/settings.png)

![Corner Mini Widget](docs/widget.png)

</details>

## What it does

- **Shows real temps alongside processes:** CPU core/package temps plus GPU Core, Hotspot, and Memory temps (via bundled `LibreHardwareMonitorLib`) right above the live process list. No extra installs needed for AMD, NVIDIA, or Intel GPUs.
- **Puts your favorite numbers in the taskbar:** pick any mix of **CPU °C**, **CPU %**, **RAM %**, **GPU °C**, **Hotspot °C**, and **GPU %** to live side-by-side next to your Windows clock in a sharp 16×16 pixel font. Every metric gets its own color so you can tell them apart at a glance — click any color square in **⚙ Settings** to pick your own RGB color.
- **Groups noisy apps like Task Manager:** instead of 16 separate Firefox rows taking over the table, apps roll up into one row with combined CPU, RAM, and GPU totals. Double-click any grouped app to expand and see the individual PIDs.
- **Optional corner mini bar:** click **Mini widget** for a tiny always-on-top pill docked above your taskbar clock (`CPU 6% | RAM 35% | GPU 3% 32°/57°`). Drag it wherever you like, click the corner arrow (or double-click) to pop the main window open or tuck it back away.
- **Built for daily use:** `Ctrl+F` instant search, `Space` to freeze the list when you're trying to click a moving target, right-click to **End task** or **Open file location**, configurable refresh rate (`0.5 s` / `1 s` / `2 s`), and Windows auto-start (normal or minimized to tray, using an elevated Scheduled Task when run as admin so you don't get nagged by UAC on boot).
- **Updates itself cleanly:** quietly checks GitHub Releases on startup, verifies `SHA256SUMS.txt` before touching anything, and asks before updating. No telemetry, no accounts, no bloat.
- **Bonus terminal version:** if you like living in a console, `systracker.py` (or `systracker.bat`) gives you a Rich-powered `htop`-style terminal view using the exact same collectors.

## Getting started

1. Grab the latest release from [Releases](https://github.com/mayberozolsky/systracker/releases/latest):
   - **`systracker-v1.3.1-setup.exe`** for a normal Windows install (Start Menu, optional Desktop shortcut & auto-start minimized, clean uninstaller).
   - **`systracker-v1.3.1-portable-win64.zip`** if you just want a plain folder you can unzip and run anywhere.
   - **`SHA256SUMS.txt`** if you want to verify the download hashes.
2. Open **systracker**.
   - *SmartScreen note:* because this is an unsigned indie build, Windows may show *"Windows protected your PC"* — click **More info → Run anyway** (or build it yourself below).
   - *Admin prompt:* click **Yes** if you want CPU temps. Saying **No** still works fine — GPU Core/Hotspot/Memory temps, VRAM, usage graphs, and processes all work without admin.
3. *(Optional, for CPU temperature on modern AMD/Intel CPUs)* If CPU temp shows `—` even as admin, install the open-source **PawnIO** driver once:
   ```powershell
   winget install -e --id namazso.PawnIO
   ```
4. Hit **⚙** in the top-right to pick which taskbar meters you want, customize their RGB colors, and turn on **Start with Windows → Minimized** if you want to set it and forget it.

## How light is it, actually?

Measured on Windows 11 (Ryzen 5 5600, 32 GB RAM, RX 7800 XT) with ~220–240 running processes:

| App | Typical Active RAM | Trade-off |
| --- | --- | --- |
| **Process Explorer** | 15 – 40 MB | Native C++, no temps or graphs |
| **Windows Task Manager** | 20 – 60 MB | Built-in, no CPU or GPU hotspot temps |
| **HWiNFO64** | 30 – 70 MB | Great sensors, no process list |
| **NZXT CAM** | 150 – 400+ MB | Full Chromium/Electron UI |
| **systracker** | **~16 MB** *(~12.6 MB minimized)* | **~0.25% CPU** — graphs, grouped processes, temps & multi-icon tray |

It stays fast by pulling all ~230 processes in a single 64-bit `NtQuerySystemInformation` syscall (~1.5 ms instead of ~175 ms of per-process handles), caching sensor references once at startup, updating the table and graphs in-place, drawing the tray icons with pure Win32 `ctypes` (no Pillow/pystray), and trimming cold startup pages once after boot.

## Running or building from source

Needs Windows 10/11 (64-bit) and **Python 3.12+**. Grab [Inno Setup 6](https://jrsoftware.org/isinfo.php) if you want to build the Windows installer too.

```powershell
git clone https://github.com/mayberozolsky/systracker.git
cd systracker
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt

# Run the desktop window (add --minimized or --no-elevate if you want)
.\.venv\Scripts\pythonw.exe systracker_gui.pyw

# Or run the terminal UI
.\.venv\Scripts\python.exe systracker.py
```

To reproduce the exact GitHub Release packages (`dist\systracker-v1.3.1-setup.exe`, `dist\systracker-v1.3.1-portable-win64.zip`, and `dist\SHA256SUMS.txt`):

```powershell
.\.venv\Scripts\pip install pyinstaller
winget install -e --id JRSoftware.InnoSetup
.\build_release.ps1 -Version 1.3.1
```

## Code layout

- `systracker_gui.pyw`: Windows 11 dark UI (`sv-ttk`), 60s live graphs, grouped process table, corner mini widget, dark Fluent settings popover, and update dialog
- `systracker.py`: single-syscall `NtQuerySystemInformation` process collector, `LibreHardwareMonitorLib` sensor wrapper, PDH per-process GPU counter, and Rich terminal UI
- `tray.py`: zero-dependency Win32 `ctypes` multi-icon taskbar manager and pixel-exact 16×16 bold digit renderer
- `settings.py`: `%APPDATA%\systracker\config.json` persistence and Windows auto-start (Task Scheduler + Registry)
- `updater.py`: GitHub Release checker, `SHA256SUMS.txt` verifier, and Setup / Portable / Source self-updater
- `build_release.ps1` & `installer.iss`: reproducible PyInstaller `--onedir` + Inno Setup 6 release scripts
- `docs/index.html`: GitHub Pages site

## Credits & License

Temperature readings use [LibreHardwareMonitorLib](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor) (MPL-2.0) and UI theming uses [Sun Valley ttk (`sv-ttk`)](https://github.com/rdbende/Sun-Valley-ttk-theme) (MIT). Full third-party notices are in [libs/THIRD_PARTY_NOTICES.md](libs/THIRD_PARTY_NOTICES.md).

Licensed under [MIT](LICENSE).
