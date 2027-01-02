"""Zero-dependency Windows system tray icon with Core Temp-style live numeric badge.

Renders crisp color-coded digits (e.g. '52°', '38°', '14%') directly into a 32x32
Win32 HICON via CreateIconIndirect (no Pillow / pystray required) and destroys old
HICON handles on every update so there are zero GDI leaks.
"""
import ctypes
import ctypes.wintypes as wt
import os
import threading

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_USER = 0x0400
WM_TRAY = WM_USER + 20
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205

NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100
MF_STRING = 0x0000
MF_CHECKED = 0x0008
MF_POPUP = 0x0010
MF_SEPARATOR = 0x0800
IDI_APPLICATION = 32512
BI_RGB = 0
DIB_RGB_COLORS = 0

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

# Crisp 7x13 bold 2px-stroke pixel font tailored for native 16x16 Windows tray icons (zero downscaling blur)
_FONT_7X13 = {
    "0": (
        "0111110",
        "1111111",
        "1100011",
        "1100011",
        "1100011",
        "1100011",
        "1100011",
        "1100011",
        "1100011",
        "1100011",
        "1100011",
        "1111111",
        "0111110",
    ),
    "1": (
        "0001100",
        "0011100",
        "0111100",
        "0001100",
        "0001100",
        "0001100",
        "0001100",
        "0001100",
        "0001100",
        "0001100",
        "0001100",
        "0111111",
        "0111111",
    ),
    "2": (
        "0111110",
        "1111111",
        "1100011",
        "0000011",
        "0000110",
        "0001100",
        "0011000",
        "0110000",
        "1100000",
        "1100000",
        "1100000",
        "1111111",
        "1111111",
    ),
    "3": (
        "0111110",
        "1111111",
        "1100011",
        "0000011",
        "0000011",
        "0011110",
        "0011110",
        "0000011",
        "0000011",
        "0000011",
        "1100011",
        "1111111",
        "0111110",
    ),
    "4": (
        "0001110",
        "0011110",
        "0110110",
        "1100110",
        "1100110",
        "1100110",
        "1111111",
        "1111111",
        "0000110",
        "0000110",
        "0000110",
        "0000110",
        "0000110",
    ),
    "5": (
        "1111111",
        "1111111",
        "1100000",
        "1100000",
        "1111110",
        "1111111",
        "0000011",
        "0000011",
        "0000011",
        "0000011",
        "1100011",
        "1111111",
        "0111110",
    ),
    "6": (
        "0011110",
        "0111110",
        "1100000",
        "1100000",
        "1100000",
        "1111110",
        "1111111",
        "1100011",
        "1100011",
        "1100011",
        "1100011",
        "1111111",
        "0111110",
    ),
    "7": (
        "1111111",
        "1111111",
        "0000011",
        "0000011",
        "0000110",
        "0000110",
        "0001100",
        "0001100",
        "0011000",
        "0011000",
        "0011000",
        "0011000",
        "0011000",
    ),
    "8": (
        "0111110",
        "1111111",
        "1100011",
        "1100011",
        "1100011",
        "0111110",
        "0111110",
        "1100011",
        "1100011",
        "1100011",
        "1100011",
        "1111111",
        "0111110",
    ),
    "9": (
        "0111110",
        "1111111",
        "1100011",
        "1100011",
        "1100011",
        "1111111",
        "0111111",
        "0000011",
        "0000011",
        "0000011",
        "0000110",
        "0111110",
        "0111100",
    ),
    "-": (
        "0000000",
        "0000000",
        "0000000",
        "0000000",
        "0000000",
        "1111110",
        "1111110",
        "0000000",
        "0000000",
        "0000000",
        "0000000",
        "0000000",
        "0000000",
    ),
}

# Multi-icon taskbar metrics: (key, display_label, default_rgb_hex)
TRAY_METRICS = [
    ("cpu_temp", "CPU Temp", "#4cc2ff"),
    ("cpu", "CPU %", "#6ef07a"),
    ("ram", "RAM %", "#c08bff"),
    ("gpu_temp", "GPU Core", "#2dd4bf"),
    ("gpu_hot", "GPU Hotspot", "#ff9f43"),
    ("gpu", "GPU %", "#f472b6"),
]
DEFAULT_TRAY_COLORS = {k: col for k, _, col in TRAY_METRICS}

