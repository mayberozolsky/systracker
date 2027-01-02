"""systracker - lightweight live CPU / GPU / RAM / temps monitor for Windows.

Keys: c = sort by CPU, m = RAM, g = GPU, q = quit.
Run as administrator to get the CPU temperature.
"""
import ctypes
import ctypes.wintypes as wt
import gc
import glob
import heapq
import os
import re
import sys
import time

import psutil
import win32pdh

TOP_N = 20
NCPU = psutil.cpu_count() or 1

_PID_RE = re.compile(r"pid_(\d+)_")
_EPOCH_DIFF = 11644473600.0  # seconds between 1601-01-01 (Windows FILETIME) and 1970-01-01
_STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
_SYSTEM_PROCESS_INFORMATION = 5
_IS_64BIT = sys.maxsize > 2**32


def find_lhm_dir():
    """Locate LibreHardwareMonitorLib.dll across bundled libs/, PyInstaller, and system installs."""
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "libs"))
        candidates.append(meipass)
    base = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(base, "libs"))
    candidates.append(base)
    winget_root = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Packages")
    if os.path.isdir(winget_root):
        candidates.extend(glob.glob(os.path.join(winget_root, "LibreHardwareMonitor*")))
    candidates.extend([
        os.path.expandvars(r"%ProgramFiles%\LibreHardwareMonitor"),
        os.path.expandvars(r"%LOCALAPPDATA%\LibreHardwareMonitor"),
    ])
    for folder in candidates:
        if folder and os.path.isfile(os.path.join(folder, "LibreHardwareMonitorLib.dll")):
            return folder
    return None


def trim_working_set():
    """Run Python/.NET GC and ask Windows to page out cold init pages once."""
    try:
        gc.collect()
        if "clr" in sys.modules:
            from System import GC
            GC.Collect()
            GC.WaitForPendingFinalizers()
            GC.Collect()
        psapi = ctypes.WinDLL("psapi")
        psapi.EmptyWorkingSet.argtypes = [ctypes.c_void_p]
        k32 = ctypes.WinDLL("kernel32")
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi.EmptyWorkingSet(k32.GetCurrentProcess())
    except Exception:
        pass


class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [
        ("Length", wt.USHORT),
        ("MaximumLength", wt.USHORT),
        ("Buffer", ctypes.c_void_p),
    ]


class _SYSTEM_PROCESS_INFO(ctypes.Structure):
    _fields_ = [
        ("NextEntryOffset", wt.ULONG),
        ("NumberOfThreads", wt.ULONG),
        ("WorkingSetPrivateSize", ctypes.c_int64),
        ("HardFaultCount", wt.ULONG),
        ("NumberOfThreadsHighWatermark", wt.ULONG),
        ("CycleTime", ctypes.c_uint64),
        ("CreateTime", ctypes.c_int64),
        ("UserTime", ctypes.c_int64),
        ("KernelTime", ctypes.c_int64),
        ("ImageName", _UNICODE_STRING),
        ("BasePriority", wt.LONG),
        ("UniqueProcessId", ctypes.c_void_p),
        ("InheritedFromUniqueProcessId", ctypes.c_void_p),
        ("HandleCount", wt.ULONG),
        ("SessionId", wt.ULONG),
        ("UniqueProcessKey", ctypes.c_size_t),
        ("PeakVirtualSize", ctypes.c_size_t),
        ("VirtualSize", ctypes.c_size_t),
        ("PageFaultCount", wt.ULONG),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
    ]


_ntdll = ctypes.WinDLL("ntdll") if _IS_64BIT else None
_nt_buf = ctypes.create_string_buffer(256 * 1024) if _IS_64BIT else None


