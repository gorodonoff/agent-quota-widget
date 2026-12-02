"""Read subscription quota windows from the locally signed-in Windows clients."""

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
from threading import Thread
from time import monotonic
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from quota_alerts import AlertRule, load_rules, save_rules, settings_path


CODEX_TIMEOUT = 15
CLI_TIMEOUT = 30
REFRESH_MINUTES = 15
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CLAUDE_WINDOW = re.compile(
    r"^(Current (?:session|week)(?: \([\w /+.-]+\))?):\s*(\d{1,3}(?:\.\d+)?)% used"
    r"(?:\s*·\s*resets\s+([^\r\n]{1,100}))?$",
    re.IGNORECASE,
)
AGY_WINDOWS = {"Weekly Limit Remaining": "Weekly", "Five Hour Limit Remaining": "5-hour"}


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
            if zone != "UTC":
                return None
            tz = timezone.utc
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
            windows.append(Window(match[1], float(match[2]), "used", match[3],
                                  claude_reset_at(match[3], checked_at)))
    return tuple(windows)


def parse_agy(stdout: str) -> tuple[Window, ...]:
    windows = []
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
        windows.append(Window(f"{group} / {AGY_WINDOWS[limit]}", float(percent[:-1]), "remaining", reset, reset_at))
    return tuple(windows)


def format_time(date: datetime) -> str:
    return date.isoformat(sep=" ", timespec="minutes")


def codex_executable() -> str:
    direct = shutil.which("codex.exe")
    if direct:
        return direct
    appdata = os.environ.get("APPDATA")
    if appdata:
        module = Path(appdata) / "npm" / "node_modules" / "@openai" / "codex" / "node_modules"
        candidates = sorted(module.glob("@openai/codex-win32-*/vendor/*/bin/codex.exe"))
        if candidates:
            return str(candidates[0])
    raise SourceError("Unable to locate the Codex executable.")


