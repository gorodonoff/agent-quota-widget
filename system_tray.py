"""Cross-platform system tray / menu bar icon with OS and backend detection."""

import atexit
from collections.abc import Callable
import ctypes
from ctypes import wintypes
from importlib.util import find_spec
import io
import os
from pathlib import Path
import struct
import sys
from threading import Event, Thread

from platform_support import config_dir


_SHORT_NAMES = {
    "Codex": "Codex",
    "Claude Code": "Claude",
    "Google Antigravity": "AGY",
}


def detect_tray_backend(platform: str | None = None) -> str:
    """Detect the best available system tray backend for the current OS."""
    plat = platform or sys.platform
    if plat == "win32":
        return "win32"
    if plat == "darwin":
        if find_spec("pystray") is not None and find_spec("PIL") is not None:
            return "pystray"
        return "none"
    if (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and (
        find_spec("pystray") is not None and find_spec("PIL") is not None
    ):
        return "pystray"
    return "none"


def build_tray_ico_bytes() -> bytes:
    """Generate a crisp 32x32 rounded slate icon with three quota bars as ICO bytes."""
    size = 32
    bars = (
        (range(7, 11), range(16, 25), (0xF8, 0x8C, 0x81, 0xFF)),   # BGRA #818CF8
        (range(14, 18), range(11, 25), (0xF8, 0xBD, 0x38, 0xFF)),  # BGRA #38BDF8
        (range(21, 25), range(7, 25), (0xFF, 0xFF, 0xFF, 0xFF)),   # BGRA #FFFFFF
    )
    bg = (0x3B, 0x29, 0x1E, 0xFF)    # BGRA #1E293B
    edge = (0x55, 0x41, 0x33, 0xFF)  # BGRA #334155

    def inside_rounded_square(x: int, y: int, margin: int, radius: int) -> bool:
        left, right = margin, size - 1 - margin
        if x < left or x > right or y < left or y > right:
            return False
        dx = max(left + radius - x, 0, x - (right - radius))
        dy = max(left + radius - y, 0, y - (right - radius))
        return dx * dx + dy * dy <= radius * radius

    xor_rows = []
    and_rows = []
    # ICO DIB pixels are stored bottom-up
    for y in range(size - 1, -1, -1):
        mask_word = 0
        for x in range(size):
            if not inside_rounded_square(x, y, 1, 7):
                xor_rows.append(b"\x00\x00\x00\x00")
                mask_word |= 1 << (31 - x)
                continue
            pixel = bg if inside_rounded_square(x, y, 2, 6) else edge
            for xs, ys, bar_bgra in bars:
                if x in xs and y in ys:
                    pixel = bar_bgra
                    break
            xor_rows.append(bytes(pixel))
        and_rows.append(struct.pack(">I", mask_word))

    bmp_header = struct.pack(
        "<IIIHHIIIIII",
        40,             # biSize
        size,           # biWidth
        size * 2,       # biHeight (XOR + AND)
        1,              # biPlanes
        32,             # biBitCount
        0,              # biCompression (BI_RGB)
        size * size * 4,
        0, 0, 0, 0,
    )
    image_data = bmp_header + b"".join(xor_rows) + b"".join(and_rows)
    icon_dir = struct.pack("<HHH", 0, 1, 1)
    dir_entry = struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(image_data), 6 + 16)
    return icon_dir + dir_entry + image_data


def ensure_tray_ico() -> Path:
    bundled = Path(__file__).resolve().parent / "assets" / "agent-quotas.ico"
    if bundled.is_file():
        return bundled
    path = config_dir() / "tray_icon.ico"
    data = build_tray_ico_bytes()
    try:
        if path.is_file() and path.stat().st_size == len(data):
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except OSError:
        pass
    return path


_AGY_SHORT_GROUPS = {
    "Gemini Models": "AGY Gemini",
    "Third-party models (Claude / GPT)": "AGY Claude/GPT",
}