class Sensors:
    """Temperatures + GPU totals via LibreHardwareMonitorLib (optional).

    Caches hardware and sensor references once on init so each read() only
    updates the needed hardware nodes and reads 6 sensor values.
    """

    def __init__(self):
        self.computer = None
        self._hw_list = []
        self._sensors = {}
        self._cpu_core_sensors = []
        self.lhm_dir = find_lhm_dir()
        if not self.lhm_dir:
            return
        try:
            if self.lhm_dir not in sys.path:
                sys.path.append(self.lhm_dir)
            import clr  # pythonnet

            clr.AddReference("LibreHardwareMonitorLib")
            from LibreHardwareMonitor.Hardware import Computer, HardwareType, SensorType

            c = Computer()
            c.IsCpuEnabled = True
            c.IsGpuEnabled = True
            c.Open()
            self.computer = c

            gpu_types = (HardwareType.GpuAmd, HardwareType.GpuNvidia, HardwareType.GpuIntel)
            gpu_map = {
                (SensorType.Temperature, "GPU Core"): "gpu_temp",
                (SensorType.Temperature, "GPU Hot Spot"): "gpu_hot",
                (SensorType.Temperature, "GPU Memory"): "gpu_mem_temp",
                (SensorType.Load, "GPU Core"): "gpu_load",
                (SensorType.SmallData, "GPU Memory Used"): "vram_used",
                (SensorType.SmallData, "GPU Memory Total"): "vram_total",
            }
            cpu_fallback = None
            for hw in c.Hardware:
                hw_type = hw.HardwareType
                if hw_type != HardwareType.Cpu and hw_type not in gpu_types:
                    continue
                nodes = [hw] + list(hw.SubHardware)
                for node in nodes:
                    node.Update()
                    matched = False
                    for s in node.Sensors:
                        if hw_type == HardwareType.Cpu and s.SensorType == SensorType.Temperature:
                            name = s.Name
                            if name in ("Core (Tctl/Tdie)", "CPU Package"):
                                self._sensors["cpu_temp"] = s
                                matched = True
                            elif name in ("Core Max", "CCD Max", "CCD1 (Tdie)", "Core Average"):
                                if "cpu_hot" not in self._sensors or name in ("Core Max", "CCD Max"):
                                    self._sensors["cpu_hot"] = s
                                    matched = True
                            elif name.startswith("Core #") or name.startswith("CPU Core #"):
                                self._cpu_core_sensors.append(s)
                                matched = True
                            elif cpu_fallback is None:
                                cpu_fallback = (hw, node, s)
                        elif hw_type in gpu_types:
                            key = gpu_map.get((s.SensorType, s.Name))
                            if key and key not in self._sensors:
                                self._sensors[key] = s
                                matched = True
                    if matched:
                        if hw not in self._hw_list:
                            self._hw_list.append(hw)
                        if node not in self._hw_list:
                            self._hw_list.append(node)
            if "cpu_temp" not in self._sensors and cpu_fallback is not None:
                hw, node, s = cpu_fallback
                self._sensors["cpu_temp"] = s
                if hw not in self._hw_list:
                    self._hw_list.append(hw)
                if node not in self._hw_list:
                    self._hw_list.append(node)
        except Exception:
            self.computer = None
            self._hw_list = []
            self._sensors = {}
            self._cpu_core_sensors = []

    def read(self):
        d = {"cpu_temp": None, "cpu_hot": None, "gpu_temp": None, "gpu_hot": None,
             "gpu_mem_temp": None, "gpu_load": None, "vram_used": None, "vram_total": None}
        if not self._hw_list:
            return d
        try:
            for hw in self._hw_list:
                hw.Update()
            for key, s in self._sensors.items():
                v = s.Value
                if v is not None:
                    fv = float(v)
                    if key in ("cpu_temp", "cpu_hot") and fv <= 0:
                        continue
                    d[key] = fv
            if d["cpu_hot"] is None and self._cpu_core_sensors:
                vals = [float(s.Value) for s in self._cpu_core_sensors if s.Value is not None and float(s.Value) > 0]
                if vals:
                    d["cpu_hot"] = max(vals)
        except Exception:
            pass
        return d

    def close(self):
        try:
            if self.computer:
                self.computer.Close()
        except Exception:
            pass
        self.computer = None
        self._hw_list = []
        self._sensors = {}
        self._cpu_core_sensors = []


