<div align="center">

# systracker

**A lightweight, native-feeling Windows 11 system monitor with live hardware temperatures, Core Temp-style taskbar badge, corner mini widget, per-process GPU tracking, and Task Manager-style app grouping.**

![Platform](https://img.shields.io/badge/platform-Windows%2010%20%2F%2011%20(64--bit)-0078D4?style=flat-square)
![Python](https://img.shields.io/badge/python-3.12%2B-3776AB?style=flat-square)
![License](https://img.shields.io/badge/license-MIT-4cc2ff?style=flat-square)
![Footprint](https://img.shields.io/badge/footprint-~18%20MB%20RAM%20%7C%20~0.25%25%20CPU-6ccb5f?style=flat-square)

<br />

<img src="assets/screenshot.png" alt="systracker Windows 11 UI" width="880" />

<br />

*Optional bottom-right Corner Mini Widget:*

<img src="assets/widget.png" alt="systracker Corner Mini Widget" width="330" />

</div>

---

## Why systracker?

Windows Task Manager hides CPU/GPU temperatures, while full hardware suites like NZXT CAM eat 150–400 MB of RAM. **systracker** gives you a single, fast, distraction-free Windows 11 window — plus a Core Temp-style live taskbar temperature icon and optional corner mini bar — at **~0.25% total CPU** and **~18 MB active RAM**.

## Features

- **Core Temp-Style Live Taskbar Badge:** Renders live color-coded digits (e.g., `52°`, `32°`, `57°`, `14%`) directly in the Windows bottom-right taskbar notification area. Right-click the tray icon to switch between **Auto Temp (CPU/GPU)**, **CPU Temp**, **GPU Core Temp**, **GPU Hotspot Temp**, **CPU %**, **RAM %**, or **App Icon Only**, or hover anytime for full live stats.
- **Bottom-Right Corner Mini Widget:** Click **Mini widget** (or toggle it from the tray menu) for a sleek always-on-top dark pill docked right above your taskbar clock showing live `CPU % Temp | RAM % | GPU % Core/Hotspot`. Click `↗`/`↙` (or double-click) to toggle the main window open/closed, drag it anywhere (position is saved), or right-click to reset/close.
- **Live Performance Cards & 60s Graphs:** Real-time CPU % (with Core/Max temps), Memory (in use / available), GPU % (with Core, Hotspot & Memory temps + VRAM), Disk read/write (MB/s), and Network receive/send (Mbps).
- **Auto-Start & Quality-of-Life Settings (`⚙`):** Configure **Start with Windows** (*Off*, *Normal Window*, or *Minimized to Tray* — uses an elevated Scheduled Task automatically when run as admin so there's no UAC prompt on login), adjust refresh rate (`0.5 s` / `1.0 s` / `2.0 s`), toggle *Close (X) minimizes to tray* or *Always on top*, press `Space` to pause/resume live updates, and keep a single running instance cleanly. All preferences persist automatically in `%APPDATA%\systracker\config.json`.
- **Portable Hardware Temperatures:** Reads CPU (`Tctl/Tdie` / `Package`) and GPU (`Core` + `Hot Spot`) temperatures using bundled `LibreHardwareMonitorLib` — works out of the box on AMD, NVIDIA, and Intel GPUs.
- **Task Manager-Style Process Grouping:** Multi-process apps like `firefox.exe (15)` or `Spotify.exe (7)` roll up into one row with combined CPU, RAM, and GPU totals. **Double-click any grouped app** to expand and inspect individual PIDs.
- **Instant Search, Sorting & Actions:** Press `Ctrl+F` to filter by app name or PID. Sort by **CPU**, **Memory**, or **GPU**; top 3 heaviest apps are highlighted. Right-click any row to **End task**, **Open file location**, or **Copy name / PID**.
- **Bonus Terminal UI:** Prefer the console? Run `systracker.py` (or `systracker.bat`) for a Rich-powered `htop`-style terminal monitor.

---

## Download & Install (No Python Required)

Go to the **[Releases](../../releases)** page and choose whichever package you prefer:

| Package | Best For |
| --- | --- |
| **`systracker-v1.2.0-setup.exe`** | Standard Windows installer (Start Menu, optional Desktop shortcut & Start minimized with Windows, clean Add/Remove Programs uninstaller) |
| **`systracker-v1.2.0-portable-win64.zip`** | Portable zero-install folder — unzip anywhere and run `systracker.exe` (transparent directory layout, no self-extracting temp unpack) |
| **`SHA256SUMS.txt`** | Verify download integrity with `Get-FileHash <file> -Algorithm SHA256` |

### First-Run Notes
- **Admin prompt (UAC):** Click **Yes** if you want CPU temperature readings. Clicking **No** still launches the app normally (GPU temps, VRAM, CPU/RAM/GPU usage, and process grouping all work without admin).
- **CPU temperature on modern AMD/Intel CPUs:** If CPU temperature shows `—` even as admin, install the open-source **PawnIO** kernel helper once:
  ```powershell
  winget install -e --id namazso.PawnIO
  ```
  *(GPU temperatures and VRAM work without PawnIO.)*
- **Windows SmartScreen:** Because releases are unsigned open-source builds, Windows may show *"Windows protected your PC"*. Click **More info → Run anyway**, or build directly from source below.

---

## Run & Build From Source

Requires **Python 3.12+** on 64-bit Windows.

```powershell
git clone https://github.com/mayberozolsky/systracker.git
cd systracker
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

- **Launch GUI:**
  ```powershell
  .\.venv\Scripts\pythonw.exe systracker_gui.pyw
  ```
  *(Pass `--minimized` to start hidden in the tray, or `--no-elevate` to skip the admin prompt.)*
- **Launch Terminal UI:**
  ```powershell
  .\.venv\Scripts\python.exe systracker.py
  ```
  *(Keys: `c` CPU, `m` RAM, `g` GPU, `q` quit.)*

### Reproducible Release Build (Portable ZIP + Windows Setup)

The exact release packages on GitHub are produced by [`build_release.ps1`](build_release.ps1) and [`installer.iss`](installer.iss):

```powershell
.\.venv\Scripts\pip install pyinstaller
winget install -e --id JRSoftware.InnoSetup
.\build_release.ps1 -Version 1.2.0
```

Outputs `dist\systracker-v1.2.0-portable-win64.zip`, `dist\systracker-v1.2.0-setup.exe`, and `dist\SHA256SUMS.txt`.

---

## Performance & Footprint

Measured on Windows 11 (Ryzen 5 5600, 32 GB RAM, RX 7800 XT) with ~240 running processes:

| App | Typical Active RAM | Notes |
| --- | --- | --- |
| **Process Explorer** | 15 – 40 MB | Native C++, no temps or graphs |
| **Windows Task Manager** | 20 – 60 MB | Native OS app, no CPU/GPU temps |
| **HWiNFO64** | 30 – 70 MB | Native C++, sensors only (no process list) |
| **NZXT CAM** | 150 – 400+ MB | Electron / Chromium UI |
| **systracker (GUI)** | **~18 MB working set** *(~57 MB private commit)* | **~0.25% total CPU**, includes live graphs, grouped process list, taskbar badge, mini widget & hardware temps |

**How it stays fast:**
- Single-syscall 64-bit `NtQuerySystemInformation(SystemProcessInformation)` process snapshot (~1.5 ms vs ~175 ms with per-process handles).
- Cached `LibreHardwareMonitorLib` sensor handles and PDH GPU engine regex matches.
- Zero-dependency Win32 `ctypes` tray icon & live numeric HICON badge (no `Pillow` / `pystray`), in-place Treeview/Canvas updates, and one-time post-init working set trim (`EmptyWorkingSet`).

---

## License

Licensed under the [MIT License](LICENSE). See [libs/THIRD_PARTY_NOTICES.md](libs/THIRD_PARTY_NOTICES.md) for third-party library licenses.