def format_tray_tooltip(readings) -> str:
    """Build a concise <=127-char multiline hover tooltip with short and weekly quotas."""
    buckets: dict[str, dict[str, float]] = {}
    for reading in readings or ():
        if getattr(reading, "error", None) or not getattr(reading, "windows", None):
            continue
        for window in reading.windows:
            group, sep, tail = window.label.rpartition(" / ")
            if reading.source == "Google Antigravity" and sep:
                label = _AGY_SHORT_GROUPS.get(group, f"AGY {group[:8]}")
            else:
                label = _SHORT_NAMES.get(reading.source, reading.source)
                tail = window.label
            slot = buckets.setdefault(label, {})
            low = tail.casefold()
            if any(token in low for token in ("5-hour", "hour", "min", "session")):
                slot.setdefault("short", window.used_percent)
            elif any(token in low for token in ("7-day", "day", "weekly", "week")):
                if "weekly" not in slot or "all models" in low:
                    slot["weekly"] = window.used_percent
            else:
                slot.setdefault("other", window.used_percent)
    lines = []
    for label, slot in buckets.items():
        parts = []
        if "short" in slot:
            parts.append(f"{slot['short']:g}%")
        if "weekly" in slot:
            parts.append(f"{slot['weekly']:g}% wk")
        if not parts and "other" in slot:
            parts.append(f"{slot['other']:g}%")
        if parts:
            lines.append(f"{label}: {' / '.join(parts)}")
    if not lines:
        return "Agent Quotas"
    return ("Agent Quotas\n" + "\n".join(lines))[:127]