class GpuProc:
    """Per-process GPU % from the Windows 'GPU Engine' performance counters."""

    PATH = r"\GPU Engine(*)\Utilization Percentage"
    REOPEN_SEC = 15.0

    def __init__(self):
        self.query = self.counter = None
        self.created = 0.0
        self._pid_cache = {}
        self._open()

    def _open(self):
        try:
            if self.query:
                win32pdh.CloseQuery(self.query)
            self.query = win32pdh.OpenQuery()
            self.counter = win32pdh.AddCounter(self.query, self.PATH)
            win32pdh.CollectQueryData(self.query)  # prime rate counter
            self._pid_cache.clear()
        except Exception:
            self.query = self.counter = None
        self.created = time.perf_counter()

    def read(self):
        out = {}
        if not self.query:
            return out
        try:
            win32pdh.CollectQueryData(self.query)
            values = win32pdh.GetFormattedCounterArray(self.counter, win32pdh.PDH_FMT_DOUBLE)
            pid_cache = self._pid_cache
            for inst, val in values.items():
                if val <= 0.0:
                    continue
                pid = pid_cache.get(inst)
                if pid is None:
                    m = _PID_RE.search(inst)
                    pid = int(m.group(1)) if m else -1
                    pid_cache[inst] = pid
                if pid > 0:
                    prev = out.get(pid, 0.0)
                    tot = prev + val
                    out[pid] = 100.0 if tot > 100.0 else tot
        except Exception:
            pass
        # Reopen after reading so new GPU processes are picked up on the next tick without dropping a frame.
        if time.perf_counter() - self.created > self.REOPEN_SEC:
            self._open()
        return out

    def close(self):
        try:
            if self.query:
                win32pdh.CloseQuery(self.query)
        except Exception:
            pass
        self.query = self.counter = None


def fmt_dur(sec):
    sec = int(max(0, sec))
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d}d {h:02d}h"
    if h:
        return f"{h}h {m:02d}m"
    return f"{m}m {s:02d}s"


