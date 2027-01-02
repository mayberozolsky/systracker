"""systracker GUI - lightweight Windows 11 style system monitor.

Features:
- Live CPU, Memory, GPU (with 60s history graphs), Disk & Network speeds, and core/hotspot temps
- Core Temp-style live taskbar temperature/usage badge + toggleable bottom-right Corner Mini Widget
- Task Manager-style process grouping (double-click to expand individual PIDs)
- Instant search/filter (Ctrl+F), pause/resume (Space), right-click actions
- Persistent settings & Windows auto-start (Off / Normal / Minimized to tray)
"""
import ctypes
import ctypes.wintypes as wt
import heapq
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from collections import deque
from operator import itemgetter
from tkinter import colorchooser, messagebox, ttk

import psutil
import sv_ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from settings import (  # noqa: E402
    DEFAULT_TRAY_COLORS, get_autostart_mode, load_config, save_config, set_autostart_mode,
)
from systracker import (  # noqa: E402
    GpuProc, NCPU, Sensors, collect_procs, end_processes,
    fmt_dur, get_process_exe, group_procs, trim_working_set,
)
from tray import TRAY_METRICS, TrayIcon  # noqa: E402
from updater import APP_VERSION, apply_update, check_for_update  # noqa: E402

POLL_UI_MS = 250   # lightweight check for new snapshots (no work unless seq changed)
TOP_GROUPS = 35    # max top-level apps shown when not searching
MAX_SLOTS = 80     # pre-allocated Treeview rows (supports expanded groups + search)
HISTORY = 60       # seconds of graph history

# Windows 11 dark palette
BG = "#1c1c1c"
CARD = "#2b2b2b"
TABLE_BG = "#232323"
CHILD_BG = "#1d1f24"
BORDER = "#3d3d3d"
FG = "#ffffff"
SUB = "#9d9d9d"
GRID = "#3a3a3a"
ACCENT = {"CPU": "#4cc2ff", "Memory": "#c08bff", "GPU": "#6ccb5f"}
WARN, CRIT = "#fce100", "#ff99a4"
# Task Manager-style amber heat tint for the 3 heaviest apps
HEAT = ["#5c4a1a", "#4a3d1a", "#3a321c"]

FONT = "Segoe UI"
FONT_BIG = "Segoe UI Variable Display"
_EMPTY_SENS = {"cpu_temp": None, "cpu_hot": None, "gpu_temp": None, "gpu_hot": None,
               "gpu_mem_temp": None, "gpu_load": None, "vram_used": None, "vram_total": None}
_SORT_GETTERS = {k: itemgetter(k) for k in ("cpu", "mem", "gpu")}
_BLANK_ROW = ("", "", "", "", "", "")
_SEARCH_HINT = "Search app or PID..."


def resource_path(rel):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def level_color(v, normal):
    return normal if v < 80 else WARN if v < 92 else CRIT


def temp_str(v):
    return "—" if v is None else f"{v:.0f} °C"


def temp_color(v):
    return SUB if v is None else FG if v < 75 else WARN if v < 90 else CRIT


def ensure_admin():
    """Relaunch elevated (for CPU temperature), preserving --minimized. If declined, keep running."""
    try:
        if is_admin() or "--no-elevate" in sys.argv:
            return
        extra = ["--no-elevate"]
        if "--minimized" in sys.argv or "--tray" in sys.argv:
            extra.append("--minimized")
        if getattr(sys, "frozen", False):
            exe, args = sys.executable, " ".join(extra)
        else:
            exe = sys.executable
            args = f'"{os.path.abspath(__file__)}" ' + " ".join(extra)
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, args, None, 1)
        if rc > 32:
            sys.exit(0)
    except Exception:
        pass


def acquire_single_instance():
    """Ensure only one GUI instance runs; focus existing window if already open."""
    if "--allow-multi" in sys.argv:
        return True
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
        k32.CreateMutexW.restype = wt.HANDLE
        handle = k32.CreateMutexW(None, False, "Local\\systracker_gui_single_instance")
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            u32 = ctypes.WinDLL("user32")
            u32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
            u32.FindWindowW.restype = wt.HWND
            u32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
            u32.SetForegroundWindow.argtypes = [wt.HWND]
            hwnd = u32.FindWindowW(None, "systracker")
            if hwnd:
                u32.ShowWindow(hwnd, 9)  # SW_RESTORE
                u32.SetForegroundWindow(hwnd)
            return None
        return handle
    except Exception:
        return True


def dark_title_bar(root):
    """Ask Windows to draw a dark title bar (Windows 10 20H1+ / 11)."""
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        val = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


class Collector(threading.Thread):
    """Gathers a snapshot every interval in the background so the window never stutters."""

    def __init__(self, interval=1.0):
        super().__init__(daemon=True)
        self.interval = max(0.5, float(interval))
        self.snapshot = None
        self.stop = threading.Event()
        self.hist = {k: deque(maxlen=HISTORY) for k in ("CPU", "Memory", "GPU")}
        self._seq = 0

    def _push_hist(self, key, val):
        h = self.hist[key]
        v = 0.0 if val < 0.0 else 100.0 if val > 100.0 else val
        if not h:
            h.extend([v] * HISTORY)
        h.append(v)

    def run(self):
        gpu_proc, cache = GpuProc(), {}
        sensors = None
        psutil.cpu_percent(None)
        collect_procs(cache, {})
        disk0, net0, t0 = psutil.disk_io_counters(), psutil.net_io_counters(), time.perf_counter()
        mb = 2**20

        def sample(sens_data):
            nonlocal disk0, net0, t0
            now = time.perf_counter()
            dt = max(now - t0, 1e-3)
            disk, net = psutil.disk_io_counters(), psutil.net_io_counters()
            io = {
                "dr": (disk.read_bytes - disk0.read_bytes) / mb / dt if disk else 0.0,
                "dw": (disk.write_bytes - disk0.write_bytes) / mb / dt if disk else 0.0,
                "nd": (net.bytes_recv - net0.bytes_recv) / mb / dt,
                "nu": (net.bytes_sent - net0.bytes_sent) / mb / dt,
            }
            disk0, net0, t0 = disk, net, now
            gpu = gpu_proc.read()
            cpu = psutil.cpu_percent(None)
            ram = psutil.virtual_memory()
            gpu_total = min(100.0, sum(gpu.values())) if gpu else 0.0
            gpu_pct = sens_data["gpu_load"] if sens_data["gpu_load"] is not None else gpu_total
            self._push_hist("CPU", cpu)
            self._push_hist("Memory", ram.percent)
            self._push_hist("GPU", gpu_pct)
            raw = collect_procs(cache, gpu)
            self._seq += 1
            self.snapshot = {
                "seq": self._seq,
                "ts": time.strftime("%H:%M:%S"),
                "cpu": cpu,
                "ram": ram,
                "sens": sens_data,
                "gpu_pct": gpu_pct,
                "io": io,
                "proc_count": len(raw),
                "groups": group_procs(raw),
            }

        try:
            # Fast initial snapshot (~150 ms) so the window fills right away.
            if self.stop.wait(0.15):
                return
            sample(_EMPTY_SENS)

            # Initialize LibreHardwareMonitor after first paint (loads .NET CLR in background).
            sensors = Sensors()
            if self.stop.is_set():
                return
            sample(sensors.read())
            # Release cold one-time Python + .NET startup pages from Working Set once.
            trim_working_set()

            next_t = time.perf_counter() + self.interval
            while not self.stop.wait(max(0.05, next_t - time.perf_counter())):
                sample(sensors.read())
                now = time.perf_counter()
                step = max(0.5, self.interval)
                next_t += step
                if next_t < now:
                    next_t = now + step
        finally:
            gpu_proc.close()
            if sensors:
                sensors.close()