AUTOSTART_MODES = [
    ("off", "Off"),
    ("normal", "Normal Window"),
    ("minimized", "Minimized to Tray"),
]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HANDLE),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("hWnd", wt.HWND),
        ("uID", wt.UINT),
        ("uFlags", wt.UINT),
        ("uCallbackMessage", wt.UINT),
        ("hIcon", wt.HICON),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", wt.DWORD),
        ("dwStateMask", wt.DWORD),
        ("szInfo", ctypes.c_wchar * 256),
        ("uVersion", wt.UINT),
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", wt.DWORD),
        ("guidItem", ctypes.c_ubyte * 16),
        ("hBalloonIcon", wt.HICON),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wt.BOOL),
        ("xHotspot", wt.DWORD),
        ("yHotspot", wt.DWORD),
        ("hbmMask", wt.HBITMAP),
        ("hbmColor", wt.HBITMAP),
    ]


user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HMODULE

user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wt.ATOM
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
user32.CreateWindowExW.restype = wt.HWND
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.DestroyWindow.argtypes = [wt.HWND]
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.CreatePopupMenu.restype = wt.HMENU
user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.TrackPopupMenu.argtypes = [
    wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, ctypes.c_void_p
]
user32.DestroyMenu.argtypes = [wt.HMENU]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
user32.LoadIconW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
user32.LoadIconW.restype = wt.HICON
user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
user32.LoadImageW.restype = wt.HANDLE
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
user32.CreateIconIndirect.restype = wt.HICON
user32.DestroyIcon.argtypes = [wt.HICON]

gdi32.CreateDIBSection.argtypes = [
    wt.HDC, ctypes.POINTER(BITMAPINFOHEADER), wt.UINT,
    ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD,
]
gdi32.CreateDIBSection.restype = wt.HBITMAP
gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, wt.UINT, wt.UINT, ctypes.c_void_p]
gdi32.CreateBitmap.restype = wt.HBITMAP
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]

shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wt.BOOL
shell32.ExtractIconExW.argtypes = [
    wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(wt.HICON), ctypes.POINTER(wt.HICON), wt.UINT
]
shell32.ExtractIconExW.restype = wt.UINT


