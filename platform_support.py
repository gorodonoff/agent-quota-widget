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
APP_USER_MODEL_ID = "gorodonoff.AgentQuotas"
DEFAULT_REFRESH_MINUTES = 3
MIN_REFRESH_MINUTES = 1
MAX_REFRESH_MINUTES = 1440
DEFAULT_TILE_ORDER = ("codex", "claude", "agy_gemini", "agy_third_party")


def app_asset_path(filename: str) -> Path:
    return Path(__file__).resolve().parent / "assets" / filename


def set_windows_app_id(app_id: str = APP_USER_MODEL_ID) -> None:
    """Assign a dedicated Windows AppUserModelID so the taskbar uses our icon."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception:
        pass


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


def _load_preferences(path: Path | None = None) -> dict:
    target = path or preferences_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_preferences(updates: dict, path: Path | None = None) -> bool:
    target = path or preferences_path()
    data = _load_preferences(target)
    data.update(updates)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as pending:
            temporary = Path(pending.name)
            try:
                json.dump(data, pending, indent=2)
                pending.write("\n")
                pending.close()
                temporary.replace(target)
                return True
            finally:
                temporary.unlink(missing_ok=True)
    except OSError:
        return False


def load_theme(path: Path | None = None) -> str:
    theme = _load_preferences(path).get("theme")
    return theme if theme in ("light", "dark") else "light"


def save_theme(theme: str, path: Path | None = None) -> None:
    if theme not in ("light", "dark"):
        return
    _save_preferences({"theme": theme}, path)


def load_refresh_minutes(path: Path | None = None, default: int = DEFAULT_REFRESH_MINUTES) -> int:
    value = _load_preferences(path).get("refresh_minutes")
    if type(value) is int and MIN_REFRESH_MINUTES <= value <= MAX_REFRESH_MINUTES:
        return value
    return default


def save_refresh_minutes(minutes: int, path: Path | None = None) -> bool:
    if type(minutes) is not int or not (MIN_REFRESH_MINUTES <= minutes <= MAX_REFRESH_MINUTES):
        return False
    return _save_preferences({"refresh_minutes": minutes}, path)


def normalize_tile_order(order, known_ids=DEFAULT_TILE_ORDER) -> list[str]:
    valid = tuple(known_ids)
    valid_set = set(valid)
    result: list[str] = []
    if isinstance(order, (list, tuple)):
        for item in order:
            if isinstance(item, str) and item in valid_set and item not in result:
                result.append(item)
    for item in valid:
        if item not in result:
            result.append(item)
    return result


def normalize_hidden_tiles(hidden, known_ids=DEFAULT_TILE_ORDER) -> list[str]:
    valid_set = set(known_ids)
    result: list[str] = []
    if isinstance(hidden, (list, tuple, set)):
        for item in hidden:
            if isinstance(item, str) and item in valid_set and item not in result:
                result.append(item)
    return result


def load_tile_layout(path: Path | None = None, known_ids=DEFAULT_TILE_ORDER) -> tuple[list[str], list[str]]:
    prefs = _load_preferences(path)
    return (
        normalize_tile_order(prefs.get("tile_order"), known_ids=known_ids),
        normalize_hidden_tiles(prefs.get("hidden_tiles"), known_ids=known_ids),
    )


def save_tile_layout(
    order: list[str],
    hidden: list[str],
    path: Path | None = None,
    known_ids=DEFAULT_TILE_ORDER,
) -> bool:
    return _save_preferences(
        {
            "tile_order": normalize_tile_order(order, known_ids=known_ids),
            "hidden_tiles": normalize_hidden_tiles(hidden, known_ids=known_ids),
        },
        path,
    )


def virtual_screen_bounds(root=None) -> tuple[int, int, int, int]:
    """Return (left, top, right, bottom) across all active displays."""
    if sys.platform == "win32":
        try:
            user32 = ctypes.windll.user32
            left = int(user32.GetSystemMetrics(76))    # SM_XVIRTUALSCREEN
            top = int(user32.GetSystemMetrics(77))     # SM_YVIRTUALSCREEN
            width = int(user32.GetSystemMetrics(78))   # SM_CXVIRTUALSCREEN
            height = int(user32.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
            if width > 0 and height > 0:
                return (left, top, left + width, top + height)
        except Exception:
            pass
    if root is not None:
        try:
            return (0, 0, int(root.winfo_screenwidth()), int(root.winfo_screenheight()))
        except Exception:
            pass
    return (0, 0, 1920, 1080)


def validate_window_state(
    state,
    bounds: tuple[int, int, int, int] | None = None,
) -> dict:
    """Validate saved window geometry and topmost flag, dropping off-screen coordinates."""
    if not isinstance(state, dict):
        return {}
    topmost = state.get("topmost") if type(state.get("topmost")) is bool else False
    result: dict = {"topmost": topmost}
    w = state.get("width")
    h = state.get("height")
    x = state.get("x")
    y = state.get("y")
    if (
        type(w) is int and type(h) is int and type(x) is int and type(y) is int
        and w >= 320 and h >= 220
    ):
        if bounds is not None:
            left, top, right, bottom = bounds
            avail_w = max(320, right - left)
            avail_h = max(220, bottom - top)
            w = min(w, avail_w)
            h = min(h, avail_h)
            if not (x + w >= left + 80 and x <= right - 80 and y >= top - 10 and y <= bottom - 40):
                return result
        result.update({"width": w, "height": h, "x": x, "y": y})
    return result


def load_window_state(path: Path | None = None) -> dict:
    return validate_window_state(_load_preferences(path).get("window"))


def save_window_state(state: dict, path: Path | None = None) -> bool:
    cleaned = validate_window_state(state)
    if not cleaned:
        return False
    existing = _load_preferences(path).get("window")
    merged = dict(existing) if isinstance(existing, dict) else {}
    merged.update(cleaned)
    return _save_preferences({"window": validate_window_state(merged)}, path)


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


def apply_window_icon_win32(root, ico_path: Path) -> bool:
    """Apply small titlebar and big taskbar/Alt+Tab HICONs directly via Win32 WM_SETICON."""
    if sys.platform != "win32" or not ico_path.is_file():
        return False
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetAncestor(root.winfo_id(), 2)  # GA_ROOT
        if not hwnd:
            return False
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.SendMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.SendMessageW.restype = ctypes.c_ssize_t

        image_icon = 1
        lr_loadfromfile = 0x00000010
        wm_seticon = 0x0080
        path_str = str(ico_path)
        h_small = user32.LoadImageW(None, path_str, image_icon, 16, 16, lr_loadfromfile)
        h_big = user32.LoadImageW(None, path_str, image_icon, 48, 48, lr_loadfromfile)
        if not h_big:
            h_big = user32.LoadImageW(None, path_str, image_icon, 32, 32, lr_loadfromfile)
        if h_small:
            user32.SendMessageW(hwnd, wm_seticon, 0, h_small)
        if h_big:
            user32.SendMessageW(hwnd, wm_seticon, 1, h_big)
        root._win_hicons = (h_small, h_big)
        return bool(h_small or h_big)
    except Exception:
        return False


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _resolve_windows_pythonw() -> str:
    candidate = Path(sys.executable).with_name("pythonw.exe")
    if candidate.is_file():
        return str(candidate)
    found = shutil.which("pythonw.exe")
    return found or sys.executable


def _resolve_posix_python() -> str:
    if sys.executable and Path(sys.executable).exists():
        return sys.executable
    return shutil.which("python3") or shutil.which("python") or "python3"


def install_desktop_shortcut(
    *,
    desktop: bool = False,
    script_path: Path | None = None,
    base_dir: Path | None = None,
    platform: str | None = None,
) -> list[Path]:
    """Create a native OS application launcher shortcut with the custom app icon."""
    plat = platform or sys.platform
    script = (script_path or (Path(__file__).resolve().parent / "quota_widget.py")).resolve()
    repo_dir = script.parent
    ico_path = repo_dir / "assets" / "agent-quotas.ico"
    png_path = repo_dir / "assets" / "agent-quotas.png"
    created: list[Path] = []

    if plat == "win32":
        pythonw = _resolve_windows_pythonw()
        start_dir = base_dir or (
            Path(os.environ.get("APPDATA") or Path.home())
            / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        )
        targets = [start_dir / "Agent Quotas.lnk"]
        if desktop:
            targets.append((Path.home() / "Desktop") / "Agent Quotas.lnk")
        for link_path in targets:
            link_path.parent.mkdir(parents=True, exist_ok=True)
            lines = [
                "$ws = New-Object -ComObject WScript.Shell",
                f"$sc = $ws.CreateShortcut({_ps_quote(str(link_path))})",
                f"$sc.TargetPath = {_ps_quote(pythonw)}",
                f"$sc.Arguments = {_ps_quote(f'\"{script}\"')}",
                f"$sc.WorkingDirectory = {_ps_quote(str(repo_dir))}",
                "$sc.Description = 'Agent Quotas subscription dashboard'",
            ]
            if ico_path.is_file():
                lines.append(f"$sc.IconLocation = {_ps_quote(f'{ico_path},0')}")
            lines.append("$sc.Save()")
            subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "; ".join(lines)],
                check=True,
                capture_output=True,
                text=True,
                timeout=20,
            )
            created.append(link_path)
        return created

    if plat == "darwin":
        apps_dir = base_dir or (Path.home() / "Applications")
        bundle = apps_dir / "Agent Quotas.app"
        macos_dir = bundle / "Contents" / "MacOS"
        res_dir = bundle / "Contents" / "Resources"
        macos_dir.mkdir(parents=True, exist_ok=True)
        res_dir.mkdir(parents=True, exist_ok=True)

        python_bin = _resolve_posix_python()
        launcher = macos_dir / "AgentQuotas"
        launcher.write_text(
            f"#!/usr/bin/env bash\nexec {shlex.quote(python_bin)} {shlex.quote(str(script))} \"$@\"\n",
            encoding="utf-8",
        )
        try:
            launcher.chmod(0o755)
        except OSError:
            pass

        if png_path.is_file():
            shutil.copy2(png_path, res_dir / "agent-quotas.png")

        plist = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0">\n<dict>\n'
            '  <key>CFBundleName</key><string>Agent Quotas</string>\n'
            '  <key>CFBundleDisplayName</key><string>Agent Quotas</string>\n'
            f'  <key>CFBundleIdentifier</key><string>{APP_USER_MODEL_ID}</string>\n'
            '  <key>CFBundleVersion</key><string>1.0</string>\n'
            '  <key>CFBundlePackageType</key><string>APPL</string>\n'
            '  <key>CFBundleExecutable</key><string>AgentQuotas</string>\n'
            '  <key>CFBundleIconFile</key><string>agent-quotas.png</string>\n'
            '</dict>\n</plist>\n'
        )
        (bundle / "Contents" / "Info.plist").write_text(plist, encoding="utf-8")
        created.append(bundle)
        return created

    apps_dir = base_dir or (
        Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
        / "applications"
    )
    apps_dir.mkdir(parents=True, exist_ok=True)
    desktop_file = apps_dir / "agent-quotas.desktop"
    python_bin = _resolve_posix_python()
    icon_value = str(png_path) if png_path.is_file() else "utilities-system-monitor"
    desktop_file.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Agent Quotas\n"
        "Comment=Cross-platform AI subscription quota dashboard\n"
        f"Exec={shlex.quote(python_bin)} {shlex.quote(str(script))}\n"
        f"Path={repo_dir}\n"
        f"Icon={icon_value}\n"
        "Terminal=false\n"
        "StartupWMClass=AgentQuotas\n"
        "Categories=Utility;Development;\n",
        encoding="utf-8",
    )
    try:
        desktop_file.chmod(0o755)
    except OSError:
        pass
    created.append(desktop_file)
    return created