class Graph(tk.Canvas):
    """Small Task Manager-style usage graph (last 60 ticks) reusing canvas items in-place."""

    def __init__(self, master, color, height=46):
        super().__init__(master, height=height, bg=CARD, highlightthickness=0, bd=0)
        self.color = color
        self._dim_color = self._dim(color)
        self._data = ()
        self._size = (0, 0)
        self._grid = [self.create_line(0, 0, 0, 0, fill=GRID) for _ in range(3)]
        self._poly = self.create_polygon(0, 0, 0, 0, fill=self._dim_color, outline="")
        self._line = self.create_line(0, 0, 0, 0, fill=color, width=1.5)
        self.bind("<Configure>", self._on_resize)

    def _on_resize(self, event):
        size = (event.width, event.height)
        if size == self._size:
            return
        self._size = size
        w, h = size
        if w < 10 or h < 6:
            return
        for item, frac in zip(self._grid, (0.25, 0.5, 0.75)):
            y = h * frac
            self.coords(item, 0, y, w, y)
        if self._data:
            self._draw_series()

    def set_data(self, data):
        self._data = tuple(data)
        self._draw_series()

    def _draw_series(self):
        w, h = self._size
        data = self._data
        if w < 10 or h < 6 or not data:
            return
        step = w / (HISTORY - 1)
        scale = (h - 4) / 100.0
        base_y = h - 2.0
        flat = []
        for i, v in enumerate(data):
            flat.append(i * step)
            flat.append(base_y - v * scale)
        self.coords(self._poly, 0, h, *flat, w, h)
        self.coords(self._line, *flat)

    @staticmethod
    def _dim(hex_color, alpha=0.25):
        r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
        br, bg, bb = 0x2b, 0x2b, 0x2b
        return (f"#{int(br + (r - br) * alpha):02x}"
                f"{int(bg + (g - bg) * alpha):02x}"
                f"{int(bb + (b - bb) * alpha):02x}")


class Card(tk.Frame):
    def __init__(self, master, title, accent=None):
        super().__init__(master, bg=CARD, padx=14, pady=10,
                         highlightthickness=1, highlightbackground=BORDER)
        self.accent = accent
        self._cache = {}
        head = tk.Frame(self, bg=CARD)
        head.pack(fill="x")
        tk.Label(head, text=title, bg=CARD, fg=SUB, font=(FONT, 10)).pack(side="left")
        self.value = tk.Label(head, text="—", bg=CARD, fg=FG, font=(FONT_BIG, 18, "bold"))
        self.value.pack(side="right")
        self.graph = Graph(self, accent) if accent else None
        if self.graph:
            self.graph.pack(fill="x", pady=(6, 6))
        self.lines = []
        for _ in range(2):
            l = tk.Label(self, text="", bg=CARD, fg=FG, font=(FONT, 9), anchor="w")
            l.pack(fill="x")
            self.lines.append(l)

    def _set_label(self, key, lbl, text, fg):
        val = (text, fg)
        if self._cache.get(key) != val:
            self._cache[key] = val
            lbl.config(text=text, fg=fg)

    def set_pct(self, v, hist):
        self._set_label("val", self.value, f"{v:.0f}%", level_color(v, FG))
        self.graph.set_data(hist)

    def set_line(self, i, text, fg=SUB):
        self._set_label(i, self.lines[i], text, fg)


def get_work_area():
    """Return usable screen work area (left, top, right, bottom) excluding the Windows taskbar."""
    try:
        rect = (ctypes.c_long * 4)()
        if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
            return rect[0], rect[1], rect[2], rect[3]
    except Exception:
        pass
    return None


_METRIC_UIDS = {k: 10 + i for i, (k, _, _) in enumerate(TRAY_METRICS)}
_METRIC_SHORT = {
    "cpu_temp": "CPU °C",
    "cpu": "CPU %",
    "ram": "RAM %",
    "gpu_temp": "GPU °C",
    "gpu_hot": "Hotspot °C",
    "gpu": "GPU %",
}


class DarkMenu(tk.Toplevel):
    """Crisp Windows 11 dark-mode context menu (avoids Win32 tk.Menu dark-on-dark bug)."""

    _active = None

    @classmethod
    def close_active(cls):
        if cls._active is not None:
            try:
                if cls._active.winfo_exists():
                    cls._active.destroy()
            except Exception:
                pass
            cls._active = None

    def __init__(self, master, items, x, y):
        DarkMenu.close_active()
        DarkMenu._active = self
        super().__init__(master)
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg="#4a4a4a")

        inner = tk.Frame(self, bg=CARD, padx=4, pady=4)
        inner.pack(padx=1, pady=1, fill="both", expand=True)

        for item in items:
            if item is None:
                tk.Frame(inner, bg="#3f3f3f", height=1).pack(fill="x", padx=6, pady=4)
            else:
                text, cb = item
                lbl = tk.Label(
                    inner, text=text, bg=CARD, fg=FG,
                    font=(FONT, 9), anchor="w", padx=12, pady=5, cursor="hand2",
                )
                lbl.pack(fill="x")
                lbl.bind("<Enter>", lambda e, l=lbl: l.config(bg="#3d4250"))
                lbl.bind("<Leave>", lambda e, l=lbl: l.config(bg=CARD))
                lbl.bind("<Button-1>", lambda e, fn=cb: self._run(fn))

        self.update_idletasks()
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        sw, sh = master.winfo_screenwidth(), master.winfo_screenheight()
        px = max(4, min(int(x), sw - w - 4))
        py = max(4, min(int(y), sh - h - 4))
        self.geometry(f"+{px}+{py}")
        self.lift()
        self.focus_force()
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<Escape>", lambda e: DarkMenu.close_active())

    def _run(self, cb):
        DarkMenu.close_active()
        cb()

    def _on_focus_out(self, _event=None):
        def check():
            if not self.winfo_exists():
                return
            f = self.focus_get()
            if f is None or f.winfo_toplevel() is not self:
                DarkMenu.close_active()
        self.after(30, check)


