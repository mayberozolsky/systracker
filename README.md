<div align="center">

# systracker

**A lightweight, native-feeling Windows 11 system monitor with live hardware temperatures, per-process GPU tracking, and Task Manager-style app grouping.**

![Platform](https://img.shields.io/badge/platform-Windows%2010%20%2F%2011%20(64--bit)-0078D4?style=flat-square)
![Python](https://img.shields.io/badge/python-3.12%2B-3776AB?style=flat-square)
![License](https://img.shields.io/badge/license-MIT-4cc2ff?style=flat-square)
![Footprint](https://img.shields.io/badge/footprint-~16%20MB%20RAM%20%7C%20~0.2%25%20CPU-6ccb5f?style=flat-square)

<br />

<img src="assets/screenshot.png" alt="systracker Windows 11 UI" width="880" />

</div>

---

## Why systracker?

Windows Task Manager hides CPU/GPU temperatures, while full hardware suites like NZXT CAM can eat 150–400 MB of RAM. **systracker** gives you a single, fast, distraction-free dark window that shows what is using your PC, how much it uses, how long it has been running, and how hot your hardware is — at **~0.2% total CPU** and **~16 MB active RAM**.

## Features

- **Live Performance Cards & 60s Graphs:** Real-time CPU %, Memory (in use / available), GPU % + VRAM, Disk read/write (MB/s), and Network receive/send (Mbps).
- **Hardware Temperatures Built-In:** Reads CPU (`Tctl/Tdie` / `Package`) and GPU (`Core` + `Hot Spot`) temperatures using bundled `LibreHardwareMonitorLib` — works out of the box on AMD, NVIDIA, and Intel GPUs.
- **Task Manager-Style Process Grouping:** Multi-process apps like `firefox.exe (14)` or `Spotify.exe (7)` roll up into a single row with combined CPU, RAM, and GPU totals. **Double-click any grouped app** to expand and inspect individual PIDs.
- **Instant Search & Sorting:** Press `Ctrl+F` (or click the search bar) to filter by app name or PID. Sort by **CPU**, **Memory**, or **GPU** via the toolbar buttons or column headers; the top 3 heaviest apps are highlighted with Task Manager-style amber shading.
- **Right-Click Actions:** End task (single PID or whole group), open file location in Explorer, expand/collapse groups, or copy name/PID.
- **Zero-Dependency System Tray:** Hide the window to the Windows system tray and hover the tray icon anytime for a live `CPU | RAM | GPU | Temp` summary.
- **Bonus Terminal UI:** Prefer the console? Run `systracker.py` (or `systracker.bat`) for a Rich-powered `htop`-style terminal view.

---

## Quick Start (For Testers — No Python Required)

1. Go to the **[Releases](../../releases)** page and download **`systracker.exe`**.
2. Double-click `systracker.exe` to launch.
   - *Windows SmartScreen note:* Because this beta build is unsigned, Windows may show *"Windows protected your PC"*. Click **More info → Run anyway**.
   - *Admin prompt (UAC):* Click **Yes** if you want CPU temperature readings. Clicking **No** still launches the app normally (GPU temps, VRAM, CPU/RAM/GPU usage, and processes all work without admin).
3. *(Optional, for CPU temperature on modern AMD/Intel CPUs)* Install the open-source **PawnIO** kernel helper once:
   ```powershell
   winget install -e --id namazso.PawnIO
   ```
   *(GPU temperatures and VRAM work without PawnIO.)*

---

## Run from Source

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
  *(Pass `--no-elevate` to skip the admin prompt.)*
- **Launch Terminal UI:**
  ```powershell
  .\.venv\Scripts\python.exe systracker.py
  ```
  *(Keys: `c` CPU, `m` RAM, `g` GPU, `q` quit.)*

### Build Standalone `.exe`

```powershell
.\.venv\Scripts\pip install pyinstaller
.\.venv\Scripts\pyinstaller.exe --noconfirm --clean --onefile --windowed --name systracker `
  --icon "assets\systracker.ico" `
  --add-data "libs;libs" `
  --add-data "assets\systracker.ico;assets" `
  --collect-data sv_ttk `
  --collect-all pythonnet `
  --collect-all clr_loader `
  --exclude-module rich `
  systracker_gui.pyw
```

Output is created at `dist\systracker.exe`.

---

## Performance & Footprint

Measured on Windows 11 (Ryzen 5 5600, 32 GB RAM, RX 7800 XT) with ~240 running processes:

| App | Typical Active RAM | Notes |
| --- | --- | --- |
| **Process Explorer** | 15 – 40 MB | Native C++, no temps or graphs |
| **Windows Task Manager** | 20 – 60 MB | Native OS app, no CPU/GPU temps |
| **HWiNFO64** | 30 – 70 MB | Native C++, sensors only (no process list) |
| **NZXT CAM** | 150 – 400+ MB | Electron / Chromium UI |
| **systracker (GUI)** | **~16 MB working set** *(~56 MB private commit)* | **~0.2% total CPU**, includes live graphs, process list, & hardware temps |

**How it stays fast:**
- Process enumeration uses a single 64-bit `NtQuerySystemInformation(SystemProcessInformation)` syscall (~1.5 ms for ~240 processes vs ~175 ms with per-process handle iteration).
- `LibreHardwareMonitorLib` sensor references and PDH GPU engine regex matches are cached once at startup.
- Treeview rows and Canvas graphs update in-place without widget churn, and cold startup pages are trimmed once after initialization (`EmptyWorkingSet`).

---

## License

Licensed under the [MIT License](LICENSE). See [libs/THIRD_PARTY_NOTICES.md](libs/THIRD_PARTY_NOTICES.md) for third-party library licenses.