def read_codex() -> tuple[Window, ...]:
    with subprocess.Popen(
        [codex_executable(), "app-server"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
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
            reader.join(timeout=1)


def run_cli(executable: str, args: list[str]) -> str:
    path = shutil.which(executable)
    if path is None:
        raise SourceError("CLI executable is missing from PATH.")
    reply = subprocess.run(
        [path, *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=CLI_TIMEOUT,
        text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
        cwd=Path(__file__).resolve().parent,
    )
    if reply.returncode != 0:
        raise SourceError(f"CLI exited with code {reply.returncode}.")
    return reply.stdout


def read_claude() -> tuple[Window, ...]:
    return parse_claude(run_cli("claude", [
        "-p", "/usage", "--permission-mode", "plan", "--strict-mcp-config", "--tools", "", "--output-format", "json",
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
    groups: dict[str, list[str]] = {}
    for window in reading.windows:
        group, separator, label = window.label.rpartition(" / ")
        if reading.source != "Google Antigravity" or not separator:
            group, label = "", window.label
        reset = window.reset or "unknown"
        groups.setdefault(group, []).append(f"{label}   {window.used_percent:g}% used   |   reset {reset}")
    for group, details in groups.items():
        if group:
            lines.append(f"  {group}")
        indent = "    " if group else "  "
        lines.extend(indent + detail for detail in details)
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


def edit_alerts(root, rules, readings, save, notify) -> None:
    import tkinter as tk
    from tkinter import ttk

    dialog = tk.Toplevel(root)
    dialog.title("Quota alerts")
    dialog.transient(root)
    dialog.resizable(False, False)
    panel = ttk.Frame(dialog, padding=14)
    panel.grid(sticky="nsew")
    ttk.Label(panel, text="Windows notifications for each quota window").grid(sticky="w")

    choices = {
        f"{source} / {key}": (source, key) for source, entries in rules.items() for key in entries
    }
    for reading in readings:
        for window in reading.windows:
            selection = (reading.source, window.alert_key)
            choices = {label: item for label, item in choices.items() if item != selection}
            choices[f"{reading.source} / {window.label}"] = selection

    selected = tk.StringVar()
    dropdown = ttk.Combobox(panel, textvariable=selected, width=58, state="readonly",
                            values=tuple(choices))
    dropdown.grid(sticky="ew", pady=(8, 4))
    enabled = tk.BooleanVar()
    checkbox = ttk.Checkbutton(panel, text="Enable alert for this window", variable=enabled)
    checkbox.grid(sticky="w", pady=4)
    threshold_row = ttk.Frame(panel)
    threshold_row.grid(sticky="w", pady=4)
    ttk.Label(threshold_row, text="Notify at").pack(side="left")
    threshold = tk.StringVar()
    spinner = ttk.Spinbox(threshold_row, from_=1, to=100, width=5, textvariable=threshold)
    spinner.pack(side="left", padx=6)
    ttk.Label(threshold_row, text="% used").pack(side="left")
    feedback = tk.StringVar()
    ttk.Label(panel, textvariable=feedback, wraplength=415).grid(sticky="w", pady=(5, 0))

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

    def test():
        try:
            notify("Agent Quotas", "Windows notifications are working.")
        except OSError as error:
            feedback.set(str(error))
        else:
            feedback.set("Test notification sent to Windows.")

    buttons = ttk.Frame(panel)
    buttons.grid(sticky="ew", pady=(10, 0))
    save_button = ttk.Button(buttons, text="Save window", command=apply)
    save_button.pack(side="left")
    ttk.Button(buttons, text="Test notification", command=test).pack(side="left", padx=8)
    ttk.Button(buttons, text="Close", command=dialog.destroy).pack(side="right")
    dropdown.bind("<<ComboboxSelected>>", select)
    if choices:
        dropdown.current(0)
        select()
    else:
        for control in (dropdown, checkbox, spinner, save_button):
            control.configure(state="disabled")
        feedback.set("Quota windows will be available after the first successful refresh.")
    dialog.bind("<Escape>", lambda _event: dialog.destroy())
    dialog.grab_set()
    dialog.focus_set()


def show_widget() -> None:
    import tkinter as tk
    from tkinter import font, ttk

    from windows_notification import show_notification

    root = tk.Tk()
    root.title("Agent Quotas")
    root.geometry("700x480")
    root.minsize(550, 330)
    content = ttk.Frame(root, padding=12)
    content.pack(fill="both", expand=True)
    toolbar = ttk.Frame(content)
    toolbar.pack(fill="x", pady=(0, 7))
    status = tk.StringVar(value="Reading quotas…")
    ttk.Label(toolbar, textvariable=status).pack(side="left")
    refresh_button = ttk.Button(toolbar, text="Refresh")
    refresh_button.pack(side="right")
    notification_ids = count(1)
    path = settings_path()
    try:
        rules = load_rules(path)
        settings_invalid = False
    except (OSError, ValueError, TypeError, KeyError):
        rules = {}
        settings_invalid = True

    def save() -> bool:
        if settings_invalid:
            return False
        try:
            save_rules(path, rules)
            return True
        except OSError:
            return False

    def notify(source, message):
        if sys.platform != "win32":
            raise OSError("Windows is required for system notifications.")
        show_notification(root, next(notification_ids), source, message)

    ttk.Button(toolbar, text="Alerts…", command=lambda: edit_alerts(
        root, rules, last_success.values(), save, notify,
    )).pack(side="right", padx=(7, 0))
    pinned = tk.BooleanVar()
    ttk.Checkbutton(
        toolbar, text="Always on top", variable=pinned,
        command=lambda: root.attributes("-topmost", pinned.get()),
    ).pack(side="right", padx=10)

    result_frame = ttk.Frame(content)
    result_frame.pack(fill="both", expand=True)
    result = tk.Text(result_frame, wrap="word", padx=10, pady=8, borderwidth=1, relief="solid")
    scrollbar = ttk.Scrollbar(result_frame, orient="vertical", command=result.yview)
    scrollbar.pack(side="right", fill="y")
    result.pack(side="left", fill="both", expand=True)
    result.configure(yscrollcommand=scrollbar.set, state="disabled")
    heading_font = font.nametofont("TkDefaultFont").copy()
    heading_font.configure(weight="bold")
    result.configure(font="TkDefaultFont")
    result.tag_configure("heading", font=heading_font)

    queued: Queue = Queue()
    last_success: dict[str, Reading] = {}
    next_refresh = None

    def show_results() -> None:
        nonlocal next_refresh
        try:
            readings = queued.get_nowait()
        except Empty:
            root.after(100, show_results)
            return
        result.configure(state="normal")
        result.delete("1.0", "end")
        for reading in readings:
            if not reading.error:
                last_success[reading.source] = reading
            heading, *details = reading_lines(reading, last_success.get(reading.source))
            result.insert("end", heading + "\n", "heading")
            result.insert("end", "\n".join(details) + "\n\n")
        result.configure(state="disabled")
        delivered = evaluate_alerts(readings, rules, notify, datetime.now().astimezone())
        problems = []
        if settings_invalid:
            problems.append("Could not load alert settings")
        elif rules and not save():
            problems.append("Could not save alert settings")
        if not delivered:
            problems.append("Windows rejected an alert")
        status.set(" / ".join(problems) or f"Refreshes every {REFRESH_MINUTES} min")
        refresh_button.configure(state="normal")
        next_refresh = root.after(REFRESH_MINUTES * 60 * 1000, refresh)

    def refresh() -> None:
        nonlocal next_refresh
        if next_refresh is not None:
            root.after_cancel(next_refresh)
            next_refresh = None
        status.set("Reading quotas…")
        refresh_button.configure(state="disabled")
        Thread(target=lambda: queued.put(snapshot()), daemon=True).start()
        root.after(100, show_results)

    refresh_button.configure(command=refresh)
    refresh()
    root.mainloop()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", action="store_true", help="Print a one-time quota snapshot.")
    args = parser.parse_args()
    if args.snapshot:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(errors="replace")
        readings = snapshot()
        print("\n\n".join("\n".join(reading_lines(reading)) for reading in readings))
        return int(any(reading.error for reading in readings))
    if sys.platform == "win32":
        from windows_notification import claim_widget_instance

        if not claim_widget_instance():
            return 0
    show_widget()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