class UpdateDialog(tk.Toplevel):
    """Windows 11 dark dialog showing available update details and live download progress."""

    _active = None

    def __init__(self, app, info):
        if UpdateDialog._active is not None:
            try:
                if UpdateDialog._active.winfo_exists():
                    UpdateDialog._active.lift()
                    UpdateDialog._active.focus_force()
                    return
            except Exception:
                pass
        UpdateDialog._active = self
        super().__init__(app.root)
        self.app = app
        self.info = info
        self._busy = False

        self.title("systracker — Update Available")
        self.configure(bg=BG)
        self.geometry("500x390")
        self.resizable(False, False)
        self.attributes("-topmost", True)
        icon_path = resource_path(os.path.join("assets", "systracker.ico"))
        if os.path.isfile(icon_path):
            try:
                self.iconbitmap(icon_path)
            except Exception:
                pass
        dark_title_bar(self)

        outer = tk.Frame(self, bg=BG, padx=18, pady=14)
        outer.pack(fill="both", expand=True)

        hdr = tk.Frame(outer, bg=BG)
        hdr.pack(fill="x", pady=(0, 10))
        tk.Label(hdr, text="Update available", bg=BG, fg=FG,
                 font=(FONT_BIG, 15, "bold")).pack(side="left")
        tk.Label(hdr, text=f"v{APP_VERSION}  →  v{info['version']}", bg="#1d4d70", fg=FG,
                 font=(FONT, 9, "bold"), padx=10, pady=3).pack(side="right")

        tk.Label(outer, text="What's new:", bg=BG, fg=SUB, font=(FONT, 9, "bold"),
                 anchor="w").pack(fill="x", pady=(0, 4))

        btns = tk.Frame(outer, bg=BG)
        btns.pack(side="bottom", fill="x", pady=(12, 0))
        self.skip_btn = self._btn(btns, f"Skip v{info['version']}", self._on_skip, SUB, "#2b2b2b")
        self.skip_btn.pack(side="left")
        self.web_btn = self._btn(btns, "Release page", lambda: webbrowser.open(info["url"]),
                                 "#4cc2ff", "#2b2b2b")
        self.web_btn.pack(side="left", padx=(6, 0))

        self.upd_btn = self._btn(btns, "Update Now", self._on_update, FG, "#1d4d70", border="#4cc2ff")
        self.upd_btn.pack(side="right")
        self.later_btn = self._btn(btns, "Later", self._on_close, FG, "#343740")
        self.later_btn.pack(side="right", padx=(0, 8))

        self.prog_frame = tk.Frame(outer, bg=BG)
        self.prog_lbl = tk.Label(self.prog_frame, text="", bg=BG, fg=SUB, font=(FONT, 9), anchor="w")
        self.prog_lbl.pack(fill="x", pady=(8, 4))
        self.prog_bar = ttk.Progressbar(self.prog_frame, maximum=100, mode="determinate")
        self.prog_bar.pack(fill="x")

        notes_wrap = tk.Frame(outer, bg=TABLE_BG, highlightthickness=1, highlightbackground=BORDER)
        notes_wrap.pack(fill="both", expand=True)
        txt = tk.Text(
            notes_wrap, bg=TABLE_BG, fg="#e6e6e6", font=(FONT, 9), relief="flat",
            wrap="word", height=10, padx=10, pady=8, borderwidth=0, highlightthickness=0,
        )
        sb = ttk.Scrollbar(notes_wrap, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        txt.insert("1.0", info.get("notes") or f"New release {info['tag']} is available on GitHub.")
        txt.config(state="disabled")
        txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        self.update_idletasks()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"500x390+{(sw - 500) // 2}+{(sh - 390) // 2}")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.lift()
        self.focus_force()

    def _btn(self, parent, text, cb, fg, bg, border="#4a4e59"):
        b = tk.Label(parent, text=text, bg=bg, fg=fg, font=(FONT, 9, "bold" if bg == "#1d4d70" else "normal"),
                     padx=12, pady=6, cursor="hand2", highlightthickness=1, highlightbackground=border)
        b.bind("<Button-1>", lambda e: cb() if not self._busy else None)
        hover = "#276491" if bg == "#1d4d70" else "#3f434e"
        b.bind("<Enter>", lambda e: b.config(bg=hover) if not self._busy else None)
        b.bind("<Leave>", lambda e: b.config(bg=bg))
        return b

    def _on_skip(self):
        self.app.skip_update_version(self.info["version"])
        self._on_close()

    def _on_close(self):
        if self._busy:
            return
        UpdateDialog._active = None
        self.destroy()

    def _on_update(self):
        if self._busy:
            return
        self._busy = True
        self.upd_btn.config(text="Updating...", bg="#2e3a46", fg=SUB)
        self.prog_frame.pack(side="bottom", fill="x", after=self.upd_btn.master)
        self.prog_lbl.config(text="Starting update...", fg=FG)

        def on_status(msg):
            self.after(0, lambda m=msg: self.winfo_exists() and self.prog_lbl.config(text=m, fg=FG))

        def on_progress(done, total):
            if total > 0:
                pct = min(100.0, done * 100.0 / total)
                mb_d, mb_t = done / 2**20, total / 2**20
                txt = f"Downloading... {pct:.0f}%  ({mb_d:.1f} / {mb_t:.1f} MB)"
                self.after(0, lambda p=pct, t=txt: self.winfo_exists() and (
                    self.prog_bar.config(value=p), self.prog_lbl.config(text=t)
                ))

        def worker():
            ok, msg, should_exit = apply_update(self.info, on_status=on_status, on_progress=on_progress)
            self.after(0, lambda: self._on_done(ok, msg, should_exit))

        threading.Thread(target=worker, daemon=True).start()

    def _on_done(self, ok, msg, should_exit):
        if not self.winfo_exists():
            return
        self._busy = False
        if ok:
            self.prog_bar.config(value=100)
            self.prog_lbl.config(text=msg, fg="#6ef07a")
            if should_exit:
                self.after(600, self.app.close)
            else:
                self.upd_btn.config(text="Done", bg="#264d36", fg=FG)
        else:
            self.prog_lbl.config(text=f"Update failed: {msg}", fg=CRIT)
            self.upd_btn.config(text="Retry", bg="#1d4d70", fg=FG)