def _collect_procs_nt(cache, gpu):
    """Fast single-syscall Windows process snapshot via NtQuerySystemInformation."""
    global _nt_buf
    ret_len = wt.ULONG(0)
    while True:
        st = _ntdll.NtQuerySystemInformation(
            _SYSTEM_PROCESS_INFORMATION, _nt_buf, len(_nt_buf), ctypes.byref(ret_len)
        ) & 0xFFFFFFFF
        if st == _STATUS_INFO_LENGTH_MISMATCH:
            _nt_buf = ctypes.create_string_buffer(max(ret_len.value + 65536, len(_nt_buf) * 2))
            continue
        if st != 0:
            raise OSError(f"NtQuerySystemInformation failed: 0x{st:08x}")
        break

    now_wall = time.time()
    now_mono = time.perf_counter()
    prev_mono = cache.get("_t")
    dt = (now_mono - prev_mono) if prev_mono is not None else 0.0
    inv_scale = (100.0 / (dt * NCPU)) if dt > 1e-3 else 0.0

    prev_procs = cache.get("_p") or {}
    new_procs = {}
    rows = []
    base = ctypes.addressof(_nt_buf)
    off = 0
    from_addr = _SYSTEM_PROCESS_INFO.from_address
    wstring_at = ctypes.wstring_at
    gpu_get = gpu.get

    while True:
        info = from_addr(base + off)
        pid = info.UniqueProcessId or 0
        if pid != 0:
            ct_raw = info.CreateTime
            key = (pid, ct_raw)
            cpu_t = (info.UserTime + info.KernelTime) * 1e-7
            prev = prev_procs.get(key)
            if prev is not None:
                name, ct_sec, prev_cpu_t = prev
                if inv_scale:
                    cpu = (cpu_t - prev_cpu_t) * inv_scale
                    if cpu < 0.0:
                        cpu = 0.0
                    elif cpu > 100.0:
                        cpu = 100.0
                else:
                    cpu = 0.0
            else:
                if info.ImageName.Buffer and info.ImageName.Length:
                    name = wstring_at(info.ImageName.Buffer, info.ImageName.Length // 2)
                else:
                    name = "System" if pid == 4 else "?"
                ct_sec = (ct_raw * 1e-7 - _EPOCH_DIFF) if ct_raw else None
                cpu = 0.0
            new_procs[key] = (name, ct_sec, cpu_t)
            rows.append({
                "pid": pid,
                "name": name,
                "cpu": cpu,
                "mem": info.WorkingSetSize,
                "gpu": gpu_get(pid, 0.0),
                "age": (now_wall - ct_sec) if ct_sec is not None else None,
            })
        nxt = info.NextEntryOffset
        if not nxt:
            break
        off += nxt

    cache["_t"] = now_mono
    cache["_p"] = new_procs
    return rows


def _collect_procs_psutil(cache, gpu):
    """Portable psutil fallback if NtQuerySystemInformation is unavailable."""
    now, rows, seen = time.time(), [], set()
    for p in psutil.process_iter(["pid", "name", "memory_info", "create_time"]):
        pid = p.info["pid"]
        if pid == 0:
            continue
        seen.add(pid)
        proc = cache.setdefault(pid, p)
        try:
            cpu = proc.cpu_percent(None) / NCPU
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        mi = p.info["memory_info"]
        rows.append({
            "pid": pid, "name": p.info["name"] or "?", "cpu": cpu,
            "mem": mi.rss if mi else 0, "gpu": gpu.get(pid, 0.0),
            "age": now - p.info["create_time"] if p.info["create_time"] else None,
        })
    for pid in list(cache):
        if pid not in seen:
            del cache[pid]
    return rows


def collect_procs(cache, gpu):
    if _ntdll is not None:
        try:
            return _collect_procs_nt(cache, gpu)
        except Exception:
            pass
    return _collect_procs_psutil(cache, gpu)


def group_procs(rows):
    """Group processes by image name (like Windows Task Manager)."""
    groups = {}
    for r in rows:
        key = r["name"].lower()
        g = groups.get(key)
        if g is None:
            groups[key] = {
                "key": key,
                "name": r["name"],
                "pid": r["pid"],
                "cpu": r["cpu"],
                "mem": r["mem"],
                "gpu": r["gpu"],
                "age": r["age"],
                "children": [r],
            }
        else:
            g["cpu"] = min(100.0, g["cpu"] + r["cpu"])
            g["mem"] += r["mem"]
            g["gpu"] = min(100.0, g["gpu"] + r["gpu"])
            if r["age"] is not None and (g["age"] is None or r["age"] > g["age"]):
                g["age"] = r["age"]
            g["children"].append(r)
    return list(groups.values())


def get_process_exe(pid):
    """Return executable path for a PID, or None if unavailable."""
    try:
        return psutil.Process(pid).exe()
    except Exception:
        return None


def end_processes(pids):
    """Terminate one or more PIDs; returns (killed_count, error_message_or_None)."""
    killed, last_err = 0, None
    for pid in pids:
        try:
            psutil.Process(pid).terminate()
            killed += 1
        except psutil.NoSuchProcess:
            killed += 1
        except Exception as e:
            last_err = str(e)
    return killed, last_err


# --- Terminal UI (rich is imported lazily so the GUI never pays its import/RAM cost) ---

SORT_LABELS = {"cpu": "CPU", "mem": "RAM", "gpu": "GPU"}
TOP_ROW_STYLES = ["bold bright_red", "bold dark_orange", "bold yellow"]
TOP_MARKS = ["▶ ", "▶ ", "▶ "]


def pct_style(v):
    return "green" if v < 50 else "yellow" if v < 80 else "red"


def temp_text(v):
    from rich.text import Text
    if v is None:
        return Text("n/a", style="dim")
    return Text(f"{v:.0f}°C", style="green" if v < 60 else "yellow" if v < 80 else "red")


def bar(v, width=20):
    from rich.text import Text
    filled = int(round(v / 100 * width))
    return Text("█" * filled + "░" * (width - filled), style=pct_style(v))


def _box(title, color, lines):
    from rich.panel import Panel
    from rich.text import Text
    t = Text()
    for i, part in enumerate(lines):
        if i:
            t.append("\n")
        t.append_text(part if isinstance(part, Text) else Text(part))
    return Panel(t, title=Text(f" {title} ", style=f"bold {color}"), border_style=color,
                 padding=(0, 1))


def _pct_line(v):
    from rich.text import Text
    return Text.assemble((f"{v:5.1f}% ", f"bold {pct_style(v)}"), bar(v, 14))


def header(cpu, ram, sens, gpu_pct, disk_r, disk_w, net_d, net_u):
    from rich.table import Table
    from rich.text import Text
    cpu_t = sens["cpu_temp"]
    cpu_box = _box("CPU", "bright_blue", [
        _pct_line(cpu),
        Text.assemble("temp ", temp_text(cpu_t)),
        Text("run as admin for temp", style="dim") if cpu_t is None else Text(""),
    ])
    ram_box = _box("RAM", "magenta", [
        _pct_line(ram.percent),
        f"{ram.used / 2**30:.1f} / {ram.total / 2**30:.1f} GB",
        f"free {ram.available / 2**30:.1f} GB",
    ])
    g = sens["gpu_load"] if sens["gpu_load"] is not None else gpu_pct
    vram = (f"VRAM {sens['vram_used'] / 1024:.1f} / {sens['vram_total'] / 1024:.1f} GB"
            if sens["vram_used"] is not None and sens["vram_total"] else "VRAM n/a")
    gpu_box = _box("GPU", "green", [
        _pct_line(g),
        Text.assemble("core ", temp_text(sens["gpu_temp"]),
                      "  hot ", temp_text(sens["gpu_hot"])),
        vram,
    ])
    io_box = _box("DISK / NET  MB/s", "yellow", [
        f"disk R {disk_r:5.1f}  W {disk_w:5.1f}",
        f"net  ↓ {net_d:5.2f}  ↑ {net_u:5.2f}",
        "",
    ])
    grid = Table.grid(expand=True, padding=(0, 1))
    for _ in range(4):
        grid.add_column(ratio=1)
    grid.add_row(cpu_box, ram_box, gpu_box, io_box)
    return grid


def proc_table(rows, sort_key):
    from rich.table import Table
    from rich.text import Text
    tbl = Table(expand=True, header_style="bold magenta",
                title=Text.assemble(f"Top {TOP_N} apps  —  sorted by ",
                                    (f" {SORT_LABELS[sort_key]} ▼ ", "bold black on cyan")))
    active = "bold black on cyan"
    tbl.add_column("Name", ratio=3, no_wrap=True)
    tbl.add_column("PID / Count", justify="right")
    for key, title in (("cpu", "CPU %"), ("mem", "RAM"), ("gpu", "GPU %")):
        if key == sort_key:
            tbl.add_column(f"▼ {title}", justify="right", header_style=active)
        else:
            tbl.add_column(title, justify="right")
    tbl.add_column("Running for", justify="right")
    for i, r in enumerate(rows):
        top = i < len(TOP_ROW_STYLES)
        cnt = len(r["children"]) if "children" in r else 1
        label = f"{r['name']} ({cnt})" if cnt > 1 else r["name"]
        pid_col = f"{cnt} procs" if cnt > 1 else str(r["pid"])
        cpu_txt, gpu_txt = f"{r['cpu']:.1f}", f"{r['gpu']:.1f}"
        tbl.add_row(
            (TOP_MARKS[i] + label) if top else "  " + label, pid_col,
            cpu_txt if top else Text(cpu_txt, style=pct_style(r["cpu"] * 2)),
            f"{r['mem'] / 2**20:,.0f} MB",
            gpu_txt if top else Text(gpu_txt, style=pct_style(r["gpu"])),
            fmt_dur(r["age"]) if r["age"] is not None else "—",
            style=TOP_ROW_STYLES[i] if top else None,
        )
    return tbl


def footer(sort_key):
    from rich.text import Text
    t = Text(" Sort: ", style="dim")
    for key, label in (("cpu", "[c] CPU"), ("mem", "[m] RAM"), ("gpu", "[g] GPU")):
        t.append(f" {label} ", style="bold black on cyan" if key == sort_key else "dim")
        t.append(" ")
    t.append("  |   [q] quit   |   refresh 1s", style="dim")
    return t


def disable_quickedit():
    """Stop mouse clicks from freezing the console (QuickEdit selection pauses output)."""
    try:
        k32 = ctypes.windll.kernel32
        h = k32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        mode = ctypes.c_uint32()
        if k32.GetConsoleMode(h, ctypes.byref(mode)):
            # clear ENABLE_QUICK_EDIT_MODE (0x40), set ENABLE_EXTENDED_FLAGS (0x80)
            k32.SetConsoleMode(h, (mode.value & ~0x40) | 0x80)
    except Exception:
        pass


def main():
    import msvcrt
    from rich.console import Group
    from rich.live import Live

    disable_quickedit()
    sensors, gpu_proc = Sensors(), GpuProc()
    trim_working_set()
    cache, sort_key = {}, "cpu"
    psutil.cpu_percent(None)
    disk0, net0, t0 = psutil.disk_io_counters(), psutil.net_io_counters(), time.perf_counter()
    collect_procs(cache, {})  # prime per-process CPU counters
    time.sleep(0.5)
    snap = None

    def poll():
        nonlocal disk0, net0, t0, snap
        now = time.perf_counter()
        dt = max(now - t0, 1e-3)
        disk, net = psutil.disk_io_counters(), psutil.net_io_counters()
        mb = 2**20
        dr = (disk.read_bytes - disk0.read_bytes) / mb / dt if disk else 0
        dw = (disk.write_bytes - disk0.write_bytes) / mb / dt if disk else 0
        nd = (net.bytes_recv - net0.bytes_recv) / mb / dt
        nu = (net.bytes_sent - net0.bytes_sent) / mb / dt
        disk0, net0, t0 = disk, net, now

        gpu = gpu_proc.read()
        rows = group_procs(collect_procs(cache, gpu))
        sens = sensors.read()
        gpu_total = min(100.0, sum(gpu.values())) if gpu else 0.0
        snap = (psutil.cpu_percent(None), psutil.virtual_memory(), sens, gpu_total, dr, dw, nd, nu, rows)

    def render():
        cpu, ram, sens, gpu_total, dr, dw, nd, nu, rows = snap
        top = heapq.nlargest(TOP_N, rows, key=lambda r: r[sort_key])
        return Group(header(cpu, ram, sens, gpu_total, dr, dw, nd, nu),
                     proc_table(top, sort_key), footer(sort_key))

    try:
        poll()
        with Live(render(), screen=True, auto_refresh=False) as live:
            next_tick = time.perf_counter() + 1.0
            while True:
                sort_changed = False
                while msvcrt.kbhit():
                    k = msvcrt.getwch().lower()
                    if k == "q":
                        return
                    if k in "cmg":
                        sort_key = {"c": "cpu", "m": "mem", "g": "gpu"}[k]
                        sort_changed = True
                now = time.perf_counter()
                if now >= next_tick:
                    poll()
                    live.update(render(), refresh=True)
                    next_tick = now + 1.0
                elif sort_changed:
                    live.update(render(), refresh=True)
                time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        gpu_proc.close()
        sensors.close()


if __name__ == "__main__":
    main()
