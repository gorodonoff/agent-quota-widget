"""Send a native notification through the Windows shell."""

import atexit
import ctypes
from ctypes import wintypes


class NotifyIconData(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD), ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD), ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


def show_notification(root, identifier: int, title: str, message: str) -> None:
    user = ctypes.windll.user32
    notify = ctypes.windll.shell32.Shell_NotifyIconW
    notify.argtypes = [wintypes.DWORD, ctypes.POINTER(NotifyIconData)]
    notify.restype = wintypes.BOOL
    user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user.GetAncestor.restype = wintypes.HWND
    user.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    user.LoadIconW.restype = wintypes.HICON

    add, modify, delete = 0, 1, 2
    icon, tip, info = 0x02, 0x04, 0x10
    information, respect_quiet_time = 0x01, 0x80
    data = NotifyIconData()
    data.cbSize = ctypes.sizeof(data)
    data.hWnd = user.GetAncestor(root.winfo_id(), 2)  # GA_ROOT
    data.uID = identifier
    data.uFlags = icon | tip
    data.hIcon = user.LoadIconW(None, 32512)  # IDI_APPLICATION
    data.szTip = "Agent Quotas"
    if not notify(add, ctypes.byref(data)):
        raise OSError("Windows could not register the notification icon.")

    data.uFlags = info
    data.szInfoTitle = title[:63]
    data.szInfo = message[:255]
    data.dwInfoFlags = information | respect_quiet_time
    if not notify(modify, ctypes.byref(data)):
        notify(delete, ctypes.byref(data))
        raise OSError("Windows rejected the notification.")
    root.after(120_000, lambda: notify(delete, ctypes.byref(data)))


def claim_widget_instance() -> bool:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create_mutex = kernel.CreateMutexW
    create_mutex.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    create_mutex.restype = wintypes.HANDLE
    close_handle = kernel.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    handle = create_mutex(None, False, r"Local\AgentQuotasWidget")
    error = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(error)
    if error == 183:  # ERROR_ALREADY_EXISTS
        close_handle(handle)
        return False
    atexit.register(close_handle, handle)
    return True


def focus_existing_window(title: str = "Agent Quotas") -> bool:
    user = ctypes.windll.user32
    user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user.FindWindowW.restype = wintypes.HWND
    user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user.ShowWindow.restype = wintypes.BOOL
    user.SetForegroundWindow.argtypes = [wintypes.HWND]
    user.SetForegroundWindow.restype = wintypes.BOOL

    hwnd = user.FindWindowW(None, title)
    if not hwnd:
        return False
    sw_show, sw_restore = 5, 9
    user.ShowWindow(hwnd, sw_show)
    user.ShowWindow(hwnd, sw_restore)
    user.SetForegroundWindow(hwnd)
    return True
