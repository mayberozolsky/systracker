"""Persistent JSON settings and Windows auto-start management for systracker."""
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import winreg
from xml.sax.saxutils import escape as xml_escape

DEFAULT_TRAY_COLORS = {
    "cpu_temp": "#4cc2ff",  # cyan
    "cpu": "#6ef07a",       # green
    "ram": "#c08bff",       # purple
    "gpu_temp": "#2dd4bf",  # teal
    "gpu_hot": "#ff9f43",   # orange
    "gpu": "#f472b6",       # pink
}

DEFAULTS = {
    "sort_key": "cpu",
    "tray_metrics": ["cpu", "ram", "gpu_hot"],
    "tray_colors": dict(DEFAULT_TRAY_COLORS),
    "refresh_sec": 1.0,
    "widget_visible": False,
    "widget_pos": None,       # [x, y] or None (auto-dock bottom-right)
    "window_geometry": None,  # e.g. "1020x780+100+80" or None
    "close_to_tray": False,
    "always_on_top": False,
    "autostart": "off",       # "off" | "normal" | "minimized"
    "check_updates": True,
    "skipped_version": None,
}

CONFIG_PATH = os.path.join(
    os.environ.get("APPDATA", os.path.expanduser("~")), "systracker", "config.json"
)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APP_NAME = "systracker"

_TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled></LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{cmd}</Command>
      <Arguments>{args}</Arguments>
      <WorkingDirectory>{workdir}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    cfg = {**DEFAULTS, **data}
    # Merge tray_colors with defaults and validate hex strings
    saved_cols = data.get("tray_colors") if isinstance(data.get("tray_colors"), dict) else {}
    colors = dict(DEFAULT_TRAY_COLORS)
    for k, v in saved_cols.items():
        if k in colors and isinstance(v, str) and len(v) == 7 and v.startswith("#"):
            colors[k] = v
    cfg["tray_colors"] = colors
    # Validate tray_metrics list (keep only known metric keys, preserving order)
    raw_m = cfg.get("tray_metrics")
    if isinstance(raw_m, list):
        cfg["tray_metrics"] = [k for k in raw_m if k in DEFAULT_TRAY_COLORS]
    else:
        cfg["tray_metrics"] = list(DEFAULTS["tray_metrics"])
    return cfg


def save_config(cfg):
    try:
        os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
        tmp_path = CONFIG_PATH + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp_path, CONFIG_PATH)
    except Exception:
        pass


def _build_launch_cmd(minimized: bool):
    if getattr(sys, "frozen", False):
        exe = sys.executable
        args = "--minimized" if minimized else ""
        workdir = os.path.dirname(exe)
    else:
        exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if not os.path.isfile(exe):
            exe = sys.executable
        workdir = os.path.dirname(os.path.abspath(__file__))
        script = os.path.join(workdir, "systracker_gui.pyw")
        args = f'"{script}" --minimized' if minimized else f'"{script}"'
    return exe, args, workdir


def _is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _run_schtasks(args):
    return subprocess.run(
        ["schtasks", *args],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        capture_output=True, text=True, timeout=6,
    )


def get_autostart_mode():
    """Detect current Windows auto-start state across Task Scheduler and HKCU Run."""
    try:
        res = _run_schtasks(["/Query", "/TN", APP_NAME, "/XML"])
        if res.returncode == 0 and "<Task" in res.stdout:
            return "minimized" if "--minimized" in res.stdout else "normal"
    except Exception:
        pass
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            val, _ = winreg.QueryValueEx(key, APP_NAME)
            return "minimized" if "--minimized" in str(val) else "normal"
    except Exception:
        pass
    return "off"


def set_autostart_mode(mode: str):
    """Configure Windows startup: 'off', 'normal', or 'minimized'.

    Uses an elevated ONLOGON Scheduled Task when running as admin (so auto-start
    runs without UAC prompts and keeps CPU temp access), otherwise falls back
    to HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run.
    """
    if mode not in ("off", "normal", "minimized"):
        return False, f"Invalid autostart mode: {mode}"

    # Always clean both mechanisms first so systracker never launches twice.
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass
    except Exception:
        pass
    try:
        _run_schtasks(["/Delete", "/TN", APP_NAME, "/F"])
    except Exception:
        pass

    if mode == "off":
        return True, "Auto-start disabled"

    exe, args, workdir = _build_launch_cmd(mode == "minimized")
    if _is_admin():
        xml_path = None
        try:
            xml = _TASK_XML.format(
                cmd=xml_escape(exe),
                args=xml_escape(args),
                workdir=xml_escape(workdir),
            )
            fd, xml_path = tempfile.mkstemp(prefix="systracker_task_", suffix=".xml")
            with os.fdopen(fd, "w", encoding="utf-16") as f:
                f.write(xml)
            res = _run_schtasks(["/Create", "/TN", APP_NAME, "/XML", xml_path, "/F"])
            if res.returncode == 0:
                return True, f"Auto-start enabled ({mode}, elevated task)"
        except Exception:
            pass
        finally:
            if xml_path and os.path.exists(xml_path):
                try:
                    os.remove(xml_path)
                except Exception:
                    pass

    try:
        cmd_line = f'"{exe}" {args}'.strip()
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cmd_line)
        return True, f"Auto-start enabled ({mode})"
    except Exception as e:
        return False, str(e)
