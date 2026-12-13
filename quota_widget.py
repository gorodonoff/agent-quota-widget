"""Read subscription quota windows from the locally signed-in Windows clients."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import count
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile
from threading import Thread
from time import monotonic
import traceback
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from notification_channels import (
    CHANNEL_LABELS, CHANNEL_ORDER, channels_path, default_channels, enabled_channel_names,
    load_channels, save_channels, send_external_channel,
)
from platform_support import (
    DEFAULT_REFRESH_MINUTES, app_asset_path, apply_window_chrome,
    apply_window_icon_win32, claim_instance, enable_dpi_awareness,
    error_log_path, focus_existing_instance, install_desktop_shortcut,
    launch_in_terminal, load_refresh_minutes, load_theme, load_tile_layout,
    load_window_state, readings_cache_path, save_refresh_minutes, save_theme,
    save_tile_layout, save_window_state, set_windows_app_id,
    show_desktop_notification, validate_window_state, virtual_screen_bounds,
)
from quota_alerts import AlertRule, load_rules, save_rules, settings_path
from system_tray import format_tray_tooltip, start_tray


CODEX_TIMEOUT = 30
CLI_TIMEOUT = 30
REFRESH_MINUTES = DEFAULT_REFRESH_MINUTES
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _hidden_subprocess_kwargs() -> dict:
    """Return platform-specific kwargs to suppress child console windows on Windows."""
    if sys.platform != "win32":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    return {"creationflags": NO_WINDOW, "startupinfo": startupinfo}
CLAUDE_WINDOW = re.compile(
    r"^(Current (?:session|week)(?: \([\w /+.-]+\))?):\s*(\d{1,3}(?:\.\d+)?)% used"
    r"(?:(?:\s*·\s*[^·\r\n]+)*?\s*·\s*resets\s+([^·\r\n]{1,100})(?:\s*·\s*[^·\r\n]+)*"
    r"|(?:\s*·\s*[^·\r\n]+)*)$",
    re.IGNORECASE,
)
AGY_WINDOWS = {"Weekly Limit Remaining": "Weekly", "Five Hour Limit Remaining": "5-hour"}
AGY_GROUP_ORDER = {"Gemini Models": 0, "Third-party models (Claude / GPT)": 1}


def window_sort_key(window: Window) -> tuple[int, int, str]:
    """Sort shorter quota windows (5-hour / session) before longer ones (7-day / weekly)."""
    _, _, short = window.label.rpartition(" / ")
    name = short.strip().casefold()
    if match := re.fullmatch(r"(\d+)\s*min", name):
        return (0, int(match[1]), name)
    if match := re.fullmatch(r"(\d+)-hour", name):
        return (1, int(match[1]), name)
    if name == "current session":
        return (1, 5, name)
    if match := re.fullmatch(r"(\d+)-day", name):
        return (2, int(match[1]), name)
    if name == "weekly":
        return (2, 7, name)
    if name.startswith("current week"):
        return (2, 7 if "all models" in name else 8, name)
    return (3, 0, name)


@dataclass(frozen=True)
class Window:
    label: str
    percent: float
    basis: str
    reset: str | None
    reset_at: datetime | None = None
    key: str | None = None

    @property
    def used_percent(self) -> float:
        if self.basis == "remaining":
            return float(Decimal(100) - Decimal(str(self.percent)))
        return self.percent

    @property
    def alert_key(self) -> str:
        return self.key or self.label


@dataclass(frozen=True)
class Reading:
    source: str
    checked_at: datetime
    windows: tuple[Window, ...] = ()
    error: str | None = None


class SourceError(Exception):
    """An error safe to display without exposing CLI diagnostics or account metadata."""


def parse_codex(reply: dict) -> tuple[Window, ...]:
    windows = []
    rate_limits = reply.get("rateLimits") or {}
    for key in ("primary", "secondary"):
        value = rate_limits.get(key) or {}
        percent = value.get("usedPercent")
        if type(percent) not in (int, float) or not 0 <= percent <= 100:
            continue
        minutes = value.get("windowDurationMins")
        label = f"{minutes} min" if type(minutes) is int and minutes > 0 else key.title()
        if type(minutes) is int and minutes > 0 and minutes % 1440 == 0:
            label = f"{minutes // 1440}-day"
        elif type(minutes) is int and minutes > 0 and minutes % 60 == 0:
            label = f"{minutes // 60}-hour"
        epoch = value.get("resetsAt")
        reset_at = None
        if type(epoch) in (int, float) and epoch > 0:
            try:
                reset_at = datetime.fromtimestamp(epoch, timezone.utc)
            except (OverflowError, OSError, ValueError):
                pass
        reset = format_time(reset_at.astimezone()) if reset_at else None
        windows.append(Window(label, percent, "used", reset, reset_at, key))
    windows.sort(key=window_sort_key)
    return tuple(windows)


def claude_reset_at(reset: str | None, checked_at: datetime) -> datetime | None:
    if reset is None:
        return None
    match = re.fullmatch(r"([A-Za-z]{3} +\d{1,2}, )?(\d{1,2}(?::\d{2})?[ap]m) \(([^)]+)\)", reset, re.I)
    if not match:
        return None
    day, clock, zone = match.groups()
    try:
        try:
            tz = ZoneInfo(zone)
        except ZoneInfoNotFoundError:
            tz = timezone.utc if zone.upper() == "UTC" else checked_at.astimezone().tzinfo
        local_now = checked_at.astimezone(tz)
        clock_format = "%I:%M%p" if ":" in clock else "%I%p"
        if day:
            reset_date = datetime.strptime(f"{local_now.year} {day}{clock}", f"%Y %b %d, {clock_format}")
            if reset_date.month == 1 and local_now.month == 12:
                reset_date = reset_date.replace(year=local_now.year + 1)
        else:
            time_of_day = datetime.strptime(clock, clock_format).time()
            reset_date = datetime.combine(local_now.date(), time_of_day)
            # A time-only reset can be in either today's or tomorrow's window.
            if reset_date <= local_now.replace(tzinfo=None):
                reset_date += timedelta(days=1)
        return reset_date.replace(tzinfo=tz)
    except ValueError:
        return None


def parse_claude(stdout: str, checked_at: datetime | None = None) -> tuple[Window, ...]:
    reply = json.loads(stdout)
    if reply.get("is_error") or reply.get("type") != "result" or reply.get("subtype") not in (
        "success", "local_command",
    ):
        raise SourceError("Claude did not return a /usage result.")
    windows = []
    checked_at = checked_at or datetime.now().astimezone()
    for line in reply.get("result", "").splitlines():
        match = CLAUDE_WINDOW.fullmatch(line.strip())
        if match and 0 <= float(match[2]) <= 100:
            raw_reset = match[3].strip() if match[3] else None
            reset_at = claude_reset_at(raw_reset, checked_at)
            reset = format_time(reset_at.astimezone()) if reset_at else raw_reset
            windows.append(Window(match[1], float(match[2]), "used", reset, reset_at))
    windows.sort(key=window_sort_key)
    return tuple(windows)


def parse_agy(stdout: str) -> tuple[Window, ...]:
    grouped: dict[str, list[Window]] = {}
    for line in stdout.splitlines():
        fields = line.strip().split("\t")
        if len(fields) != 4:
            continue
        group, limit, percent, timestamp = fields
        if limit not in AGY_WINDOWS or not re.fullmatch(r"[\w /+.-]{1,60}", group):
            continue
        if not re.fullmatch(r"\d{1,3}(?:\.\d+)?%", percent) or float(percent[:-1]) > 100:
            continue
        reset = None
        reset_at = None
        try:
            date = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            if date.tzinfo is not None and date.year > 1970:
                reset = format_time(date.astimezone())
                reset_at = date
        except (OverflowError, OSError, ValueError):
            pass
        if group.casefold() == "claude and gpt models":
            group = "Third-party models (Claude / GPT)"
        grouped.setdefault(group, []).append(
            Window(f"{group} / {AGY_WINDOWS[limit]}", float(percent[:-1]), "remaining", reset, reset_at)
        )
    ordered_groups = sorted(
        enumerate(grouped.items()),
        key=lambda item: (AGY_GROUP_ORDER.get(item[1][0], 2), item[0]),
    )
    windows = []
    for _, (_group, group_windows) in ordered_groups:
        windows.extend(sorted(group_windows, key=window_sort_key))
    return tuple(windows)


def format_time(date: datetime) -> str:
    return date.isoformat(sep=" ", timespec="minutes")


def codex_executable() -> str:
    if sys.platform == "win32":
        direct_exe = shutil.which("codex.exe")
        if direct_exe:
            return direct_exe
        appdata = os.environ.get("APPDATA")
        if appdata:
            module = Path(appdata) / "npm" / "node_modules" / "@openai" / "codex" / "node_modules"
            candidates = sorted(module.glob("@openai/codex-win32-*/vendor/*/bin/codex.exe"))
            if candidates:
                return str(candidates[0])
        fallback_cmd = shutil.which("codex")
        if fallback_cmd:
            return fallback_cmd
    else:
        direct = shutil.which("codex")
        if direct:
            return direct
        for candidate in (
            Path.home() / ".npm-global" / "bin" / "codex",
            Path("/opt/homebrew/bin/codex"),
            Path("/usr/local/bin/codex"),
        ):
            if candidate.is_file():
                return str(candidate)
    raise SourceError("Unable to locate the Codex executable.")


def _read_codex_once(executable: str) -> tuple[Window, ...]:
    with subprocess.Popen(
        [executable, "app-server"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace", **_hidden_subprocess_kwargs(),
    ) as process:
        lines: Queue = Queue()

        def drain_stdout() -> None:
            for line in process.stdout:
                lines.put(line)
            lines.put(None)

        reader = Thread(target=drain_stdout, daemon=True)
        reader.start()
        deadline = monotonic() + CODEX_TIMEOUT

        def send(method: str, **fields) -> None:
            message = {"jsonrpc": "2.0", "method": method, **fields}
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()

        def receive(request_id: int) -> dict:
            while monotonic() < deadline:
                try:
                    line = lines.get(timeout=max(0, deadline - monotonic()))
                except Empty:
                    break
                if line is None:
                    raise SourceError("Codex app-server ended before returning a response.")
                try:
                    reply = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(reply, dict) or reply.get("id") != request_id:
                    continue
                if not isinstance(reply.get("result"), dict):
                    raise SourceError("Codex app-server rejected the quota request.")
                return reply["result"]
            raise SourceError("Codex app-server timed out.")

        try:
            send("initialize", id=1, params={"clientInfo": {"name": "quota-widget", "version": "1.0.0"}})
            receive(1)
            send("initialized")
            send("account/rateLimits/read", id=2)
            return parse_codex(receive(2))
        finally:
            process.terminate()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            reader.join(timeout=1)


def read_codex() -> tuple[Window, ...]:
    executable = codex_executable()
    last_error: Exception | None = None
    for attempt in range(2):
        try:
            return _read_codex_once(executable)
        except SourceError as error:
            if "rejected" in str(error) or attempt == 1:
                raise
            last_error = error
        except OSError as error:
            if attempt == 1:
                raise
            last_error = error
    raise last_error or SourceError("Codex app-server timed out.")


def run_cli(executable: str, args: list[str]) -> str:
    path = shutil.which(executable)
    if path is None:
        raise SourceError("CLI executable is missing from PATH.")
    reply = subprocess.run(
        [path, *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=CLI_TIMEOUT,
        text=True, encoding="utf-8", errors="replace", **_hidden_subprocess_kwargs(),
        cwd=Path(__file__).resolve().parent,
    )
    if reply.returncode != 0:
        raise SourceError(f"CLI exited with code {reply.returncode}.")
    return reply.stdout


def read_claude() -> tuple[Window, ...]:
    return parse_claude(run_cli("claude", [
        "-p", "/usage",
        "--permission-mode", "plan",
        "--strict-mcp-config",
        "--tools", "",
        "--settings", '{"disableAllHooks":true}',
        "--no-session-persistence",
        "--output-format", "json",
    ]))


def read_agy() -> tuple[Window, ...]:
    return parse_agy(run_cli("agy", ["--print-timeout", "20s", "--print", "/usage"]))


def check(source: str, read: Callable[[], tuple[Window, ...]]) -> Reading:
    try:
        windows = read()
        if not windows:
            raise SourceError("CLI returned no quota windows.")
        return Reading(source, datetime.now().astimezone(), windows)
    except SourceError as error:
        message = str(error)
    except subprocess.TimeoutExpired:
        message = "CLI timed out."
    except OSError:
        message = "Could not run or communicate with the CLI."
    except (AttributeError, TypeError, ValueError):
        message = "CLI returned an unexpected response."
    return Reading(source, datetime.now().astimezone(), error=message)


def snapshot() -> list[Reading]:
    providers = (("Codex", read_codex), ("Claude Code", read_claude), ("Google Antigravity", read_agy))
    with ThreadPoolExecutor(max_workers=len(providers)) as pool:
        futures = [pool.submit(check, source, reader) for source, reader in providers]
        return [future.result() for future in futures]


def quota_groups(reading: Reading) -> dict[str, list[tuple[str, Window]]]:
    groups: dict[str, list[tuple[str, Window]]] = {}
    for window in reading.windows:
        group, separator, label = window.label.rpartition(" / ")
        if reading.source != "Google Antigravity" or not separator:
            group, label = "", window.label
        groups.setdefault(group, []).append((label, window))
    for entries in groups.values():
        entries.sort(key=lambda item: window_sort_key(item[1]))
    return groups


def reading_lines(reading: Reading, cached: Reading | None = None) -> list[str]:
    lines = [reading.source]
    if reading.error:
        lines.append(f"  {format_time(reading.checked_at)} | {reading.error}")
        if cached is None:
            return lines
        reading = cached
        lines.append(f"  Stale | last successful reading {format_time(reading.checked_at)}")
    else:
        lines.append(f"  Updated {format_time(reading.checked_at)}")
    for group, windows in quota_groups(reading).items():
        if group:
            lines.append(f"  {group}")
        indent = "    " if group else "  "
        for label, window in windows:
            reset = window.reset or "unknown"
            lines.append(f"{indent}{label}   {window.used_percent:g}% used   |   reset {reset}")
    return lines


def evaluate_alerts(readings, rules, send, now):
    failures = False
    for reading in readings:
        age = (now - reading.checked_at).total_seconds()
        if reading.error or not 0 <= age < REFRESH_MINUTES * 60:
            continue
        source_rules = rules.get(reading.source, {})
        for window in reading.windows:
            rule = source_rules.get(window.alert_key)
            if rule is None:
                continue
            if window.reset_at and window.reset_at <= reading.checked_at:
                continue
            if rule.observe(window.used_percent, window.reset_at, reading.checked_at):
                try:
                    send(reading.source, f"{window.label}: {window.used_percent:g}% used "
                         f"(threshold {rule.threshold}%).")
                except OSError:
                    failures = True
                else:
                    rule.fired.add(rule.threshold)
    return not failures


def edit_alerts(root, rules, readings, save, notify, channels=None,
                save_channels_cb=None, theme=None) -> None:
    import tkinter as tk
    from tkinter import ttk

    from quota_dashboard import (
        PillButton, get_theme, label, position_dialog, recenter_dialog, wrap_to_width,
    )

    t = theme or get_theme()
    channel_state = channels if channels is not None else default_channels()
    save_ch = save_channels_cb or (lambda: True)

    dialog = tk.Toplevel(root)
    dialog.withdraw()
    dialog.title("Quota alerts")
    dialog.transient(root)
    dialog.resizable(False, False)
    dialog.configure(background=t["bg"])
    panel = ttk.Frame(dialog, padding=20, style="Settings.TFrame")
    panel.grid(sticky="nsew")

    top_row = tk.Frame(panel, background=t["bg"])
    top_row.grid(sticky="ew", pady=(0, 10))
    top_row.columnconfigure(0, weight=1)
    ttk.Label(top_row, text="Quota alerts", style="Heading.Settings.TLabel").grid(row=0, column=0, sticky="w")
    tab_bar = tk.Frame(top_row, background=t["bg"])
    tab_bar.grid(row=0, column=1, sticky="e")

    thresholds_tab = ttk.Frame(panel, style="Settings.TFrame")
    channels_tab = ttk.Frame(panel, style="Settings.TFrame")
    thresholds_tab.grid(row=1, column=0, sticky="nsew")
    channels_tab.grid(row=1, column=0, sticky="nsew")

    # --- Tab 1: Thresholds ---
    ttk.Label(thresholds_tab, text="Choose a quota window and set its notification threshold.",
              style="Muted.Settings.TLabel").grid(sticky="w", pady=(0, 10))

    card = tk.Frame(thresholds_tab, background=t["card"], highlightbackground=t["border"],
                    highlightthickness=1, padx=16, pady=14)
    card.grid(sticky="ew")

    choices = {
        f"{source} / {key}": (source, key) for source, entries in rules.items() for key in entries
    }
    for reading in readings:
        for _group, group_windows in quota_groups(reading).items():
            for _label, window in group_windows:
                selection = (reading.source, window.alert_key)
                choices = {lbl: item for lbl, item in choices.items() if item != selection}
                choices[f"{reading.source} / {window.label}"] = selection

    selected = tk.StringVar()
    dropdown = ttk.Combobox(card, textvariable=selected, width=54, state="readonly",
                            values=tuple(choices), style="Dashboard.TCombobox")
    dropdown.grid(sticky="ew", pady=(0, 10))
    enabled = tk.BooleanVar()
    checkbox = ttk.Checkbutton(card, text="Enable alert for this window", variable=enabled,
                               style="Settings.TCheckbutton")
    checkbox.grid(sticky="w", pady=(0, 8))
    threshold_row = ttk.Frame(card, style="SettingsCard.TFrame")
    threshold_row.grid(sticky="w", pady=(0, 4))
    ttk.Label(threshold_row, text="Notify at", style="Settings.TLabel").pack(side="left")
    threshold = tk.StringVar()
    spinner = ttk.Spinbox(threshold_row, from_=1, to=100, width=5, textvariable=threshold,
                          style="Dashboard.TSpinbox")
    spinner.pack(side="left", padx=8)
    ttk.Label(threshold_row, text="% used", style="Settings.TLabel").pack(side="left")

    active_channels_var = tk.StringVar()

    def refresh_active_summary() -> None:
        names = enabled_channel_names(channel_state)
        summary = ", ".join(names) if names else "none (enable one in Channels)"
        active_channels_var.set(f"Delivery channels: {summary}")

    refresh_active_summary()
    ttk.Label(card, textvariable=active_channels_var, style="Feedback.Settings.TLabel").grid(
        sticky="w", pady=(8, 0)
    )
    feedback = tk.StringVar()
    fb_thresholds = label(card, textvariable=feedback, size=8, color=t["secondary"], theme=t,
                          anchor="w", justify="left")
    fb_thresholds.grid(sticky="ew", pady=(6, 0))
    wrap_to_width(fb_thresholds)

    def select(_event=None):
        source, key = choices[selected.get()]
        rule = rules.get(source, {}).get(key, AlertRule())
        enabled.set(rule.enabled)
        threshold.set(str(rule.threshold))
        feedback.set("")

    def apply():
        raw = threshold.get().strip()
        if not (raw.isascii() and raw.isdigit() and len(raw) <= 3 and 1 <= int(raw) <= 100):
            feedback.set("Enter a whole number from 1 to 100.")
            return
        source, key = choices[selected.get()]
        entries = rules.setdefault(source, {})
        rule = entries.setdefault(key, AlertRule())
        before = (rule.enabled, rule.threshold)
        rule.enabled, rule.threshold = enabled.get(), int(raw)
        if save():
            feedback.set("Saved. This threshold applies on the next successful refresh.")
        else:
            rule.enabled, rule.threshold = before
            feedback.set("Could not save your settings.")

    def test_all():
        try:
            notify("Agent Quotas", "Test notification across enabled channels.")
        except OSError as error:
            feedback.set(str(error))
        else:
            feedback.set("Test notification dispatched to enabled channels.")

    buttons = ttk.Frame(thresholds_tab, style="Settings.TFrame")
    buttons.grid(sticky="ew", pady=(12, 0))
    save_button = PillButton(buttons, "Save window", apply, variant="primary", background=t["bg"], theme=t)
    save_button.pack(side="left")
    PillButton(buttons, "Test notification", test_all, variant="secondary", background=t["bg"], theme=t).pack(
        side="left", padx=8
    )
    PillButton(buttons, "Close", dialog.destroy, variant="secondary", background=t["bg"], theme=t).pack(side="right")
    dropdown.bind("<<ComboboxSelected>>", select)
    if choices:
        dropdown.current(0)
        select()
    else:
        for control in (dropdown, checkbox, spinner, save_button):
            control.configure(state="disabled")
        feedback.set("Quota windows will be available after the first successful refresh.")

    # --- Tab 2: Channels ---
    ttk.Label(channels_tab, text="Configure where alerts are sent (stored locally in channels.json).",
              style="Muted.Settings.TLabel").grid(sticky="w", pady=(0, 10))

    ch_card = tk.Frame(channels_tab, background=t["card"], highlightbackground=t["border"],
                       highlightthickness=1, padx=16, pady=14)
    ch_card.grid(sticky="ew")
    ch_card.columnconfigure(0, weight=1)

    label_to_key = {CHANNEL_LABELS[key]: key for key in CHANNEL_ORDER}
    ch_selected = tk.StringVar(value=CHANNEL_LABELS[CHANNEL_ORDER[0]])
    ch_dropdown = ttk.Combobox(ch_card, textvariable=ch_selected, width=54, state="readonly",
                               values=tuple(label_to_key), style="Dashboard.TCombobox")
    ch_dropdown.grid(row=0, column=0, sticky="ew", pady=(0, 10))
    ch_enabled = tk.BooleanVar()
    ttk.Checkbutton(ch_card, text="Enable this channel", variable=ch_enabled,
                    style="Settings.TCheckbutton").grid(row=1, column=0, sticky="w", pady=(0, 8))

    fields_frame = tk.Frame(ch_card, background=t["card"])
    fields_frame.grid(row=2, column=0, sticky="ew")
    fields_frame.columnconfigure(1, weight=1)

    ch_feedback = tk.StringVar()
    fb_channels = label(ch_card, textvariable=ch_feedback, size=8, color=t["secondary"], theme=t,
                        anchor="w", justify="left")
    fb_channels.grid(row=3, column=0, sticky="ew", pady=(8, 0))
    wrap_to_width(fb_channels)

    field_vars: dict[str, tk.Variable] = {}
    channel_specs = {
        "email": (
            ("host", "SMTP host", False),
            ("port", "SMTP port", False),
            ("username", "Username", False),
            ("password", "Password / App password", True),
            ("from_addr", "From email (optional)", False),
            ("to_addr", "To email", False),
        ),
        "telegram": (
            ("bot_token", "Bot token", True),
            ("chat_id", "Chat ID", False),
        ),
        "whatsapp": (
            ("account_sid", "Twilio Account SID", False),
            ("auth_token", "Twilio Auth token", True),
            ("from_number", "From (+14155238886)", False),
            ("to_number", "To (+...)", False),
        ),
        "sms": (
            ("account_sid", "Twilio Account SID", False),
            ("auth_token", "Twilio Auth token", True),
            ("from_number", "From (+...)", False),
            ("to_number", "To (+...)", False),
        ),
        "webhook": (
            ("url", "Webhook URL", False),
            ("auth_header", "Auth header (optional)", True),
        ),
    }
    channel_hints = {
        "desktop": "Uses native OS notifications (Windows / macOS / Linux).",
        "email": "Port 587 uses STARTTLS; port 465 uses SSL.",
        "telegram": "Create a bot via @BotFather and enter your numeric Chat ID.",
        "whatsapp": "Uses Twilio WhatsApp API (whatsapp: prefix is added automatically).",
        "sms": "Uses Twilio Messages API with E.164 phone numbers.",
        "webhook": "Sends JSON {app, title, message} — works with ntfy, CallMeBot, Slack, Discord.",
    }

    def render_channel_fields(_event=None):
        for child in fields_frame.winfo_children():
            child.destroy()
        field_vars.clear()
        ch_feedback.set("")
        key = label_to_key[ch_selected.get()]
        cfg = channel_state.get(key, {})
        ch_enabled.set(bool(cfg.get("enabled", False)))

        row_idx = 0
        for field_name, prompt, secret in channel_specs.get(key, ()):
            label(fields_frame, prompt, size=9, color=t["body"], theme=t).grid(
                row=row_idx, column=0, sticky="w", pady=3, padx=(0, 10)
            )
            var = tk.StringVar(value=str(cfg.get(field_name, "")))
            field_vars[field_name] = var
            entry = ttk.Entry(fields_frame, textvariable=var, width=36, style="Dashboard.TEntry",
                              show="•" if secret else "")
            entry.grid(row=row_idx, column=1, sticky="ew", pady=3)
            row_idx += 1

        if key == "email":
            tls_var = tk.BooleanVar(value=bool(cfg.get("use_tls", True)))
            field_vars["use_tls"] = tls_var
            ttk.Checkbutton(fields_frame, text="Use STARTTLS", variable=tls_var,
                            style="Settings.TCheckbutton").grid(row=row_idx, column=0, columnspan=2,
                                                                sticky="w", pady=(4, 0))
            row_idx += 1

        hint = label(fields_frame, channel_hints[key], size=8, color=t["secondary"], theme=t,
                     anchor="w", justify="left")
        hint.grid(row=row_idx, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        wrap_to_width(hint)

    def collect_channel_cfg(key: str) -> dict:
        updated = dict(channel_state.get(key, {}))
        updated["enabled"] = bool(ch_enabled.get())
        for field_name, var in field_vars.items():
            val = var.get()
            if field_name == "port":
                raw_port = str(val).strip()
                if not raw_port.isdigit() or not (1 <= int(raw_port) <= 65535):
                    raise ValueError("Port must be a whole number from 1 to 65535.")
                updated["port"] = int(raw_port)
            elif field_name == "use_tls":
                updated["use_tls"] = bool(val)
            else:
                updated[field_name] = str(val).strip() if field_name != "password" else str(val)
        return updated

    def save_current_channel():
        key = label_to_key[ch_selected.get()]
        before = dict(channel_state.get(key, {}))
        try:
            channel_state[key] = collect_channel_cfg(key)
        except ValueError as error:
            ch_feedback.set(str(error))
            return
        if save_ch():
            refresh_active_summary()
            ch_feedback.set(f"{CHANNEL_LABELS[key]} settings saved.")
        else:
            channel_state[key] = before
            ch_feedback.set("Could not save channel settings.")

    def test_current_channel():
        key = label_to_key[ch_selected.get()]
        try:
            cfg = collect_channel_cfg(key)
        except ValueError as error:
            ch_feedback.set(str(error))
            return
        if key == "desktop":
            try:
                show_desktop_notification(root, 999999, "Agent Quotas", "Desktop notifications are working.")
            except OSError as error:
                ch_feedback.set(str(error))
            else:
                ch_feedback.set("Test desktop notification sent.")
            return

        ch_feedback.set(f"Sending test via {CHANNEL_LABELS[key]}…")

        def worker():
            try:
                send_external_channel(key, cfg, "Agent Quotas", "Test alert from Agent Quotas widget.")
                msg = f"Test message delivered via {CHANNEL_LABELS[key]}."
            except OSError as error:
                msg = str(error)

            def done():
                if dialog.winfo_exists():
                    ch_feedback.set(msg)

            try:
                dialog.after(0, done)
            except tk.TclError:
                pass

        Thread(target=worker, daemon=True).start()

    ch_buttons = ttk.Frame(channels_tab, style="Settings.TFrame")
    ch_buttons.grid(sticky="ew", pady=(12, 0))
    PillButton(ch_buttons, "Save channel", save_current_channel, variant="primary",
               background=t["bg"], theme=t).pack(side="left")
    PillButton(ch_buttons, "Test channel", test_current_channel, variant="secondary",
               background=t["bg"], theme=t).pack(side="left", padx=8)
    PillButton(ch_buttons, "Close", dialog.destroy, variant="secondary",
               background=t["bg"], theme=t).pack(side="right")

    ch_dropdown.bind("<<ComboboxSelected>>", render_channel_fields)
    render_channel_fields()

    class _TabSwitcher:
        def __init__(self, btn):
            self.btn = btn

        def set_active(self, active: bool):
            self.btn._variant = "primary" if active else "secondary"
            self.btn._draw()

    tab_thresholds_btn = PillButton(tab_bar, "Thresholds", lambda: switch_tab("thresholds"),
                                    variant="primary", background=t["bg"], pad_x=10, pad_y=3,
                                    font_size=8, theme=t)
    tab_thresholds_btn.pack(side="left", padx=(0, 6))
    tab_channels_btn = PillButton(tab_bar, "Channels", lambda: switch_tab("channels"),
                                  variant="secondary", background=t["bg"], pad_x=10, pad_y=3,
                                  font_size=8, theme=t)
    tab_channels_btn.pack(side="left")
    switchers = {
        "thresholds": _TabSwitcher(tab_thresholds_btn),
        "channels": _TabSwitcher(tab_channels_btn),
    }

    def switch_tab(active: str):
        if active == "thresholds":
            channels_tab.grid_remove()
            thresholds_tab.grid()
        else:
            thresholds_tab.grid_remove()
            channels_tab.grid()
        for name, sw in switchers.items():
            sw.set_active(name == active)
        if dialog.winfo_viewable():
            recenter_dialog(dialog, root)

    switch_tab("thresholds")
    dialog.bind("<Escape>", lambda _event: dialog.destroy())
    position_dialog(dialog, root, dark=t["name"] == "dark")


def provider_login_command(source: str) -> tuple[list[str], str]:
    if source == "Codex":
        return (
            [codex_executable(), "login"],
            "Opened Codex sign-in window. Finish login, then click Re-check quotas.",
        )
    if source == "Claude Code":
        executable = shutil.which("claude")
        if executable is None:
            raise SourceError("Claude CLI is not on PATH. Install Claude Code, then run 'claude auth login'.")
        return (
            [executable, "auth", "login"],
            "Opened Claude Code sign-in window. Finish login, then click Re-check quotas.",
        )
    if source == "Google Antigravity":
        executable = shutil.which("agy")
        if executable is None:
            raise SourceError("Antigravity CLI ('agy') is not on PATH. Install it first, then sign in.")
        return (
            [executable],
            "Opened Antigravity CLI. Complete sign-in (or run /login), then click Re-check quotas.",
        )
    raise SourceError("Unknown provider.")


def launch_login(source: str) -> str:
    command, message = provider_login_command(source)
    try:
        launch_in_terminal(command)
    except OSError as error:
        raise SourceError(str(error) or "Could not launch the sign-in terminal.") from error
    return message


def manage_accounts(root, readings_by_source, cached, on_refresh, initial_source: str | None = None,
                    theme=None) -> None:
    import tkinter as tk
    from tkinter import ttk

    from quota_dashboard import (
        PROVIDERS, PillButton, ProviderBadge, StatusPill, get_theme, label,
        position_dialog, wrap_to_width,
    )

    t = theme or get_theme()
    dialog = tk.Toplevel(root)
    dialog.withdraw()
    dialog.title("Accounts")
    dialog.transient(root)
    dialog.resizable(False, False)
    dialog.configure(background=t["bg"])
    panel = ttk.Frame(dialog, padding=18, style="Settings.TFrame")
    panel.grid(sticky="nsew")
    ttk.Label(panel, text="Accounts", style="Heading.Settings.TLabel").grid(sticky="w")
    ttk.Label(panel, text="Sign in with each provider's official CLI. Credentials stay with the CLI.",
              style="Muted.Settings.TLabel").grid(sticky="w", pady=(2, 10))

    card = tk.Frame(panel, background=t["card"], highlightbackground=t["border"], highlightthickness=1,
                    padx=14, pady=6)
    card.grid(sticky="ew")
    card.columnconfigure(1, weight=1)

    hints = {
        "Codex": "codex login",
        "Claude Code": "claude auth login",
        "Google Antigravity": "agy",
    }
    feedback = tk.StringVar()

    def sign_in(source: str) -> None:
        try:
            feedback.set(launch_login(source))
        except SourceError as error:
            feedback.set(str(error))

    provider_styles = t["providers"]
    for idx, source in enumerate(PROVIDERS):
        initial, tint, accent, _bar = provider_styles[source]
        if idx > 0:
            tk.Frame(card, height=1, background=t["divider"]).grid(row=idx * 2 - 1, column=0, columnspan=4,
                                                                   sticky="ew")
        row = idx * 2
        reading = readings_by_source.get(source)
        has_cache = source in cached
        cli_ok = True
        try:
            provider_login_command(source)
        except SourceError:
            cli_ok = False

        if reading and not reading.error:
            badge = ("Connected", t["success"], t["success_text"], t["success_bg"])
            action_text = "Switch"
        elif has_cache:
            badge = ("Stale", t["warning"], t["warning_text"], t["warning_bg"])
            action_text = "Sign in"
        elif not cli_ok:
            badge = ("CLI missing", t["danger"], t["danger_text"], t["danger_bg"])
            action_text = "Sign in"
        elif reading is None:
            badge = ("Checking", t["secondary"], t["secondary"], t["track"])
            action_text = "Sign in"
        else:
            badge = ("Not signed in", t["warning"], t["warning_text"], t["warning_bg"])
            action_text = "Sign in"

        ProviderBadge(card, initial, tint, accent, background=t["card"]).grid(row=row, column=0, pady=8, padx=(0, 10))
        info = tk.Frame(card, background=t["card"])
        info.grid(row=row, column=1, sticky="w", pady=8, padx=(0, 12))
        label(info, source, size=10, bold=True, theme=t).pack(anchor="w")
        label(info, hints[source], size=8, color=t["secondary"], theme=t).pack(anchor="w")
        StatusPill(card, *badge, background=t["card"]).grid(row=row, column=2, padx=(0, 10), pady=8)
        btn = PillButton(card, action_text, lambda s=source: sign_in(s),
                         variant="secondary", background=t["card"], pad_x=10, pad_y=3, font_size=8, theme=t)
        if not cli_ok:
            btn.configure(state="disabled")
        btn.grid(row=row, column=3, pady=8)

    fb_label = label(panel, textvariable=feedback, size=8, color=t["secondary"], background=t["bg"],
                     theme=t, anchor="w", justify="left")
    fb_label.grid(sticky="ew", pady=(8, 0))
    wrap_to_width(fb_label)

    def recheck():
        dialog.destroy()
        on_refresh()

    buttons = ttk.Frame(panel, style="Settings.TFrame")
    buttons.grid(sticky="ew", pady=(10, 0))
    PillButton(buttons, "Re-check quotas", recheck, variant="primary", background=t["bg"], theme=t).pack(side="left")
    PillButton(buttons, "Close", dialog.destroy, variant="secondary", background=t["bg"], theme=t).pack(side="right")

    if initial_source is not None:
        sign_in(initial_source)

    dialog.bind("<Escape>", lambda _event: dialog.destroy())
    position_dialog(dialog, root, dark=t["name"] == "dark")


def show_widget() -> None:
    import tkinter as tk

    from quota_dashboard import QuotaDashboard, create_app_icon

    set_windows_app_id()
    enable_dpi_awareness()
    root = tk.Tk(className="AgentQuotas")
    root.withdraw()
    root.title("Agent Quotas")
    root.minsize(440, 320)
    ico_path = app_asset_path("agent-quotas.ico")
    win_ico_applied = False
    if sys.platform == "win32" and ico_path.is_file():
        try:
            root.iconbitmap(default=str(ico_path))
            win_ico_applied = True
        except tk.TclError:
            pass
    if not win_ico_applied:
        try:
            png_path = app_asset_path("agent-quotas.png")
            app_icon = tk.PhotoImage(master=root, file=str(png_path)) if png_path.is_file() else create_app_icon(root)
            root.iconphoto(True, app_icon)
            root._app_icon = app_icon
        except tk.TclError:
            try:
                app_icon = create_app_icon(root)
                root.iconphoto(True, app_icon)
                root._app_icon = app_icon
            except tk.TclError:
                pass
    initial_theme = load_theme()
    apply_window_chrome(root, initial_theme == "dark")
    notification_ids = count(1)
    path = settings_path()
    try:
        rules = load_rules(path)
        settings_invalid = False
    except (OSError, ValueError, TypeError, KeyError):
        rules = {}
        settings_invalid = True

    ch_path = channels_path()
    try:
        channels = load_channels(ch_path)
        channels_invalid = False
    except (OSError, ValueError, TypeError, KeyError):
        channels = default_channels()
        channels_invalid = True

    def save() -> bool:
        if settings_invalid:
            return False
        try:
            save_rules(path, rules)
            return True
        except OSError:
            return False

    def save_ch() -> bool:
        if channels_invalid:
            return False
        try:
            save_channels(ch_path, channels)
            return True
        except OSError:
            return False

    def notify(source, message):
        any_enabled = False
        if channels.get("desktop", {}).get("enabled"):
            any_enabled = True
            show_desktop_notification(root, next(notification_ids), source, message)

        external = [
            (name, dict(channels[name]))
            for name in CHANNEL_ORDER
            if name != "desktop" and channels.get(name, {}).get("enabled")
        ]
        if external:
            any_enabled = True

            def dispatch_external():
                for name, cfg in external:
                    try:
                        send_external_channel(name, cfg, source, message)
                    except OSError as error:
                        text = str(error)
                        try:
                            root.after(0, lambda m=text: dashboard.status.set(m))
                        except tk.TclError:
                            pass

            Thread(target=dispatch_external, daemon=True).start()

        if not any_enabled:
            raise OSError("No notification channels are enabled.")

    cache_path = readings_cache_path()
    queued: Queue = Queue()
    last_success: dict[str, Reading] = load_cached_readings(cache_path)
    latest_readings: dict[str, Reading] = dict(last_success)
    refresh_minutes = load_refresh_minutes(default=REFRESH_MINUTES)
    next_refresh = None

    def show_results() -> None:
        nonlocal next_refresh
        try:
            readings = queued.get_nowait()
        except Empty:
            root.after(100, show_results)
            return
        updated_cache = False
        for reading in readings:
            latest_readings[reading.source] = reading
            if not reading.error:
                last_success[reading.source] = reading
                updated_cache = True
        if updated_cache:
            try:
                save_cached_readings(cache_path, last_success)
            except OSError:
                pass
        delivered = evaluate_alerts(readings, rules, notify, datetime.now().astimezone())
        problems = []
        if settings_invalid:
            problems.append("Could not load alert settings")
        elif rules and not save():
            problems.append("Could not save alert settings")
        if channels_invalid:
            problems.append("Could not load notification channels")
        if not delivered:
            problems.append("Notification delivery failed")
        dashboard.update(readings, last_success, problems)
        tray.update_tooltip(format_tray_tooltip(readings))
        next_refresh = root.after(refresh_minutes * 60 * 1000, refresh)

    def refresh() -> None:
        nonlocal next_refresh
        if next_refresh is not None:
            root.after_cancel(next_refresh)
            next_refresh = None
        dashboard.checking()
        Thread(target=lambda: queued.put(snapshot()), daemon=True).start()
        root.after(100, show_results)

    def handle_theme_change(theme_name: str) -> None:
        save_theme(theme_name)
        apply_window_chrome(root, theme_name == "dark")

    def handle_refresh_interval_change(minutes: int) -> None:
        nonlocal refresh_minutes, next_refresh
        refresh_minutes = minutes
        save_refresh_minutes(minutes)
        if next_refresh is not None:
            root.after_cancel(next_refresh)
            next_refresh = root.after(refresh_minutes * 60 * 1000, refresh)

    tile_order, hidden_tiles = load_tile_layout()
    saved_window = validate_window_state(load_window_state(), virtual_screen_bounds(root))
    restoring = True
    save_after_id = None

    def persist_window_state() -> None:
        state: dict = {"topmost": bool(dashboard.pinned.get())}
        try:
            if root.winfo_exists() and root.state() == "normal":
                w = root.winfo_width()
                h = root.winfo_height()
                x = root.winfo_x()
                y = root.winfo_y()
                if w >= 440 and h >= 300:
                    state.update({"width": w, "height": h, "x": x, "y": y})
        except tk.TclError:
            pass
        save_window_state(state)

    def schedule_window_save(_event=None) -> None:
        nonlocal save_after_id
        if restoring:
            return
        if save_after_id is not None:
            try:
                root.after_cancel(save_after_id)
            except tk.TclError:
                pass
        save_after_id = root.after(400, persist_window_state)

    def handle_layout_change(order: list[str], hidden: list[str]) -> None:
        save_tile_layout(order, hidden)
        persist_window_state()

    dashboard = QuotaDashboard(
        root, refresh,
        lambda: edit_alerts(
            root, rules, last_success.values(), save, notify,
            channels=channels, save_channels_cb=save_ch, theme=dashboard.theme,
        ),
        quota_groups, refresh_minutes,
        open_accounts=lambda source=None: manage_accounts(
            root, latest_readings, last_success, refresh, source, theme=dashboard.theme
        ),
        sign_in=launch_login,
        initial_theme=initial_theme,
        on_theme_change=handle_theme_change,
        on_refresh_interval_change=handle_refresh_interval_change,
        tile_order=tile_order,
        hidden_tiles=hidden_tiles,
        on_layout_change=handle_layout_change,
        initial_topmost=bool(saved_window.get("topmost", False)),
        on_topmost_change=lambda _val: persist_window_state(),
    )

    def show_window() -> None:
        root.deiconify()
        try:
            if root.state() == "iconic":
                root.state("normal")
        except tk.TclError:
            pass
        apply_window_chrome(root, dashboard.theme_name == "dark")
        root.lift()
        try:
            root.focus_force()
        except tk.TclError:
            root.focus_set()

    def hide_to_tray() -> None:
        persist_window_state()
        root.withdraw()

    def toggle_window() -> None:
        try:
            visible = root.state() == "normal" and bool(root.winfo_viewable())
        except tk.TclError:
            visible = False
        if visible:
            hide_to_tray()
        else:
            show_window()

    def quit_app() -> None:
        persist_window_state()
        tray.stop()
        try:
            root.destroy()
        except tk.TclError:
            pass

    tray = start_tray(
        on_toggle=lambda: root.after(0, toggle_window),
        on_refresh=lambda: root.after(0, refresh),
        on_quit=lambda: root.after(0, quit_app),
    )
    if tray.active:
        root.protocol("WM_DELETE_WINDOW", hide_to_tray)
        root.bind("<Control-q>", lambda _event: quit_app())
    else:
        root.protocol("WM_DELETE_WINDOW", quit_app)

    if last_success:
        cached_list = list(last_success.values())
        dashboard.update(cached_list, last_success, [])
        tray.update_tooltip(format_tray_tooltip(cached_list))
    if all(k in saved_window for k in ("width", "height", "x", "y")):
        w, h, x, y = saved_window["width"], saved_window["height"], saved_window["x"], saved_window["y"]
        visible_count = len(dashboard._tile_specs())
        max_w = max(360, int(root.winfo_screenwidth() * 0.92))
        max_h = max(300, int(root.winfo_screenheight() * 0.88))
        dashboard.columns = dashboard.columns_for_width(w - 34, visible_count or 1)
        dashboard.render()
        min_w, min_h = dashboard._update_minsize(max_w, max_h)
        w = max(w, min_w)
        h = max(h, min_h)
        dashboard._fitted = True
        root.geometry(f"{w}x{h}+{x}+{y}")
        dashboard.update_scroll_region()
    else:
        dashboard.fit_to_content()
    root.deiconify()
    apply_window_chrome(root, dashboard.theme_name == "dark")
    apply_window_icon_win32(root, ico_path)
    root.update_idletasks()
    restoring = False
    root.bind("<Configure>", schedule_window_save, add="+")
    root.lift()
    refresh()
    try:
        root.mainloop()
    finally:
        tray.stop()


def save_cached_readings(path: Path, readings: dict[str, Reading]) -> None:
    payload = [
        {
            "source": reading.source,
            "checked_at": reading.checked_at.isoformat(),
            "windows": [
                {
                    "label": window.label,
                    "percent": window.percent,
                    "basis": window.basis,
                    "reset": window.reset,
                    "reset_at": window.reset_at.isoformat() if window.reset_at else None,
                    "key": window.key,
                }
                for window in reading.windows
            ],
        }
        for reading in readings.values()
        if not reading.error and reading.windows
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as pending:
        temporary = Path(pending.name)
        try:
            json.dump(payload, pending, indent=2)
            pending.write("\n")
            pending.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def load_cached_readings(path: Path) -> dict[str, Reading]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, list):
        return {}
    loaded: dict[str, Reading] = {}
    for entry in raw:
        try:
            source = str(entry["source"])
            checked_at = datetime.fromisoformat(entry["checked_at"])
            windows = tuple(
                Window(
                    label=str(w["label"]),
                    percent=float(w["percent"]),
                    basis=str(w["basis"]),
                    reset=str(w["reset"]) if w.get("reset") is not None else None,
                    reset_at=datetime.fromisoformat(w["reset_at"]) if w.get("reset_at") else None,
                    key=str(w["key"]) if w.get("key") is not None else None,
                )
                for w in entry["windows"]
            )
            if windows:
                loaded[source] = Reading(source, checked_at, windows)
        except (KeyError, TypeError, ValueError):
            continue
    return loaded


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", action="store_true", help="Print a one-time quota snapshot.")
    parser.add_argument(
        "--install-shortcut",
        action="store_true",
        help="Install a native desktop/menu shortcut with the custom app icon.",
    )
    parser.add_argument(
        "--desktop",
        action="store_true",
        help="On Windows with --install-shortcut, also place a shortcut on the Desktop.",
    )
    args = parser.parse_args()
    if args.install_shortcut:
        created = install_desktop_shortcut(desktop=args.desktop)
        for shortcut_path in created:
            print(f"Created shortcut: {shortcut_path}")
        return 0
    if args.snapshot:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(errors="replace")
        readings = snapshot()
        print("\n\n".join("\n".join(reading_lines(reading)) for reading in readings))
        return int(any(reading.error for reading in readings))
    if not claim_instance():
        focus_existing_instance("Agent Quotas")
        return 0
    try:
        show_widget()
    except Exception:
        try:
            log_file = error_log_path()
            log_file.parent.mkdir(parents=True, exist_ok=True)
            log_file.write_text(traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