if sys.platform == "win32":
    _LRESULT = ctypes.c_ssize_t
    _WNDPROC = ctypes.WINFUNCTYPE(_LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    class _TRAYICONDATA(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", ctypes.c_byte * 16),
            ("hBalloonIcon", wintypes.HICON),
        ]


class _Win32Tray:
    WM_APP = 0x8000
    TRAY_CALLBACK = WM_APP + 1
    WM_NULL = 0x0000
    WM_CLOSE = 0x0010
    WM_DESTROY = 0x0002
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205
    WM_CONTEXTMENU = 0x007B
    NIM_ADD = 0
    NIM_MODIFY = 1
    NIM_DELETE = 2
    NIF_MESSAGE = 0x01
    NIF_ICON = 0x02
    NIF_TIP = 0x04
    CMD_OPEN = 1001
    CMD_REFRESH = 1002
    CMD_QUIT = 1003

    def __init__(self, on_toggle: Callable[[], None], on_refresh: Callable[[], None],
                 on_quit: Callable[[], None]):
        self._on_toggle = on_toggle
        self._on_refresh = on_refresh
        self._on_quit = on_quit
        self._hwnd = None
        self._hicon = None
        self._ready = Event()
        self._started = False
        self._stopped = False
        self._wndproc_ref = None
        self._thread = Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3)
        atexit.register(self.stop)

    @property
    def active(self) -> bool:
        return self._started and not self._stopped

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = _LRESULT
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(_TRAYICONDATA)]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL

        hinst = kernel32.GetModuleHandleW(None)
        class_name = f"AgentQuotasTray_{os.getpid()}"

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == self.TRAY_CALLBACK:
                event = lparam & 0xFFFF
                if event in (self.WM_LBUTTONUP, self.WM_LBUTTONDBLCLK):
                    self._on_toggle()
                elif event in (self.WM_RBUTTONUP, self.WM_CONTEXTMENU):
                    self._show_menu(hwnd)
                return 0
            if msg == self.WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == self.WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_ref = _WNDPROC(wndproc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = class_name
        user32.RegisterClassExW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(
            0, class_name, "AgentQuotasTray", 0, 0, 0, 0, 0, None, None, hinst, None
        )
        if not hwnd:
            self._ready.set()
            return
        self._hwnd = hwnd

        ico_path = ensure_tray_ico()
        hicon = None
        if ico_path.is_file():
            user32.LoadImageW.argtypes = [
                wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                ctypes.c_int, ctypes.c_int, wintypes.UINT,
            ]
            user32.LoadImageW.restype = wintypes.HANDLE
            hicon = user32.LoadImageW(None, str(ico_path), 1, 32, 32, 0x0010)
        if not hicon:
            user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
            user32.LoadIconW.restype = wintypes.HICON
            hicon = user32.LoadIconW(None, 32512)
        self._hicon = hicon

        data = self._icon_data("Agent Quotas")
        data.uFlags = self.NIF_MESSAGE | self.NIF_ICON | self.NIF_TIP
        self._started = bool(shell32.Shell_NotifyIconW(self.NIM_ADD, ctypes.byref(data)))
        self._ready.set()
        if not self._started:
            return

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _icon_data(self, tooltip: str) -> "_TRAYICONDATA":
        data = _TRAYICONDATA()
        data.cbSize = ctypes.sizeof(_TRAYICONDATA)
        data.hWnd = self._hwnd
        data.uID = 1
        data.uCallbackMessage = self.TRAY_CALLBACK
        data.hIcon = self._hicon
        data.szTip = tooltip[:127]
        return data

    def _show_menu(self, hwnd) -> None:
        user32 = ctypes.windll.user32
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        user32.AppendMenuW.restype = wintypes.BOOL
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.TrackPopupMenu.argtypes = [
            wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
        ]
        user32.TrackPopupMenu.restype = ctypes.c_int
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        user32.DestroyMenu.restype = wintypes.BOOL

        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            user32.AppendMenuW(menu, 0x0000, self.CMD_OPEN, "Open Agent Quotas")
            user32.AppendMenuW(menu, 0x0000, self.CMD_REFRESH, "Refresh now")
            user32.AppendMenuW(menu, 0x0800, 0, None)  # MF_SEPARATOR
            user32.AppendMenuW(menu, 0x0000, self.CMD_QUIT, "Quit")
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            cmd = user32.TrackPopupMenu(menu, 0x0100 | 0x0002 | 0x0020, pt.x, pt.y, 0, hwnd, None)
            user32.PostMessageW(hwnd, self.WM_NULL, 0, 0)
            if cmd == self.CMD_OPEN:
                self._on_toggle()
            elif cmd == self.CMD_REFRESH:
                self._on_refresh()
            elif cmd == self.CMD_QUIT:
                self._on_quit()
        finally:
            user32.DestroyMenu(menu)

    def update_tooltip(self, text: str) -> None:
        if not self.active or not self._hwnd:
            return
        data = self._icon_data(text)
        data.uFlags = self.NIF_TIP
        try:
            ctypes.windll.shell32.Shell_NotifyIconW(self.NIM_MODIFY, ctypes.byref(data))
        except Exception:
            pass

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        if self._hwnd:
            try:
                data = self._icon_data("")
                ctypes.windll.shell32.Shell_NotifyIconW(self.NIM_DELETE, ctypes.byref(data))
            except Exception:
                pass
            try:
                ctypes.windll.user32.PostMessageW(self._hwnd, self.WM_CLOSE, 0, 0)
            except Exception:
                pass


class _PystrayTray:
    def __init__(self, on_toggle: Callable[[], None], on_refresh: Callable[[], None],
                 on_quit: Callable[[], None]):
        from PIL import Image
        import pystray

        image = Image.open(io.BytesIO(build_tray_ico_bytes()))
        menu = pystray.Menu(
            pystray.MenuItem("Open Agent Quotas", lambda _icon, _item: on_toggle(), default=True),
            pystray.MenuItem("Refresh now", lambda _icon, _item: on_refresh()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", lambda _icon, _item: on_quit()),
        )
        self._icon = pystray.Icon("agent-quotas", image, "Agent Quotas", menu=menu)
        self._icon.run_detached()
        self._stopped = False
        atexit.register(self.stop)

    @property
    def active(self) -> bool:
        return not self._stopped

    def update_tooltip(self, text: str) -> None:
        if not self._stopped:
            try:
                self._icon.title = text[:127]
            except Exception:
                pass

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        try:
            self._icon.stop()
        except Exception:
            pass


class _NullTray:
    active = False

    def update_tooltip(self, _text: str) -> None:
        pass

    def stop(self) -> None:
        pass


class SystemTray:
    def __init__(self, backend: str, impl):
        self.backend = backend
        self._impl = impl

    @property
    def active(self) -> bool:
        return self._impl.active

    def update_tooltip(self, text: str) -> None:
        self._impl.update_tooltip(text)

    def stop(self) -> None:
        self._impl.stop()


def start_tray(on_toggle: Callable[[], None], on_refresh: Callable[[], None],
               on_quit: Callable[[], None]) -> SystemTray:
    backend = detect_tray_backend()
    try:
        if backend == "win32":
            impl = _Win32Tray(on_toggle, on_refresh, on_quit)
            if impl.active:
                return SystemTray("win32", impl)
        elif backend == "pystray":
            return SystemTray("pystray", _PystrayTray(on_toggle, on_refresh, on_quit))
    except Exception:
        pass
    return SystemTray("none", _NullTray())
