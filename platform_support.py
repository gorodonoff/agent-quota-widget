"""Cross-platform helpers for Windows 11, macOS, and Linux."""

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile


_POSIX_LOCK_HANDLE = None


def config_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "AgentQuotas"


def preferences_path() -> Path:
    return config_dir() / "preferences.json"


def readings_cache_path() -> Path:
    return config_dir() / "last_readings.json"


def error_log_path() -> Path:
    return config_dir() / "last_error.log"


def focus_existing_instance(title: str = "Agent Quotas") -> bool:
    if sys.platform != "win32":
        return False
    try:
        from windows_notification import focus_existing_window

        return focus_existing_window(title)
    except Exception:
        return False


def load_theme(path: Path | None = None) -> str:
    target = path or preferences_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "light"
    theme = data.get("theme") if isinstance(data, dict) else None
    return theme if theme in ("light", "dark") else "light"


def save_theme(theme: str, path: Path | None = None) -> None:
    if theme not in ("light", "dark"):
        return
    target = path or preferences_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as pending:
            temporary = Path(pending.name)
            try:
                json.dump({"theme": theme}, pending, indent=2)
                pending.write("\n")
                pending.close()
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
    except OSError:
        pass


def _escape_applescript(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def show_desktop_notification(root, identifier: int, title: str, message: str) -> None:
    if sys.platform == "win32":
        from windows_notification import show_notification

        show_notification(root, identifier, title, message)
        return
    if sys.platform == "darwin":
        osascript = shutil.which("osascript")
        if not osascript:
            raise OSError("macOS osascript is unavailable.")
        script = f'display notification "{_escape_applescript(message)}" with title "{_escape_applescript(title)}"'
        result = subprocess.run([osascript, "-e", script], capture_output=True, text=True, timeout=10)
        if result.returncode != 0:
            raise OSError("macOS rejected the notification.")
        return
    notify_send = shutil.which("notify-send")
    if not notify_send:
        raise OSError("Linux 'notify-send' is not installed.")
    result = subprocess.run([notify_send, "--app-name=Agent Quotas", title, message],
                            capture_output=True, text=True, timeout=10)
    if result.returncode != 0:
        raise OSError("Linux notification daemon rejected the notification.")


def claim_instance() -> bool:
    global _POSIX_LOCK_HANDLE
    if sys.platform == "win32":
        from windows_notification import claim_widget_instance

        return claim_widget_instance()
    try:
        import fcntl
    except ImportError:
        return True
    lock_file = config_dir() / ".instance.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_file.open("a+", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return False
    _POSIX_LOCK_HANDLE = handle
    return True


def launch_in_terminal(command: list[str]) -> None:
    if sys.platform == "win32":
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        subprocess.Popen(["cmd.exe", "/k", *command], creationflags=flags)
        return
    if sys.platform == "darwin":
        osascript = shutil.which("osascript")
        if not osascript:
            raise OSError("macOS osascript is unavailable.")
        cmd_str = _escape_applescript(shlex.join(command))
        subprocess.Popen([
            osascript,
            "-e", f'tell application "Terminal" to do script "{cmd_str}"',
            "-e", 'tell application "Terminal" to activate',
        ])
        return
    terminals = (
        ("x-terminal-emulator", ["-e"]),
        ("gnome-terminal", ["--"]),
        ("konsole", ["-e"]),
        ("xfce4-terminal", ["-e"]),
        ("kitty", []),
        ("alacritty", ["-e"]),
        ("xterm", ["-e"]),
    )
    for binary, prefix in terminals:
        path = shutil.which(binary)
        if path:
            subprocess.Popen([path, *prefix, *command])
            return
    raise OSError("No supported terminal emulator found on PATH.")


def apply_window_chrome(root, dark: bool) -> None:
    """Sync Windows 11 dark/light title bar when available."""
    if sys.platform != "win32":
        return
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetAncestor(root.winfo_id(), 2)  # GA_ROOT
        if not hwnd:
            return
        value = wintypes.BOOL(1 if dark else 0)
        dwm_set = ctypes.windll.dwmapi.DwmSetWindowAttribute
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (Win11 / Win10 1903+)
            if dwm_set(hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                break
    except Exception:
        pass


def enable_dpi_awareness() -> None:
    """Enable Per-Monitor DPI awareness on Windows before Tk initializes."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


def center_window_over_parent_win32(dialog, parent) -> bool:
    """Center a visible Windows Toplevel directly over its parent's Win32 rectangle."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        parent_hwnd = user32.GetAncestor(parent.winfo_id(), 2)
        dialog_hwnd = user32.GetAncestor(dialog.winfo_id(), 2)
        if not parent_hwnd or not dialog_hwnd:
            return False
        parent_rect = wintypes.RECT()
        dialog_rect = wintypes.RECT()
        if not user32.GetWindowRect(parent_hwnd, ctypes.byref(parent_rect)):
            return False
        if not user32.GetWindowRect(dialog_hwnd, ctypes.byref(dialog_rect)):
            return False
        parent_w = parent_rect.right - parent_rect.left
        parent_h = parent_rect.bottom - parent_rect.top
        dialog_w = dialog_rect.right - dialog_rect.left
        dialog_h = dialog_rect.bottom - dialog_rect.top
        x = parent_rect.left + (parent_w - dialog_w) // 2
        y = parent_rect.top + (parent_h - dialog_h) // 2
        flags = 0x0001 | 0x0004 | 0x0010  # SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
        return bool(user32.SetWindowPos(dialog_hwnd, 0, x, y, 0, 0, flags))
    except Exception:
        return False