class SettingsPopup(tk.Toplevel):
    """High-contrast Windows 11 dark Fluent popover for all systracker settings."""

    _active = None

    @classmethod
    def close_active(cls):
        if cls._active is not None:
            try:
                if cls._active.winfo_exists():
                    cls._active.destroy()
            except Exception:
                pass
            cls._active = None

    def __init__(self, app, anchor_widget):
        if SettingsPopup._active is not None:
            try:
                if SettingsPopup._active.winfo_exists():
                    SettingsPopup.close_active()
                    return
            except Exception:
                pass
        DarkMenu.close_active()
        SettingsPopup._active = self
        super().__init__(app.root)
        self.app = app
        self._picking_color = False
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg="#4f545e")

        body = tk.Frame(self, bg=CARD, padx=14, pady=12)
        body.pack(padx=1, pady=1, fill="both", expand=True)

        title_row = tk.Frame(body, bg=CARD)
        title_row.pack(fill="x", pady=(0, 8))
        tk.Label(title_row, text="Settings", bg=CARD, fg=FG,
                 font=(FONT_BIG, 12, "bold"), anchor="w").pack(side="left")
        tk.Label(title_row, text=f"v{APP_VERSION}", bg=CARD, fg=SUB,
                 font=(FONT, 9)).pack(side="right", pady=(3, 0))

        self._pill_groups = {}
        self._build_pill_section(
            body, "Start with Windows", "autostart",
            [("off", "Off"), ("normal", "Normal"), ("minimized", "Minimized")],
            app._autostart_mode, app.set_autostart, cols=3,
        )
        self._build_tray_section(body)
        self._build_pill_section(
            body, "Refresh Rate", "rate",
            [(0.5, "0.5 s"), (1.0, "1.0 s"), (2.0, "2.0 s")],
            app._refresh_sec, app.set_refresh_rate, cols=3,
        )

        tk.Frame(body, bg="#3f3f3f", height=1).pack(fill="x", pady=(8, 6))

        self._toggles = {}
        self._build_toggle(body, "close_to_tray", "Close (X) minimizes to tray",
                           app._close_to_tray, app.toggle_close_to_tray)
        self._build_toggle(body, "always_on_top", "Always on top",
                           app._always_on_top, app.toggle_always_on_top)
        self._build_toggle(body, "check_updates", "Check for updates on startup",
                           app._check_updates, app.toggle_check_updates)
        self._build_toggle(body, "paused", "Pause live updates  (Space)",
                           app._paused, app.toggle_pause)

        tk.Frame(body, bg="#3f3f3f", height=1).pack(fill="x", pady=(6, 8))

        upd_btn = self._action_btn(
            body, "Check for updates",
            lambda: (SettingsPopup.close_active(), app.check_updates(manual=True)),
            "#4cc2ff", "#253644", hover_bg="#2e4a60",
        )
        upd_btn.pack(fill="x", pady=(0, 6))

        foot = tk.Frame(body, bg=CARD)
        foot.pack(fill="x")
        self._action_btn(foot, "Reset widget pos", lambda: (app.widget.reset_position(), SettingsPopup.close_active()),
                         FG, "#363942", hover_bg="#454a57").pack(side="left")
        self._action_btn(foot, "Exit  (Ctrl+Q)", lambda: (SettingsPopup.close_active(), app.close()),
                         CRIT, "#3d282c", hover_bg="#523238").pack(side="right")

        self.update_idletasks()
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        sw, sh = app.root.winfo_screenwidth(), app.root.winfo_screenheight()
        ax = anchor_widget.winfo_rootx() + anchor_widget.winfo_width() - w
        ay = anchor_widget.winfo_rooty() + anchor_widget.winfo_height() + 4
        px = max(8, min(ax, sw - w - 8))
        py = max(8, min(ay, sh - h - 8))
        self.geometry(f"+{px}+{py}")
        self.lift()
        self.focus_force()
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<Escape>", lambda e: SettingsPopup.close_active())

    def _build_tray_section(self, parent):
        hdr = tk.Frame(parent, bg=CARD)
        hdr.pack(fill="x", pady=(6, 4))
        tk.Label(hdr, text="Taskbar Icons  (click ■ for RGB)", bg=CARD, fg="#b8bcc6",
                 font=(FONT, 9, "bold"), anchor="w").pack(side="left")
        reset_lbl = tk.Label(hdr, text="Reset colors", bg=CARD, fg="#4cc2ff",
                             font=(FONT, 8), cursor="hand2")
        reset_lbl.pack(side="right")
        reset_lbl.bind("<Button-1>", lambda e: self._reset_colors())
        reset_lbl.bind("<Enter>", lambda e: reset_lbl.config(fg="#8cdbff"))
        reset_lbl.bind("<Leave>", lambda e: reset_lbl.config(fg="#4cc2ff"))

        grid = tk.Frame(parent, bg=CARD)
        grid.pack(fill="x", pady=(0, 6))
        self._tray_tiles = {}
        for idx, (key, full_label, _def_col) in enumerate(TRAY_METRICS):
            r, c = divmod(idx, 2)
            tile = tk.Frame(grid, bg="#343740", highlightthickness=1, cursor="hand2")
            tile.grid(row=r, column=c, sticky="ew",
                      padx=(0 if c == 0 else 6, 0), pady=(0 if r == 0 else 4, 0))
            grid.columnconfigure(c, weight=1, uniform="tray_cols")

            chk = tk.Label(tile, text="☐", bg="#343740", fg="#8e929c", font=(FONT, 10), padx=6, pady=4)
            chk.pack(side="left")
            lbl = tk.Label(tile, text=_METRIC_SHORT[key], bg="#343740", fg=FG,
                           font=(FONT, 9), anchor="w", pady=4)
            lbl.pack(side="left", fill="x", expand=True)
            swatch = tk.Label(
                tile, text="  ", bg=self.app._tray_colors[key], width=2,
                cursor="hand2", highlightthickness=1, highlightbackground="#ffffff",
            )
            swatch.pack(side="right", padx=(4, 6), pady=4)

            self._tray_tiles[key] = (tile, chk, lbl, swatch)
            for w in (tile, chk, lbl):
                w.bind("<Button-1>", lambda e, k=key: self._toggle_metric(k))
            swatch.bind("<Button-1>", lambda e, k=key, nm=full_label: self._pick_color(k, nm))
        self._paint_tray_tiles()

    def _paint_tray_tiles(self):
        active = set(self.app._tray_metrics)
        for key, (tile, chk, lbl, swatch) in self._tray_tiles.items():
            col = self.app._tray_colors[key]
            on = key in active
            bg = "#2b333d" if on else "#343740"
            tile.config(bg=bg, highlightbackground=col if on else "#454954")
            chk.config(text="☑" if on else "☐", bg=bg, fg=col if on else "#8e929c")
            lbl.config(bg=bg, fg=FG if on else "#c8ccd4", font=(FONT, 9, "bold" if on else "normal"))
            swatch.config(bg=col, highlightbackground="#ffffff" if on else "#777c87")

    def _toggle_metric(self, key):
        self.app.toggle_tray_metric(key)
        self._paint_tray_tiles()

    def _pick_color(self, key, label):
        self._picking_color = True
        try:
            cur = self.app._tray_colors[key]
            _rgb, hx = colorchooser.askcolor(color=cur, title=f"Taskbar RGB Color — {label}", parent=self)
            if hx:
                self.app.set_tray_color(key, hx.lower())
                self._paint_tray_tiles()
        finally:
            self._picking_color = False
            if self.winfo_exists():
                self.lift()
                self.focus_force()

    def _reset_colors(self):
        self.app.reset_tray_colors()
        self._paint_tray_tiles()

    def _build_pill_section(self, parent, title, group_key, options, current, callback, cols=3):
        tk.Label(parent, text=title, bg=CARD, fg="#b8bcc6",
                 font=(FONT, 9, "bold"), anchor="w").pack(fill="x", pady=(4, 4))
        grid = tk.Frame(parent, bg=CARD)
        grid.pack(fill="x", pady=(0, 4))
        pills = {}
        for idx, (val, label) in enumerate(options):
            r, c = divmod(idx, cols)
            btn = tk.Label(
                grid, text=label, font=(FONT, 9), padx=10, pady=4,
                cursor="hand2", highlightthickness=1,
            )
            btn.grid(row=r, column=c, sticky="ew", padx=(0 if c == 0 else 4, 0), pady=(0 if r == 0 else 4, 0))
            grid.columnconfigure(c, weight=1, uniform=f"g_{group_key}")
            pills[val] = btn
            btn.bind("<Button-1>", lambda e, v=val, gk=group_key, cb=callback: self._pick_pill(gk, v, cb))
            btn.bind("<Enter>", lambda e, b=btn, v=val, gk=group_key: self._hover_pill(gk, v, b, True))
            btn.bind("<Leave>", lambda e, b=btn, v=val, gk=group_key: self._hover_pill(gk, v, b, False))
        self._pill_groups[group_key] = {"pills": pills, "value": current}
        self._paint_pills(group_key)

    def _paint_pills(self, group_key):
        g = self._pill_groups[group_key]
        cur = g["value"]
        for val, btn in g["pills"].items():
            if val == cur:
                btn.config(bg="#1d4d70", fg=FG, highlightbackground="#4cc2ff", font=(FONT, 9, "bold"))
            else:
                btn.config(bg="#343740", fg="#e8e8e8", highlightbackground="#454954", font=(FONT, 9))

    def _hover_pill(self, group_key, val, btn, inside):
        if val == self._pill_groups[group_key]["value"]:
            return
        btn.config(bg="#404450" if inside else "#343740")

    def _pick_pill(self, group_key, val, cb):
        cb(val)
        self._pill_groups[group_key]["value"] = val
        self._paint_pills(group_key)

    def _build_toggle(self, parent, key, label, initial, callback):
        row = tk.Frame(parent, bg=CARD, cursor="hand2")
        row.pack(fill="x", pady=1)
        box = tk.Label(row, text="☑" if initial else "☐", bg=CARD,
                       fg="#4cc2ff" if initial else "#8e929c", font=(FONT, 11), padx=4, pady=3)
        box.pack(side="left")
        txt = tk.Label(row, text=label, bg=CARD, fg=FG, font=(FONT, 9), anchor="w", padx=4, pady=3)
        txt.pack(side="left", fill="x", expand=True)
        self._toggles[key] = [initial, box, row, txt]

        def on_click(_e=None):
            callback()
            st = not self._toggles[key][0]
            self._toggles[key][0] = st
            box.config(text="☑" if st else "☐", fg="#4cc2ff" if st else "#8e929c")

        for w in (row, box, txt):
            w.bind("<Button-1>", on_click)
            w.bind("<Enter>", lambda e, r=row, b=box, t=txt: (r.config(bg="#383c46"), b.config(bg="#383c46"), t.config(bg="#383c46")))
            w.bind("<Leave>", lambda e, r=row, b=box, t=txt: (r.config(bg=CARD), b.config(bg=CARD), t.config(bg=CARD)))

    def _action_btn(self, parent, text, cb, fg, bg, hover_bg="#454a57"):
        btn = tk.Label(parent, text=text, bg=bg, fg=fg, font=(FONT, 9),
                       padx=10, pady=5, cursor="hand2", highlightthickness=1, highlightbackground="#4a4e59")
        btn.bind("<Button-1>", lambda e: cb())
        btn.bind("<Enter>", lambda e: btn.config(bg=hover_bg))
        btn.bind("<Leave>", lambda e: btn.config(bg=bg))
        return btn

    def _on_focus_out(self, _event=None):
        def check():
            if self._picking_color or not self.winfo_exists():
                return
            f = self.focus_get()
            if f is None or f.winfo_toplevel() is not self:
                SettingsPopup.close_active()
        self.after(40, check)


