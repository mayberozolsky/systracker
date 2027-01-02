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

# Crisp 5x7 pixel font for taskbar badge (digits 0-9, degree, percent, dash)
_FONT_5X7 = {
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00110", "01000", "10000", "11111"),
    "3": ("01110", "10001", "00001", "00110", "00001", "10001", "01110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("00110", "01000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
    "°": ("010", "101", "010", "000", "000", "000", "000"),
    "%": ("10001", "00010", "00100", "01000", "10001", "00000", "00000"),
    "-": ("00000", "00000", "00000", "11111", "00000", "00000", "00000"),
}

BADGE_MODES = [
    ("auto", "Auto Temp (CPU / GPU)"),
    ("cpu_temp", "CPU Temperature"),
    ("gpu_temp", "GPU Core Temp"),
    ("gpu_hot", "GPU Hotspot Temp"),
    ("cpu", "CPU Usage %"),
    ("ram", "RAM Usage %"),
    ("icon", "App Icon Only"),
]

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


def _render_badge_icon(text, hex_color):
    """Render a 32x32 BGRA HICON with a dark rounded badge and crisp colored digits."""
    size = 32
    r = int(hex_color[1:3], 16)
    g = int(hex_color[3:5], 16)
    b = int(hex_color[5:7], 16)
    fg = bytes((b, g, r, 255))
    bg = bytes((38, 32, 27, 255))      # #1b2026 dark pill (legible on light & dark taskbars)
    border = bytes((78, 68, 58, 255))  # #3a444e subtle border

    buf = bytearray(size * size * 4)
    rad = 6.0
    for y in range(size):
        for x in range(size):
            dx = max(0.0, rad - x, x - (size - 1 - rad))
            dy = max(0.0, rad - y, y - (size - 1 - rad))
            dist = (dx * dx + dy * dy) ** 0.5
            if dist <= rad:
                i = (y * size + x) * 4
                buf[i:i + 4] = border if dist > rad - 1.4 else bg

    # Thin colored accent bar at the bottom of the pill
    for y in range(size - 4, size - 2):
        for x in range(4, size - 4):
            i = (y * size + x) * 4
            buf[i:i + 4] = fg

    glyphs = [_FONT_5X7.get(ch, _FONT_5X7["-"]) for ch in text[:3]]
    scale = 2 if sum(len(gl[0]) for gl in glyphs) * 2 + (len(glyphs) - 1) * 2 <= size - 4 else 1
    gap = 2 if scale == 2 else 1
    total_w = sum(len(gl[0]) * scale for gl in glyphs) + gap * max(0, len(glyphs) - 1)
    total_h = 7 * scale
    ox = max(1, (size - total_w) // 2)
    oy = max(1, (size - 4 - total_h) // 2)

    cx = ox
    for gl in glyphs:
        gw = len(gl[0])
        for ry, row in enumerate(gl):
            for rx, ch in enumerate(row):
                if ch == "1":
                    for sy in range(scale):
                        py = oy + ry * scale + sy
                        if 0 <= py < size:
                            for sx in range(scale):
                                px = cx + rx * scale + sx
                                if 0 <= px < size:
                                    i = (py * size + px) * 4
                                    buf[i:i + 4] = fg
        cx += gw * scale + gap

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
    """Windows notification area icon with live numeric badge, mini-widget toggle, and menu."""

    def __init__(self, tooltip, on_toggle, on_exit, icon_path=None,
                 on_toggle_widget=None, get_widget_visible=None,
                 on_badge_mode=None, get_badge_mode=None,
                 on_autostart=None, get_autostart=None):
        self._tooltip = tooltip[:127]
        self._on_toggle = on_toggle
        self._on_exit = on_exit
        self._icon_path = icon_path
        self._on_toggle_widget = on_toggle_widget
        self._get_widget_visible = get_widget_visible or (lambda: False)
        self._on_badge_mode = on_badge_mode
        self._get_badge_mode = get_badge_mode or (lambda: "auto")
        self._on_autostart = on_autostart
        self._get_autostart = get_autostart or (lambda: "off")

        self._hwnd = None
        self._base_icon = None
        self._base_owned = False
        self._dyn_icon = None
        self._badge_key = None
        self._nid = None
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
            if self._on_badge_mode:
                sub = user32.CreatePopupMenu()
                cur_mode = self._get_badge_mode()
                for idx, (key, label) in enumerate(BADGE_MODES, start=10):
                    flags = MF_STRING | (MF_CHECKED if key == cur_mode else 0)
                    user32.AppendMenuW(sub, flags, idx, label)
                user32.AppendMenuW(menu, MF_POPUP, sub, "Taskbar Badge")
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
            elif 10 <= cmd < 10 + len(BADGE_MODES) and self._on_badge_mode:
                self._on_badge_mode(BADGE_MODES[cmd - 10][0])
            elif 30 <= cmd < 30 + len(AUTOSTART_MODES) and self._on_autostart:
                self._on_autostart(AUTOSTART_MODES[cmd - 30][0])
            elif cmd == 99:
                self._on_exit()
        finally:
            # Destroying the parent popup menu also destroys its attached submenus.
            user32.DestroyMenu(menu)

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
                    if self._nid is not None:
                        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
                    if self._dyn_icon:
                        user32.DestroyIcon(self._dyn_icon)
                        self._dyn_icon = None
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
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = 1
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_TRAY
            nid.hIcon = self._base_icon
            nid.szTip = self._tooltip
            self._nid = nid
            shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        self._ready.set()

        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def update(self, tooltip, badge_text=None, badge_color=None):
        """Update tooltip and (only if changed) the live numeric taskbar icon."""
        if not self._hwnd or self._nid is None:
            return
        with self._lock:
            try:
                flags = NIF_TIP
                self._nid.szTip = tooltip[:127]
                key = (badge_text, badge_color)
                old_dyn = None
                if key != self._badge_key:
                    self._badge_key = key
                    if badge_text and badge_color:
                        new_icon = _render_badge_icon(badge_text, badge_color)
                        if new_icon:
                            old_dyn = self._dyn_icon
                            self._dyn_icon = new_icon
                            self._nid.hIcon = new_icon
                            flags |= NIF_ICON
                    else:
                        old_dyn = self._dyn_icon
                        self._dyn_icon = None
                        self._nid.hIcon = self._base_icon
                        flags |= NIF_ICON
                self._nid.uFlags = flags
                shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))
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
