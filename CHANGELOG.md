# Changelog

All notable changes to **systracker** are documented here.

## [v1.3.1] — 2027-01-02

### Added
- **Built-In Auto-Update Checker & Verified Self-Updater (`updater.py`):**
  - Silently checks GitHub Releases on startup (3 s delay, zero extra dependencies) and shows a dark Windows 11 **Update Available** prompt with release notes and **Update Now / Later / Skip version** buttons.
  - Verifies every download against the release's `SHA256SUMS.txt` (and restricts download URLs strictly to `https://github.com/mayberozolsky/systracker/releases/download/`) before applying.
  - Automatically adapts to your install type: **Setup** installs download and launch the new Inno Setup installer (`/CLOSEAPPLICATIONS /RESTARTAPPLICATIONS`), **Portable ZIP** installs safely extract and hot-swap in-place then restart automatically, and **Source** installs run `git pull --ff-only` or open the Release page.
  - Added **Check for updates on startup** toggle, manual **Check for updates** button, and version badge (`v1.3.1`) inside **⚙ Settings**, plus 4-second status toast feedback.

### Fixed
- Cleanly join the background collector thread on exit (`collector.join(timeout=1.5)`) to avoid `.NET` CLR teardown races on shutdown.

## [v1.3.0] — 2027-01-02

### Added
- **Multiple Simultaneous Taskbar Icons (HWiNFO / Core Temp style):** Pick any combination of **CPU °C**, **CPU %**, **RAM %**, **GPU °C**, **Hotspot °C**, and **GPU %** to show side-by-side in the Windows taskbar notification area (all managed cleanly on a single Win32 message thread with distinct `uID` handles and zero GDI handle leaks). Unchecking all falls back to the app icon.
- **Distinct Per-Metric Colors + Custom RGB Color Picker:** Each taskbar metric uses its own recognizable color by default instead of temperature-only coloring, and clicking any color square `■` in **⚙ Settings** opens the native Windows RGB Color Picker to customize it live (with one-click **Reset colors**).
- **High-Contrast Dark Fluent Settings Popover & Right-Click Menus:** Replaced native Windows `tk.Menu` popups (which rendered black system text on dark backgrounds on Windows 11) with custom dark Windows 11 Fluent popups (`SettingsPopup` and `DarkMenu`) with crisp white-on-dark contrast and one-click pills.

### Improved
- **Pixel-Exact 16×16 Bold Taskbar Digits:** Replaced the downscaled 32×32 bordered badge with a native-DPI 7×13 2px-stroke bold pixel font + subtle drop shadow so digits are razor-sharp at 100% Windows scaling (`16×16`) as well as high-DPI monitors, on both dark and light taskbars.
- **Clearer Temperature Naming:** Renamed `Hot` labels to `Hotspot` across the GPU card (`Core · Hotspot · Mem`), Settings popover (`Hotspot °C`), and tray hover tooltips.

## [v1.2.0] — 2027-01-02

### Added
- **Core, Hotspot & Memory Temperatures:** GPU card displays Core, Hotspot, and Memory temperatures; CPU card displays Core/Tdie and Max Core temp when available; Corner Mini Widget shows GPU Core/Hotspot (`3% 32°/57°`).
- **Auto-Start With Windows (`Off` / `Normal` / `Minimized to Tray`):** Configurable inside the app and tray menu. Automatically uses an elevated `ONLOGON` Windows Scheduled Task when running as admin (no UAC prompt at login, works on battery, no 72-hour limit), or `HKCU\...\Run` otherwise.
- **Persistent Settings & QOL:** Saves preferences in `%APPDATA%\systracker\config.json`, adds refresh rate switcher (`0.5 s` / `1.0 s` / `2.0 s`), *Close (`X`) minimizes to tray*, *Always on top*, `Space` to pause/resume live updates, and single-instance protection.

### Fixed
- **Mini Widget Toggle:** Clicking `↙`/`↗` (or double-clicking the Mini Widget) now toggles the main window open **and** hidden cleanly, remembers its dragged position across restarts, and includes a right-click menu.
- **Clean `--minimized` Startup:** Withdrew the main window before title-bar setup so `--minimized` starts directly in the tray (~12.6 MB RAM) with zero flash.

## [v1.1.0] — 2026-12-30

### Added
- **Core Temp-Style Live Taskbar Badge:** Zero-dependency Win32 `ctypes` dynamic HICON temperature/usage indicator in the bottom-right Windows taskbar.
- **Bottom-Right Corner Mini Widget:** Compact, draggable, always-on-top dark pill docked above the taskbar clock.
- **Transparent Setup Installer & Portable ZIP Releases:** Added reproducible `build_release.ps1` and Inno Setup `installer.iss` producing `systracker-v*-setup.exe`, `systracker-v*-portable-win64.zip` (`--onedir`), and `SHA256SUMS.txt`.

## [v1.0.0] — 2026-12-30

### Added
- Initial public release of **systracker**: native Windows 11 dark GUI (`sv-ttk`), 60-second live graphs, Task Manager-style expandable process grouping, single-syscall `NtQuerySystemInformation` process collector, bundled portable `LibreHardwareMonitorLib` temperatures, live `Ctrl+F` search, right-click actions, post-init working set trimming (~16 MB RAM, ~0.2% CPU), and bonus Rich terminal UI (`systracker.py`).