class MiniWidget(tk.Toplevel):
    """Compact always-on-top bottom-right widget (like Core Temp / desktop bar).

    Draggable, click ↗/↙ (or double-click) to toggle the main window, right-click for options.
    """

    def __init__(self, root, on_toggle, on_close, on_pos_changed=None, initial_pos=None):
        super().__init__(root)
        self._on_toggle = on_toggle
        self._on_close = on_close
        self._on_pos_changed = on_pos_changed
        self._initial_pos = initial_pos
        self._drag = (0, 0)
        self._moved = False
        self._placed = False
        self._cache = {}

        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg=BORDER)

        inner = tk.Frame(self, bg="#1f2024", padx=10, pady=5)
        inner.pack(padx=1, pady=1)

        self._lbls = {}
        items = [
            ("cpu_h", "CPU", SUB, (FONT, 8, "bold")),
            ("cpu_v", "—", FG, (FONT, 9, "bold")),
            ("sep1", "│", "#3d3d3d", (FONT, 9)),
            ("ram_h", "RAM", SUB, (FONT, 8, "bold")),
            ("ram_v", "—", FG, (FONT, 9, "bold")),
            ("sep2", "│", "#3d3d3d", (FONT, 9)),
            ("gpu_h", "GPU", SUB, (FONT, 8, "bold")),
            ("gpu_v", "—", FG, (FONT, 9, "bold")),
        ]
        for key, text, fg, font in items:
            lbl = tk.Label(inner, text=text, bg="#1f2024", fg=fg, font=font)
            lbl.pack(side="left", padx=(0 if key.startswith("sep") else 3, 2))
            self._lbls[key] = lbl
            self._bind_drag(lbl)

        self._toggle_btn = tk.Label(
            inner, text="↙", bg="#1f2024", fg=SUB, font=(FONT, 9), cursor="hand2", padx=4
        )
        self._toggle_btn.pack(side="left", padx=(6, 0))
        self._toggle_btn.bind("<Button-1>", lambda e: self._on_toggle())
        self._toggle_btn.bind("<Enter>", lambda e: self._toggle_btn.config(fg=FG))
        self._toggle_btn.bind("<Leave>", lambda e: self._toggle_btn.config(fg=SUB))

        close_btn = tk.Label(inner, text="✕", bg="#1f2024", fg=SUB, font=(FONT, 8), cursor="hand2", padx=3)
        close_btn.pack(side="left")
        close_btn.bind("<Button-1>", lambda e: self._on_close())
        close_btn.bind("<Enter>", lambda e: close_btn.config(fg=CRIT))
        close_btn.bind("<Leave>", lambda e: close_btn.config(fg=SUB))

        self._bind_drag(inner)
        self.withdraw()

    def _bind_drag(self, widget):
        widget.bind("<ButtonPress-1>", self._start_drag)
        widget.bind("<B1-Motion>", self._do_drag)
        widget.bind("<ButtonRelease-1>", self._end_drag)
        widget.bind("<Double-1>", lambda e: self._on_toggle())
        widget.bind("<Button-3>", self._show_menu)

    def _show_menu(self, event):
        DarkMenu(self, [
            ("Show / Hide systracker", self._on_toggle),
            ("Reset corner position", self.reset_position),
            None,
            ("Close widget", self._on_close),
        ], event.x_root, event.y_root)

    def _start_drag(self, event):
        self._drag = (event.x_root - self.winfo_x(), event.y_root - self.winfo_y())
        self._moved = False

    def _do_drag(self, event):
        self._moved = True
        self.geometry(f"+{event.x_root - self._drag[0]}+{event.y_root - self._drag[1]}")

    def _end_drag(self, _event):
        if self._moved and self._on_pos_changed:
            x, y = self._clamp(self.winfo_x(), self.winfo_y())
            self.geometry(f"+{x}+{y}")
            self._on_pos_changed([x, y])

    def _clamp(self, x, y):
        self.update_idletasks()
        w, h = max(120, self.winfo_reqwidth()), max(24, self.winfo_reqheight())
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        return max(0, min(int(x), sw - w)), max(0, min(int(y), sh - h))

    def _dock_bottom_right(self):
        self.update_idletasks()
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        wa = get_work_area()
        if wa:
            _, _, right, bottom = wa
        else:
            right, bottom = self.winfo_screenwidth(), self.winfo_screenheight() - 48
        self.geometry(f"+{max(8, right - w - 12)}+{max(8, bottom - h - 10)}")
        self._placed = True

    def reset_position(self):
        self._initial_pos = None
        self._dock_bottom_right()
        if self._on_pos_changed:
            self._on_pos_changed(None)

    def set_main_visible(self, visible):
        self._toggle_btn.config(text="↙" if visible else "↗")

    def show(self):
        if not self._placed:
            if isinstance(self._initial_pos, (list, tuple)) and len(self._initial_pos) == 2:
                x, y = self._clamp(self._initial_pos[0], self._initial_pos[1])
                self.geometry(f"+{x}+{y}")
                self._placed = True
            else:
                self._dock_bottom_right()
        self.deiconify()
        self.lift()

    def hide(self):
        self.withdraw()

    def _set(self, key, text, fg):
        val = (text, fg)
        if self._cache.get(key) != val:
            self._cache[key] = val
            self._lbls[key].config(text=text, fg=fg)

    def update_stats(self, snap):
        sens = snap["sens"]
        ct, ch = sens["cpu_temp"], sens["cpu_hot"]
        gt, gh = sens["gpu_temp"], sens["gpu_hot"]

        if ct is not None and ch is not None and abs(ch - ct) >= 2.0:
            cpu_txt = f"{snap['cpu']:.0f}% {ct:.0f}°/{ch:.0f}°"
        elif ct is not None:
            cpu_txt = f"{snap['cpu']:.0f}% {ct:.0f}°"
        else:
            cpu_txt = f"{snap['cpu']:.0f}%"

        if gt is not None and gh is not None:
            gpu_txt = f"{snap['gpu_pct']:.0f}% {gt:.0f}°/{gh:.0f}°"
        elif gt is not None:
            gpu_txt = f"{snap['gpu_pct']:.0f}% {gt:.0f}°"
        else:
            gpu_txt = f"{snap['gpu_pct']:.0f}%"

        cpu_c = temp_color(ch or ct) if (ch or ct) is not None else level_color(snap["cpu"], ACCENT["CPU"])
        gpu_c = temp_color(gh or gt) if (gh or gt) is not None else level_color(snap["gpu_pct"], ACCENT["GPU"])
        self._set("cpu_v", cpu_txt, cpu_c)
        self._set("ram_v", f"{snap['ram'].percent:.0f}%", level_color(snap["ram"].percent, ACCENT["Memory"]))
        self._set("gpu_v", gpu_txt, gpu_c)
        if not self._placed and self._initial_pos is None:
            self._dock_bottom_right()