def _render_badge_bgra(text, hex_color, size=None):
    """Build raw BGRA pixel buffer for Core Temp-style big bold taskbar digits.

    Renders directly at the Windows system small-icon size (e.g. 16x16 at 100% DPI,
    24x24 at 150% DPI) with no border or unit symbol so the 2 digits fill the slot.
    """
    if size is None:
        size = max(16, min(64, user32.GetSystemMetrics(49) or 16))  # SM_CXSMICON
    r = int(hex_color[1:3], 16)
    g = int(hex_color[3:5], 16)
    b = int(hex_color[5:7], 16)
    fg = bytes((b, g, r, 255))
    shadow = bytes((10, 10, 10, 235))  # crisp dark shadow so digits pop on light & dark taskbars

    # Keep only digits/dashes (max 2 chars so each digit gets full 7x13 bold width)
    clean = "".join(ch for ch in str(text) if ch in _FONT_7X13)[:2] or "--"
    glyphs = [_FONT_7X13[ch] for ch in clean]

    # Compose on a crisp 16x16 master bitmap (7 + 2 + 7 = 16 px wide, 13 px tall)
    base = 16
    fg_mask = [[False] * base for _ in range(base)]
    gap = 2
    total_w = len(glyphs) * 7 + gap * max(0, len(glyphs) - 1)
    ox = max(0, (base - total_w) // 2)
    oy = 1  # y = 1..13 (leaves 1px top & 2px bottom for drop shadow)

    cx = ox
    for gl in glyphs:
        for ry, row in enumerate(gl):
            py = oy + ry
            for rx, ch in enumerate(row):
                if ch == "1":
                    px = cx + rx
                    if 0 <= px < base and 0 <= py < base:
                        fg_mask[py][px] = True
        cx += 7 + gap

    buf16 = bytearray(base * base * 4)
    # Draw subtle 1px drop-shadow first (offset +1, +1)
    for y in range(base):
        for x in range(base):
            if fg_mask[y][x]:
                sx, sy = x + 1, y + 1
                if sx < base and sy < base and not fg_mask[sy][sx]:
                    i = (sy * base + sx) * 4
                    buf16[i:i + 4] = shadow
    # Draw bright bold foreground digits
    for y in range(base):
        for x in range(base):
            if fg_mask[y][x]:
                i = (y * base + x) * 4
                buf16[i:i + 4] = fg

    if size == base:
        return size, buf16

    # Crisp nearest-neighbor scale for high-DPI taskbars (20x20, 24x24, 32x32)
    buf = bytearray(size * size * 4)
    for y in range(size):
        sy = (y * base) // size
        for x in range(size):
            sx = (x * base) // size
            si = (sy * base + sx) * 4
            di = (y * size + x) * 4
            buf[di:di + 4] = buf16[si:si + 4]
    return size, buf


def _render_badge_icon(text, hex_color):
    """Render native-DPI BGRA HICON for the Windows taskbar notification area."""
    size, buf = _render_badge_bgra(text, hex_color)
    bmi = BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.biWidth = size
    bmi.biHeight = -size  # top-down DIB
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = BI_RGB

    bits = ctypes.c_void_p()
    hbm_color = gdi32.CreateDIBSection(None, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
    if not hbm_color:
        return None
    ctypes.memmove(bits, (ctypes.c_ubyte * len(buf)).from_buffer(buf), len(buf))
    hbm_mask = gdi32.CreateBitmap(size, size, 1, 1, None)
    ii = ICONINFO(True, 0, 0, hbm_mask, hbm_color)
    hicon = user32.CreateIconIndirect(ctypes.byref(ii))
    gdi32.DeleteObject(hbm_color)
    if hbm_mask:
        gdi32.DeleteObject(hbm_mask)
    return hicon


class TrayIcon:
    """Windows notification area manager supporting multiple simultaneous live metric icons."""

    def __init__(self, tooltip, on_toggle, on_exit, icon_path=None,
                 on_toggle_widget=None, get_widget_visible=None,
                 on_toggle_metric=None, get_tray_metrics=None,
                 on_autostart=None, get_autostart=None):
        self._tooltip = tooltip[:127]
        self._on_toggle = on_toggle
        self._on_exit = on_exit
        self._icon_path = icon_path
        self._on_toggle_widget = on_toggle_widget
        self._get_widget_visible = get_widget_visible or (lambda: False)
        self._on_toggle_metric = on_toggle_metric
        self._get_tray_metrics = get_tray_metrics or (lambda: [])
        self._on_autostart = on_autostart
        self._get_autostart = get_autostart or (lambda: "off")

        self._hwnd = None
        self._base_icon = None
        self._base_owned = False
        self._icons = {}  # uid -> {"nid": NOTIFYICONDATAW, "hicon": HICON, "key": (txt, col), "tip": str}
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(2.0)

    def _load_base_icon(self):
        if self._icon_path and os.path.isfile(self._icon_path):
            h = user32.LoadImageW(None, self._icon_path, 1, 32, 32, 0x0010)
            if h:
                self._base_owned = True
                return h
        exe = os.path.expandvars(r"%SystemRoot%\System32\taskmgr.exe")
        small = (wt.HICON * 1)()
        if os.path.isfile(exe) and shell32.ExtractIconExW(exe, 0, None, small, 1) > 0 and small[0]:
            self._base_owned = True
            return small[0]
        return user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))

    def _show_menu(self, hwnd):
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            user32.AppendMenuW(menu, MF_STRING, 1, "Show / Hide systracker")
            if self._on_toggle_widget:
                flags = MF_STRING | (MF_CHECKED if self._get_widget_visible() else 0)
                user32.AppendMenuW(menu, flags, 2, "Corner Mini Widget")
            if self._on_toggle_metric:
                sub = user32.CreatePopupMenu()
                active = set(self._get_tray_metrics())
                for idx, (key, label, _col) in enumerate(TRAY_METRICS, start=10):
                    flags = MF_STRING | (MF_CHECKED if key in active else 0)
                    user32.AppendMenuW(sub, flags, idx, label)
                user32.AppendMenuW(menu, MF_POPUP, sub, "Taskbar Icons")
            if self._on_autostart:
                sub_auto = user32.CreatePopupMenu()
                cur_auto = self._get_autostart()
                for idx, (key, label) in enumerate(AUTOSTART_MODES, start=30):
                    flags = MF_STRING | (MF_CHECKED if key == cur_auto else 0)
                    user32.AppendMenuW(sub_auto, flags, idx, label)
                user32.AppendMenuW(menu, MF_POPUP, sub_auto, "Start with Windows")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, 99, "Exit")

            pt = wt.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            cmd = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD, pt.x, pt.y, 0, hwnd, None)
            user32.PostMessageW(hwnd, 0, 0, 0)
            if cmd == 1:
                self._on_toggle()
            elif cmd == 2 and self._on_toggle_widget:
                self._on_toggle_widget()
            elif 10 <= cmd < 10 + len(TRAY_METRICS) and self._on_toggle_metric:
                self._on_toggle_metric(TRAY_METRICS[cmd - 10][0])
            elif 30 <= cmd < 30 + len(AUTOSTART_MODES) and self._on_autostart:
                self._on_autostart(AUTOSTART_MODES[cmd - 30][0])
            elif cmd == 99:
                self._on_exit()
        finally:
            user32.DestroyMenu(menu)

    def _add_icon_locked(self, uid, tip, text, color):
        hicon = _render_badge_icon(text, color) if (text and color) else self._base_icon
        if not hicon:
            hicon = self._base_icon
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = uid
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = hicon
        nid.szTip = tip[:127]
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        self._icons[uid] = {"nid": nid, "hicon": hicon, "key": (text, color), "tip": tip[:127]}

    def _remove_icon_locked(self, uid):
        info = self._icons.pop(uid, None)
        if not info:
            return
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(info["nid"]))
        if info["hicon"] and info["hicon"] != self._base_icon:
            user32.DestroyIcon(info["hicon"])

    def _run(self):
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"SystrackerTray_{id(self)}"

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == WM_TRAY:
                ev = lparam & 0xFFFF
                if ev == WM_LBUTTONUP:
                    self._on_toggle()
                elif ev == WM_RBUTTONUP:
                    self._show_menu(hwnd)
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                with self._lock:
                    for uid in list(self._icons):
                        self._remove_icon_locked(uid)
                    if self._base_owned and self._base_icon:
                        user32.DestroyIcon(self._base_icon)
                        self._base_icon = None
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc = WNDPROC(wndproc)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(0, cls_name, cls_name, 0, 0, 0, 0, 0, None, None, hinst, None)
        self._hwnd = hwnd
        self._base_icon = self._load_base_icon()
        if hwnd:
            with self._lock:
                self._add_icon_locked(1, self._tooltip, None, None)
        self._ready.set()

        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def sync(self, entries):
        """Sync active taskbar icons to `entries`: list of (uid, tooltip, text_or_None, color_or_None)."""
        if not self._hwnd:
            return
        if not entries:
            entries = [(1, self._tooltip, None, None)]
        wanted = {e[0] for e in entries}
        with self._lock:
            try:
                for uid in list(self._icons):
                    if uid not in wanted:
                        self._remove_icon_locked(uid)
                for uid, tip, text, color in entries:
                    tip_s = tip[:127]
                    info = self._icons.get(uid)
                    if info is None:
                        self._add_icon_locked(uid, tip_s, text, color)
                        continue
                    key = (text, color)
                    icon_changed = key != info["key"]
                    tip_changed = tip_s != info["tip"]
                    if not icon_changed and not tip_changed:
                        continue
                    nid = info["nid"]
                    flags = 0
                    old_dyn = None
                    if tip_changed:
                        nid.szTip = tip_s
                        info["tip"] = tip_s
                        flags |= NIF_TIP
                    if icon_changed:
                        new_icon = _render_badge_icon(text, color) if (text and color) else self._base_icon
                        if not new_icon:
                            new_icon = self._base_icon
                        if info["hicon"] and info["hicon"] != self._base_icon:
                            old_dyn = info["hicon"]
                        nid.hIcon = new_icon
                        info["hicon"] = new_icon
                        info["key"] = key
                        flags |= NIF_ICON
                    nid.uFlags = flags
                    shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
                    if old_dyn:
                        user32.DestroyIcon(old_dyn)
            except Exception:
                pass

    def stop(self):
        if self._hwnd:
            try:
                user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
                self._thread.join(timeout=1.5)
            except Exception:
                pass
            self._hwnd = None