class App:
    COLS = [("name", "Name", 300, "w"), ("pid", "PID", 80, "e"), ("cpu", "CPU", 80, "e"),
            ("mem", "Memory", 110, "e"), ("gpu", "GPU", 80, "e"), ("age", "Running for", 110, "e")]
    SORT_NAMES = {"cpu": "CPU", "mem": "Memory", "gpu": "GPU"}

    def __init__(self, root, start_minimized=False):
        self.root = root
        self.cfg = load_config()
        self.sort_key = self.cfg["sort_key"] if self.cfg["sort_key"] in self.SORT_NAMES else "cpu"
        self.expanded = set()
        self._query = ""
        self._admin = is_admin()
        self._hidden = bool(start_minimized)
        self._paused = False
        self._widget_visible = bool(self.cfg["widget_visible"])
        self._tray_metrics = list(self.cfg["tray_metrics"])
        self._tray_colors = dict(self.cfg["tray_colors"])
        self._refresh_sec = float(self.cfg["refresh_sec"])
        self._close_to_tray = bool(self.cfg["close_to_tray"])
        self._always_on_top = bool(self.cfg["always_on_top"])
        self._check_updates = bool(self.cfg["check_updates"])
        self._skipped_version = self.cfg.get("skipped_version")
        self._autostart_mode = get_autostart_mode()
        self._last_seq = -1
        self._last_view = None
        self._last_status = None
        self._toast_until = 0.0
        self._after_id = None
        self._slot_meta = [None] * MAX_SLOTS

        root.title("systracker")
        if start_minimized:
            root.withdraw()
        geom = self.cfg.get("window_geometry")
        root.geometry(geom if isinstance(geom, str) and "x" in geom else "1020x780")
        root.minsize(820, 540)
        if self._always_on_top:
            root.attributes("-topmost", True)
        icon_path = resource_path(os.path.join("assets", "systracker.ico"))
        if os.path.isfile(icon_path):
            try:
                root.iconbitmap(icon_path)
            except Exception:
                pass
        sv_ttk.set_theme("dark")
        dark_title_bar(root)

        style = ttk.Style()
        # Strip sv_ttk's stretched PNG sprites from Treeview so 1s repaints stay lightweight.
        style.layout("Fast.Treeview", [("Fast.Treeview.treearea", {"sticky": "nswe"})])
        style.layout("Fast.Treeview.Heading", [
            ("Treeheading.padding", {"sticky": "nswe", "children": [
                ("Treeheading.text", {"sticky": "we"}),
            ]}),
        ])
        style.configure("Fast.Treeview", background=TABLE_BG, fieldbackground=TABLE_BG,
                        foreground=FG, rowheight=28, font=(FONT, 10), borderwidth=0)
        style.map("Fast.Treeview", background=[("selected", "#353942")], foreground=[("selected", FG)])
        style.configure("Fast.Treeview.Heading", background=CARD, foreground="#d0d0d0",
                        font=(FONT, 10), padding=(8, 6))
        style.map("Fast.Treeview.Heading", background=[("active", "#363636")], foreground=[("active", FG)])

        outer = ttk.Frame(root, padding=(16, 12, 16, 10))
        outer.pack(fill="both", expand=True)

        # Header row: Performance title + Mini widget, Hide to tray, and Settings buttons
        perf_bar = ttk.Frame(outer)
        perf_bar.pack(fill="x", pady=(0, 8))
        ttk.Label(perf_bar, text="Performance", font=(FONT_BIG, 16, "bold")).pack(side="left")
        self.settings_btn = ttk.Button(perf_bar, text="⚙", width=3, command=self._open_settings_menu)
        self.settings_btn.pack(side="right")
        ttk.Button(perf_bar, text="Hide to tray", command=self.hide_to_tray).pack(side="right", padx=(0, 6))
        self.widget_btn = ttk.Button(
            perf_bar, text="Hide widget" if self._widget_visible else "Mini widget",
            command=self.toggle_widget,
        )
        self.widget_btn.pack(side="right", padx=(0, 6))

        top = ttk.Frame(outer)
        top.pack(fill="x")
        self.cards = {
            "CPU": Card(top, "CPU", ACCENT["CPU"]),
            "Memory": Card(top, "Memory", ACCENT["Memory"]),
            "GPU": Card(top, "GPU", ACCENT["GPU"]),
            "IO": Card(top, "Disk & Network"),
        }
        for i, c in enumerate(self.cards.values()):
            c.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
            top.columnconfigure(i, weight=1, uniform="cards")
        io = self.cards["IO"]
        io.value.config(text="", font=(FONT, 10))
        for _ in range(2):
            l = tk.Label(io, text="", bg=CARD, fg=FG, font=(FONT, 9), anchor="w")
            l.pack(fill="x")
            io.lines.append(l)

        # Processes toolbar: title + Search box + Sort buttons
        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(16, 6))
        ttk.Label(bar, text="Processes", font=(FONT_BIG, 16, "bold")).pack(side="left")

        search_wrap = tk.Frame(bar, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        search_wrap.pack(side="left", padx=(18, 0), ipady=1)
        self.search_var = tk.StringVar(value=_SEARCH_HINT)
        self.search_entry = tk.Entry(
            search_wrap, textvariable=self.search_var, width=22,
            bg=CARD, fg=SUB, insertbackground=FG, relief="flat", font=(FONT, 9),
        )
        self.search_entry.pack(side="left", padx=(8, 2), pady=3)
        self._clear_btn = tk.Label(search_wrap, text="✕", bg=CARD, fg=SUB, font=(FONT, 9),
                                   cursor="hand2", padx=6)
        self._clear_btn.pack(side="right")
        self._clear_btn.bind("<Button-1>", lambda e: self.clear_search())
        self.search_entry.bind("<FocusIn>", self._on_search_focus_in)
        self.search_entry.bind("<FocusOut>", self._on_search_focus_out)
        self.search_entry.bind("<KeyRelease>", self._on_search_change)
        self.search_entry.bind("<Escape>", lambda e: self.clear_search())

        self.sort_var = tk.StringVar(value=self.sort_key)
        seg = ttk.Frame(bar)
        seg.pack(side="right", padx=(0, 2))
        for key in ("gpu", "mem", "cpu"):
            ttk.Radiobutton(seg, text=self.SORT_NAMES[key], value=key, variable=self.sort_var,
                            style="Toggle.TButton", command=lambda k=key: self.set_sort(k),
                            width=8).pack(side="right", padx=2)
        ttk.Label(bar, text="Sort by", foreground=SUB).pack(side="right", padx=(0, 6))

        # Process table
        frame = tk.Frame(outer, bg=TABLE_BG, highlightthickness=1, highlightbackground=BORDER)
        frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(frame, style="Fast.Treeview",
                                 columns=[c[0] for c in self.COLS], show="headings")
        for key, label, width, anchor in self.COLS:
            self.tree.heading(key, text=label, anchor=anchor, command=lambda k=key: self.set_sort(k))
            self.tree.column(key, width=width, anchor=anchor, stretch=(key == "name"))
        for i, c in enumerate(HEAT):
            self.tree.tag_configure(f"top{i}", background=c, font=(FONT, 10, "bold"))
        self.tree.tag_configure("child", background=CHILD_BG, foreground="#cccccc", font=(FONT, 9))

        self._row_ids = [self.tree.insert("", "end", values=_BLANK_ROW) for _ in range(MAX_SLOTS)]
        self._row_cache = [(_BLANK_ROW, ())] * MAX_SLOTS

        self.tree.bind("<Double-1>", self._on_double_click)
        self.tree.bind("<Return>", self._on_double_click)
        self.tree.bind("<Button-3>", self._on_right_click)

        sb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        self.status = ttk.Label(outer, text="Loading…", foreground=SUB)
        self.status.pack(anchor="w", pady=(6, 0))

        self.widget = MiniWidget(
            root,
            on_toggle=self.toggle_window,
            on_close=self.hide_widget,
            on_pos_changed=self._on_widget_pos_changed,
            initial_pos=self.cfg.get("widget_pos"),
        )
        self.widget.set_main_visible(not self._hidden)

        self.collector = Collector(interval=self._refresh_sec)
        self.collector.start()
        self.tray = TrayIcon(
            "systracker",
            on_toggle=lambda: self.root.after(0, self.toggle_window),
            on_exit=lambda: self.root.after(0, self.close),
            icon_path=icon_path,
            on_toggle_widget=lambda: self.root.after(0, self.toggle_widget),
            get_widget_visible=lambda: self._widget_visible,
            on_toggle_metric=lambda k: self.root.after(0, lambda key=k: self.toggle_tray_metric(key)),
            get_tray_metrics=lambda: self._tray_metrics,
            on_autostart=lambda m: self.root.after(0, lambda mode=m: self.set_autostart(mode)),
            get_autostart=lambda: self._autostart_mode,
        )
        self.update_headings()

        if self._hidden:
            root.withdraw()
        if self._widget_visible:
            self.widget.show()

        root.bind("<Map>", self._on_map)
        root.bind("<Control-f>", lambda e: self.search_entry.focus_set())
        root.bind("<Control-q>", lambda e: self.close())
        root.bind("<space>", self._on_space)
        root.protocol("WM_DELETE_WINDOW", self._on_close_button)
        self.tick()
        if self._check_updates and "--no-update-check" not in sys.argv:
            root.after(3000, lambda: self.check_updates(manual=False))

    def _save_prefs(self):
        self.cfg["sort_key"] = self.sort_key
        self.cfg["tray_metrics"] = list(self._tray_metrics)
        self.cfg["tray_colors"] = dict(self._tray_colors)
        self.cfg["refresh_sec"] = self._refresh_sec
        self.cfg["widget_visible"] = self._widget_visible
        self.cfg["close_to_tray"] = self._close_to_tray
        self.cfg["always_on_top"] = self._always_on_top
        self.cfg["check_updates"] = self._check_updates
        self.cfg["skipped_version"] = self._skipped_version
        self.cfg["autostart"] = self._autostart_mode
        if not self._hidden and self.root.state() == "normal":
            try:
                self.cfg["window_geometry"] = self.root.geometry()
            except Exception:
                pass
        save_config(self.cfg)

    def _on_map(self, event):
        if event.widget is self.root and self.root.state() != "withdrawn":
            self._hidden = False
            self.widget.set_main_visible(True)
            self.refresh(force=True)

    def _on_space(self, event):
        if event.widget is self.search_entry:
            return
        self.toggle_pause()

    def _on_close_button(self):
        if self._close_to_tray:
            self.hide_to_tray()
        else:
            self.close()

    def _on_widget_pos_changed(self, pos):
        self.cfg["widget_pos"] = pos
        save_config(self.cfg)

    # --- Settings Popover (⚙) ---

    def _open_settings_menu(self):
        SettingsPopup(self, self.settings_btn)

    def _flash_status(self, text, color, seconds=4.0):
        self._toast_until = time.perf_counter() + seconds
        self._last_status = text
        self.status.config(text=text, foreground=color)

    def set_autostart(self, mode):
        ok, msg = set_autostart_mode(mode)
        if ok:
            self._autostart_mode = mode
            self._save_prefs()
            self._flash_status(msg, ACCENT["GPU"])
        else:
            messagebox.showerror("Auto-start error", msg, parent=self.root)

    def set_refresh_rate(self, sec):
        self._refresh_sec = float(sec)
        self.collector.interval = self._refresh_sec
        self._save_prefs()

    def toggle_close_to_tray(self):
        self._close_to_tray = not self._close_to_tray
        self._save_prefs()

    def toggle_always_on_top(self):
        self._always_on_top = not self._always_on_top
        self.root.attributes("-topmost", self._always_on_top)
        self._save_prefs()

    def toggle_check_updates(self):
        self._check_updates = not self._check_updates
        self._save_prefs()

    def skip_update_version(self, version):
        self._skipped_version = version
        self._save_prefs()

    def check_updates(self, manual=False):
        if manual:
            self._flash_status("Checking GitHub for updates...", ACCENT["CPU"], seconds=6.0)

        def worker():
            info, err = check_for_update()
            self.root.after(0, lambda: self._on_update_checked(info, err, manual))

        threading.Thread(target=worker, daemon=True).start()

    def _on_update_checked(self, info, err, manual):
        if err or not info:
            if manual:
                self._flash_status(f"Update check failed: {err}", CRIT, seconds=5.0)
            return
        if info["has_update"]:
            if manual or info["version"] != self._skipped_version:
                UpdateDialog(self, info)
        elif manual:
            self._flash_status(f"You're on the latest version (v{APP_VERSION})", ACCENT["GPU"], seconds=4.5)

    def toggle_pause(self):
        self._paused = not self._paused
        self._last_status = None
        if self._paused:
            self.status.config(text="PAUSED — press Space to resume live updates", foreground=WARN)
        else:
            self.status.config(foreground=SUB)
            self.refresh(force=True)

    # --- Search ---

    def _on_search_focus_in(self, _event=None):
        if self.search_var.get() == _SEARCH_HINT:
            self.search_var.set("")
            self.search_entry.config(fg=FG)

    def _on_search_focus_out(self, _event=None):
        if not self.search_var.get().strip():
            self.search_var.set(_SEARCH_HINT)
            self.search_entry.config(fg=SUB)
            self._query = ""

    def _on_search_change(self, _event=None):
        txt = self.search_var.get()
        q = "" if txt == _SEARCH_HINT else txt.strip().lower()
        if q != self._query:
            self._query = q
            self.refresh(graphs=False, force=True)

    def clear_search(self):
        self._query = ""
        self.search_var.set(_SEARCH_HINT)
        self.search_entry.config(fg=SUB)
        self.tree.focus_set()
        self.refresh(graphs=False, force=True)

    # --- Sorting & Expansion ---

    def set_sort(self, key):
        if key in self.SORT_NAMES and key != self.sort_key:
            self.sort_key = key
            self.sort_var.set(key)
            self.update_headings()
            self._save_prefs()
            self.refresh(graphs=False, force=True)

    def update_headings(self):
        for key, label, _, _ in self.COLS:
            self.tree.heading(key, text=f"{label}  ▼" if key == self.sort_key else label)

    def _meta_for_item(self, iid):
        try:
            idx = self._row_ids.index(iid)
            return self._slot_meta[idx]
        except ValueError:
            return None

    def _toggle_group(self, key):
        if key in self.expanded:
            self.expanded.discard(key)
        else:
            self.expanded.add(key)
        self.refresh(graphs=False, force=True)

    def _on_double_click(self, event=None):
        iid = self.tree.identify_row(event.y) if event and hasattr(event, "y") else (
            self.tree.selection()[0] if self.tree.selection() else ""
        )
        meta = self._meta_for_item(iid)
        if meta and meta["kind"] == "group" and len(meta["pids"]) > 1:
            self._toggle_group(meta["key"])

    # --- Right-click Context Menu ---

    def _on_right_click(self, event):
        iid = self.tree.identify_row(event.y)
        meta = self._meta_for_item(iid)
        if not meta:
            return
        self.tree.selection_set(iid)
        items = []
        is_multi = meta["kind"] == "group" and len(meta["pids"]) > 1
        if is_multi:
            lbl = "Collapse group" if meta["key"] in self.expanded else f"Expand ({len(meta['pids'])} processes)"
            items.append((lbl, lambda k=meta["key"]: self._toggle_group(k)))
            items.append(None)

        end_lbl = f"End all {len(meta['pids'])} tasks ({meta['name']})" if is_multi else f"End task ({meta['name']})"
        items.append((end_lbl, lambda m=meta: self._act_end_task(m)))
        items.append(("Open file location", lambda m=meta: self._act_open_location(m)))
        items.append(None)
        copy_lbl = "Copy app name" if is_multi else f"Copy PID ({meta['pids'][0]})"
        items.append((copy_lbl, lambda m=meta, multi=is_multi: self._act_copy(m, multi)))

        DarkMenu(self.root, items, event.x_root, event.y_root)

    def _act_end_task(self, meta):
        pids = meta["pids"]
        msg = (f"End all {len(pids)} processes for {meta['name']}?"
               if len(pids) > 1 else f"End process {meta['name']} (PID {pids[0]})?")
        if not messagebox.askyesno("End task", msg, parent=self.root):
            return
        killed, err = end_processes(pids)
        if err and killed == 0:
            messagebox.showerror("End task failed", err, parent=self.root)

    def _act_open_location(self, meta):
        exe = None
        for pid in meta["pids"]:
            exe = get_process_exe(pid)
            if exe:
                break
        if exe and os.path.exists(exe):
            subprocess.Popen(["explorer.exe", f"/select,{exe}"])
        else:
            messagebox.showinfo("Open file location",
                                f"File path unavailable for {meta['name']} (protected system process).",
                                parent=self.root)

    def _act_copy(self, meta, is_multi):
        val = meta["name"] if is_multi else str(meta["pids"][0])
        self.root.clipboard_clear()
        self.root.clipboard_append(val)

    # --- Tray & Mini Widget Show / Hide ---

    def hide_to_tray(self):
        SettingsPopup.close_active()
        DarkMenu.close_active()
        self._save_prefs()
        self._hidden = True
        self.root.withdraw()
        self.widget.set_main_visible(False)
        trim_working_set()

    def show_from_tray(self):
        self._hidden = False
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        self.widget.set_main_visible(True)
        self.refresh(force=True)

    def toggle_window(self):
        if self._hidden or self.root.state() in ("iconic", "withdrawn"):
            self.show_from_tray()
        else:
            self.hide_to_tray()

    def show_widget(self):
        self._widget_visible = True
        self.widget_btn.config(text="Hide widget")
        self.widget.set_main_visible(not self._hidden)
        if self.collector.snapshot:
            self.widget.update_stats(self.collector.snapshot)
        self.widget.show()
        self._save_prefs()

    def hide_widget(self):
        self._widget_visible = False
        self.widget_btn.config(text="Mini widget")
        self.widget.hide()
        self._save_prefs()

    def toggle_widget(self):
        if self._widget_visible:
            self.hide_widget()
        else:
            self.show_widget()

    def toggle_tray_metric(self, key):
        if key not in DEFAULT_TRAY_COLORS:
            return
        if key in self._tray_metrics:
            self._tray_metrics.remove(key)
        else:
            # Keep deterministic display order matching TRAY_METRICS
            order = {k: i for i, (k, _, _) in enumerate(TRAY_METRICS)}
            self._tray_metrics.append(key)
            self._tray_metrics.sort(key=lambda k: order[k])
        self._save_prefs()
        if self.collector.snapshot:
            self._update_tray(self.collector.snapshot)

    def set_tray_color(self, key, hex_color):
        if key in self._tray_colors:
            self._tray_colors[key] = hex_color
            self._save_prefs()
            if self.collector.snapshot:
                self._update_tray(self.collector.snapshot)

    def reset_tray_colors(self):
        self._tray_colors = dict(DEFAULT_TRAY_COLORS)
        self._save_prefs()
        if self.collector.snapshot:
            self._update_tray(self.collector.snapshot)

    def _update_tray(self, s):
        sens = s["sens"]
        ct, ch = sens["cpu_temp"], sens["cpu_hot"]
        gt, gh = sens["gpu_temp"], sens["gpu_hot"]
        t_parts = []
        if ct is not None:
            t_parts.append(f"CPU {ct:.0f}°C" + (f"/{ch:.0f}°C" if ch is not None and abs(ch - ct) >= 2 else ""))
        if gt is not None:
            t_parts.append(f"GPU {gt:.0f}°C" + (f" (Hotspot {gh:.0f}°C)" if gh is not None else ""))
        summary = f"CPU {s['cpu']:.0f}% · RAM {s['ram'].percent:.0f}% · GPU {s['gpu_pct']:.0f}%"
        if t_parts:
            summary += " | " + " · ".join(t_parts)

        if not self._tray_metrics:
            self.tray.sync([(1, f"systracker — {summary}", None, None)])
            return

        vals = {
            "cpu_temp": (f"{min(99, int(round(ct)))}" if ct is not None else "--",
                         f"CPU Temp: {ct:.0f}°C" if ct is not None else "CPU Temp: n/a"),
            "cpu": (f"{min(99, int(round(s['cpu'])))}", f"CPU Usage: {s['cpu']:.0f}%"),
            "ram": (f"{min(99, int(round(s['ram'].percent)))}", f"RAM Usage: {s['ram'].percent:.0f}%"),
            "gpu_temp": (f"{min(99, int(round(gt)))}" if gt is not None else "--",
                         f"GPU Core: {gt:.0f}°C" if gt is not None else "GPU Core: n/a"),
            "gpu_hot": (f"{min(99, int(round(gh)))}" if gh is not None else "--",
                        f"GPU Hotspot: {gh:.0f}°C" if gh is not None else "GPU Hotspot: n/a"),
            "gpu": (f"{min(99, int(round(s['gpu_pct'])))}", f"GPU Usage: {s['gpu_pct']:.0f}%"),
        }
        entries = []
        for key in self._tray_metrics:
            txt, head = vals[key]
            entries.append((_METRIC_UIDS[key], f"{head} | {summary}", txt, self._tray_colors[key]))
        self.tray.sync(entries)

    # --- Main Refresh ---

    def _build_display_rows(self, groups):
        getter = _SORT_GETTERS[self.sort_key]
        q = self._query
        if q:
            matched = [
                g for g in groups
                if q in g["key"] or any(q in str(ch["pid"]) for ch in g["children"])
            ]
            top_groups = sorted(matched, key=getter, reverse=True)[:MAX_SLOTS]
        else:
            top_groups = heapq.nlargest(TOP_GROUPS, groups, key=getter)

        display = []
        for rank, g in enumerate(top_groups):
            if len(display) >= MAX_SLOTS:
                break
            children = g["children"]
            cnt = len(children)
            is_exp = cnt > 1 and (g["key"] in self.expanded or (q and any(q in str(c["pid"]) for c in children)))
            prefix = ("▾ " if is_exp else "▸ ") if cnt > 1 else "   "
            name_col = f"{prefix}{g['name']} ({cnt})" if cnt > 1 else f"{prefix}{g['name']}"
            pid_col = f"{cnt} procs" if cnt > 1 else str(g["pid"])
            vals = (
                name_col, pid_col, f"{g['cpu']:.1f}%",
                f"{g['mem'] / 2**20:,.0f} MB", f"{g['gpu']:.1f}%",
                fmt_dur(g["age"]) if g["age"] is not None else "—",
            )
            tags = (f"top{rank}",) if (rank < len(HEAT) and not q) else ()
            meta = {"kind": "group", "key": g["key"], "name": g["name"],
                    "pids": [c["pid"] for c in children]}
            display.append((vals, tags, meta))

            if is_exp:
                for ch in sorted(children, key=getter, reverse=True):
                    if len(display) >= MAX_SLOTS:
                        break
                    cvals = (
                        f"      └  {ch['name']}", str(ch["pid"]), f"{ch['cpu']:.1f}%",
                        f"{ch['mem'] / 2**20:,.0f} MB", f"{ch['gpu']:.1f}%",
                        fmt_dur(ch["age"]) if ch["age"] is not None else "—",
                    )
                    cmeta = {"kind": "child", "key": g["key"], "name": ch["name"], "pids": [ch["pid"]]}
                    display.append((cvals, ("child",), cmeta))
        return display

    def refresh(self, graphs=True, force=False):
        s = self.collector.snapshot
        if not s:
            return
        seq = s["seq"]
        new_sample = seq != self._last_seq

        if new_sample:
            self._update_tray(s)
            if self._widget_visible:
                self.widget.update_stats(s)

        if self._hidden or (not force and self.root.state() == "iconic"):
            self._last_seq = seq
            return

        if self._paused and not force:
            self._last_seq = seq
            return

        view_key = (self.sort_key, self._query, frozenset(self.expanded))
        if not force and not new_sample and view_key == self._last_view:
            return
        self._last_seq = seq
        self._last_view = view_key

        if new_sample or force:
            sens, ram, io = s["sens"], s["ram"], s["io"]
            c = self.cards
            if graphs or force:
                c["CPU"].set_pct(s["cpu"], self.collector.hist["CPU"])
                c["Memory"].set_pct(ram.percent, self.collector.hist["Memory"])
                c["GPU"].set_pct(s["gpu_pct"], self.collector.hist["GPU"])

            ct, ch = sens["cpu_temp"], sens["cpu_hot"]
            if ct is not None and ch is not None and abs(ch - ct) >= 2.0:
                cpu_t_line = f"Core {ct:.0f} °C  ·  max {ch:.0f} °C"
            else:
                cpu_t_line = f"Core   {temp_str(ct)}"
            c["CPU"].set_line(0, cpu_t_line, temp_color(ch or ct))
            if ct is not None:
                cpu_sub = f"{NCPU} logical processors"
            elif self._admin:
                cpu_sub = "Install PawnIO for CPU temp"
            else:
                cpu_sub = "Run as admin for temperature"
            c["CPU"].set_line(1, cpu_sub)

            c["Memory"].set_line(0, f"In use   {ram.used / 2**30:.1f} / {ram.total / 2**30:.1f} GB", FG)
            c["Memory"].set_line(1, f"Available   {ram.available / 2**30:.1f} GB")

            gt, gh, gm = sens["gpu_temp"], sens["gpu_hot"], sens["gpu_mem_temp"]
            hot = gh or gt
            if gm is not None and gt is not None and gh is not None:
                gpu_t_line = f"Core {gt:.0f}° · Hotspot {gh:.0f}° · Mem {gm:.0f}°"
            else:
                gpu_t_line = f"Core {temp_str(gt)}  ·  Hotspot {temp_str(gh)}"
            c["GPU"].set_line(0, gpu_t_line, temp_color(hot))
            vram = (f"Dedicated   {sens['vram_used'] / 1024:.1f} / {sens['vram_total'] / 1024:.1f} GB"
                    if sens["vram_used"] is not None and sens["vram_total"] else "Dedicated   —")
            c["GPU"].set_line(1, vram)

            c["IO"].set_line(0, "Disk", SUB)
            c["IO"].set_line(1, f"Read {io['dr']:.1f} MB/s   ·   Write {io['dw']:.1f} MB/s", FG)
            c["IO"].set_line(2, "Network", SUB)
            c["IO"].set_line(3, f"Receive {io['nd'] * 8:.1f} Mbps   ·   Send {io['nu'] * 8:.1f} Mbps", FG)

        display = self._build_display_rows(s["groups"])
        tree_item = self.tree.item
        row_ids = self._row_ids
        row_cache = self._row_cache
        slot_meta = self._slot_meta
        n_disp = len(display)
        for i in range(MAX_SLOTS):
            if i < n_disp:
                vals, tags, meta = display[i]
                slot_meta[i] = meta
            else:
                vals, tags = _BLANK_ROW, ()
                slot_meta[i] = None
            entry = (vals, tags)
            if row_cache[i] != entry:
                row_cache[i] = entry
                tree_item(row_ids[i], values=vals, tags=tags)

        if time.perf_counter() >= self._toast_until:
            n_apps = len(s["groups"])
            if self._paused:
                status = "PAUSED — press Space to resume live updates"
                fg_col = WARN
            else:
                extra = f"  ·  filter '{self._query}'" if self._query else "  ·  Space to pause  ·  double-click to expand"
                status = f"{n_apps} apps ({s['proc_count']} processes)  ·  updated {s['ts']}{extra}"
                fg_col = SUB
            if status != self._last_status:
                self._last_status = status
                self.status.config(text=status, foreground=fg_col)

    def tick(self):
        self.refresh()
        self._after_id = self.root.after(POLL_UI_MS, self.tick)

    def close(self):
        SettingsPopup.close_active()
        DarkMenu.close_active()
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        self._save_prefs()
        self.collector.stop.set()
        self.collector.join(timeout=1.5)
        self.tray.stop()
        self.root.destroy()


def main():
    ensure_admin()
    mutex = acquire_single_instance()
    if not mutex:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on high-DPI screens
    except Exception:
        pass
    start_minimized = "--minimized" in sys.argv or "--tray" in sys.argv
    root = tk.Tk()
    App(root, start_minimized=start_minimized)
    root.mainloop()


if __name__ == "__main__":
    main()
