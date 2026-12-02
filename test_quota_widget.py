from datetime import datetime, timedelta, timezone
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from unittest.mock import patch

from quota_alerts import AlertRule, load_rules, save_rules
from quota_widget import (
    Reading, SourceError, Window, claude_reset_at, evaluate_alerts, format_time,
    parse_agy, parse_claude, parse_codex, provider_login_command, quota_groups, reading_lines,
)


class QuotaWidgetTests(unittest.TestCase):
    def test_codex_reads_only_primary_and_secondary_windows(self):
        windows = parse_codex({
            "rateLimits": {
                "primary": {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": 1893456000},
                "secondary": {"usedPercent": 72, "windowDurationMins": 10080, "resetsAt": None},
                "additional": {"usedPercent": 99, "windowDurationMins": 600},
            },
        })
        self.assertEqual(len(windows), 2)
        self.assertEqual((windows[0].label, windows[0].percent, windows[0].basis), ("5-hour", 12, "used"))
        self.assertIsNotNone(windows[0].reset)
        self.assertEqual(windows[1], Window("7-day", 72, "used", None, key="secondary"))

    def test_claude_reads_reported_windows_without_other_metadata(self):
        expected_reset_at = datetime(2026, 12, 8, 1, tzinfo=timezone.utc)
        windows = parse_claude(json.dumps({
            "type": "result", "subtype": "success", "is_error": False,
            "result": "Account metadata\nCurrent session: 0% used\n"
                      "Current week (all models): 15% used · resets Dec 8, 1am (UTC)\n"
                      "Current week (Opus): 3% used\nUnrelated counter: 1% used",
        }), datetime(2026, 12, 2, tzinfo=timezone.utc))
        self.assertEqual(windows, (
            Window("Current session", 0, "used", None),
            Window("Current week (all models)", 15, "used", format_time(expected_reset_at.astimezone()),
                   expected_reset_at),
            Window("Current week (Opus)", 3, "used", None),
        ))

    def test_claude_reset_falls_back_to_local_timezone_without_tzdata(self):
        from zoneinfo import ZoneInfoNotFoundError
        from quota_dashboard import reset_description

        checked = datetime(2026, 12, 2, 12, 0).astimezone()
        with patch("quota_widget.ZoneInfo", side_effect=ZoneInfoNotFoundError("No tzdata")):
            reset_at = claude_reset_at("Dec 2, 5pm (Europe/Vilnius)", checked)
        self.assertIsNotNone(reset_at)
        self.assertEqual(reset_at.hour, 17)
        self.assertEqual(reset_at.minute, 0)
        window = Window("Current session", 12, "used", format_time(reset_at), reset_at)
        self.assertEqual(reset_description(window, checked.date()), "Today, 17:00")

    def test_claude_rejects_error_payload(self):
        with self.assertRaises(SourceError):
            parse_claude('{"type":"result", "subtype":"success", "is_error":true}')

    def test_agy_reads_remaining_and_treats_epoch_as_unknown(self):
        windows = parse_agy(
            "Group\tLimit\tRemaining\tReset\n"
            "Gemini Models\tWeekly Limit Remaining\t98%\t2026-12-08T19:53:46Z\n"
            "Claude and GPT models\tFive Hour Limit Remaining\t100%\t1970-01-01T00:00:00Z\n"
            "Gemini Models\tWeekly Limit Remaining\t120%\t2026-12-08T19:53:46Z\n"
        )
        self.assertEqual(len(windows), 2)
        self.assertEqual((windows[0].label, windows[0].percent, windows[0].basis),
                         ("Gemini Models / Weekly", 98, "remaining"))
        self.assertIsNotNone(windows[0].reset)
        self.assertEqual(windows[1], Window("Third-party models (Claude / GPT) / 5-hour", 100, "remaining", None))

    def test_failed_refresh_labels_cached_results_stale(self):
        checked_at = datetime.fromisoformat("2026-12-02T03:00:00+02:00")
        failed_at = datetime.fromisoformat("2026-12-02T03:15:00+02:00")
        cached = Reading("Codex", checked_at, (Window("5-hour", 12, "used", None),))
        failed = Reading("Codex", failed_at, error="CLI timed out.")
        self.assertIn("2026-12-02 03:15+02:00 | CLI timed out.", "\n".join(reading_lines(failed, cached)))
        self.assertIn("Stale | last successful reading 2026-12-02 03:00+02:00", "\n".join(reading_lines(failed, cached)))

    def test_agy_orders_five_hour_before_weekly_within_each_group(self):
        windows = parse_agy(
            "Group\tLimit\tRemaining\tReset\n"
            "Claude and GPT models\tWeekly Limit Remaining\t100%\t2026-12-08T19:53:46Z\n"
            "Gemini Models\tWeekly Limit Remaining\t97%\t2026-12-08T19:53:46Z\n"
            "Gemini Models\tFive Hour Limit Remaining\t95%\t2026-12-02T14:53:46Z\n"
            "Claude and GPT models\tFive Hour Limit Remaining\t100%\t2026-12-02T14:53:46Z\n"
        )
        self.assertEqual(
            [window.label for window in windows],
            [
                "Gemini Models / 5-hour",
                "Gemini Models / Weekly",
                "Third-party models (Claude / GPT) / 5-hour",
                "Third-party models (Claude / GPT) / Weekly",
            ],
        )
        reading = Reading("Google Antigravity", datetime(2026, 12, 2, 12, tzinfo=timezone.utc), windows)
        groups = quota_groups(reading)
        self.assertEqual(
            [label for label, _ in groups["Gemini Models"]],
            ["5-hour", "Weekly"],
        )
        self.assertEqual(
            [label for label, _ in groups["Third-party models (Claude / GPT)"]],
            ["5-hour", "Weekly"],
        )
        lines = reading_lines(reading)
        gemini_5h = next(i for i, line in enumerate(lines) if "5-hour   5% used" in line)
        gemini_wk = next(i for i, line in enumerate(lines) if "Weekly   3% used" in line)
        self.assertLess(gemini_5h, gemini_wk)

    def test_codex_and_claude_order_short_window_before_weekly(self):
        codex_windows = parse_codex({
            "rateLimits": {
                "secondary": {"usedPercent": 16, "windowDurationMins": 10080, "resetsAt": None},
                "primary": {"usedPercent": 100, "windowDurationMins": 300, "resetsAt": None},
            },
        })
        self.assertEqual([w.label for w in codex_windows], ["5-hour", "7-day"])

        claude_windows = parse_claude(json.dumps({
            "type": "result", "subtype": "success", "is_error": False,
            "result": "Current week (Opus): 3% used\n"
                      "Current week (all models): 16% used\n"
                      "Current session: 12% used",
        }), datetime(2026, 12, 2, tzinfo=timezone.utc))
        self.assertEqual(
            [w.label for w in claude_windows],
            ["Current session", "Current week (all models)", "Current week (Opus)"],
        )

    def test_provider_login_command_resolves_or_reports_missing_cli(self):
        with patch("quota_widget.codex_executable", return_value=r"C:\bin\codex.exe"):
            cmd, msg = provider_login_command("Codex")
            self.assertEqual(cmd, [r"C:\bin\codex.exe", "login"])
            self.assertIn("Codex", msg)

        with patch("quota_widget.shutil.which", side_effect=lambda name: rf"C:\bin\{name}.exe"):
            self.assertEqual(provider_login_command("Claude Code")[0], [r"C:\bin\claude.exe", "auth", "login"])
            self.assertEqual(provider_login_command("Google Antigravity")[0], [r"C:\bin\agy.exe"])

        with patch("quota_widget.shutil.which", return_value=None):
            with self.assertRaises(SourceError):
                provider_login_command("Claude Code")
            with self.assertRaises(SourceError):
                provider_login_command("Google Antigravity")

    def test_dashboard_renders_without_error(self):
        import tkinter as tk
        from quota_dashboard import QuotaDashboard, create_app_icon

        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        root.withdraw()
        try:
            icon = create_app_icon(root)
            root.iconphoto(True, icon)
            dashboard = QuotaDashboard(
                root, lambda: None, lambda: None, quota_groups, 15,
                open_accounts=lambda _source=None: None, sign_in=lambda _source: "",
            )
            dashboard.wide = True
            dashboard.checking()
            now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
            readings = [
                Reading("Codex", now, (
                    Window("5-hour", 100, "used", None, now + timedelta(hours=2)),
                    Window("7-day", 16, "used", None, now + timedelta(days=5)),
                )),
                Reading("Claude Code", now, (
                    Window("Current session", 82, "used", None, now + timedelta(hours=3)),
                    Window("Current week (all models)", 16, "used", None, now + timedelta(days=6)),
                )),
                Reading("Google Antigravity", now, error="CLI timed out."),
            ]
            cached = {
                "Google Antigravity": Reading("Google Antigravity", now - timedelta(minutes=20), (
                    Window("Gemini Models / Weekly", 97, "remaining", None, now + timedelta(days=6)),
                    Window("Gemini Models / 5-hour", 95, "remaining", None, now + timedelta(hours=2)),
                    Window("Third-party models (Claude / GPT) / 5-hour", 100, "remaining", None),
                    Window("Third-party models (Claude / GPT) / Weekly", 100, "remaining", None),
                )),
            }
            dashboard.update(readings, cached, [])
            dashboard.fit_to_content()
            root.update_idletasks()
            self.assertEqual(len(dashboard.cards), 4)
            self.assertTrue(dashboard._fitted)

            dashboard.update(readings, {}, [])
            root.update_idletasks()
            self.assertEqual(len(dashboard.cards), 3)

            changes = []
            dashboard.on_theme_change = changes.append
            self.assertEqual(dashboard.theme_name, "light")
            dashboard.toggle_theme()
            root.update_idletasks()
            self.assertEqual(dashboard.theme_name, "dark")
            self.assertEqual(changes, ["dark"])
            dashboard.toggle_theme()
            root.update_idletasks()
            self.assertEqual(dashboard.theme_name, "light")
            self.assertEqual(changes, ["dark", "light"])
        finally:
            root.destroy()


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
        self.reset = self.now + timedelta(hours=5)
        self.sent = []
        self.rules = {"Google Antigravity": {"Gemini Models / Weekly": AlertRule(True, 80)}}

    def readings(self, remaining=20, *, checked_at=None, reset_at=None, error=None):
        windows = (
            Window("Gemini Models / Weekly", remaining, "remaining", None, reset_at),
            Window("Third-party models (Claude / GPT) / Weekly", remaining, "remaining", None, reset_at),
        )
        return [Reading("Google Antigravity", checked_at or self.now, windows, error)]

    def evaluate(self, readings, now=None):
        return evaluate_alerts(readings, self.rules, lambda *message: self.sent.append(message), now or self.now)

    def test_normalizes_and_displays_separate_antigravity_groups(self):
        lines = reading_lines(self.readings(98.1)[0])
        self.assertIn("  Gemini Models", lines)
        self.assertIn("  Third-party models (Claude / GPT)", lines)
        self.assertEqual(lines.count("    Weekly   1.9% used   |   reset unknown"), 2)

    def test_independent_thresholds_and_stale_or_failed_readings(self):
        self.evaluate(self.readings(21))
        self.evaluate(self.readings(20, error="Read failed."))
        self.evaluate(self.readings(20, checked_at=self.now - timedelta(minutes=16)))
        self.assertFalse(self.sent)
        self.evaluate(self.readings(20))
        self.assertEqual(self.sent, [
            ("Google Antigravity", "Gemini Models / Weekly: 80% used (threshold 80%)."),
        ])
        self.rules["Google Antigravity"]["Third-party models (Claude / GPT) / Weekly"] = AlertRule(True, 90)
        self.evaluate(self.readings(10))
        self.assertEqual(len(self.sent), 2)
        self.assertIn("Third-party models", self.sent[-1][1])

    def test_deduplicates_across_restart_and_reset_estimate_revision(self):
        self.evaluate(self.readings(reset_at=self.reset))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "alerts.json"
            save_rules(path, self.rules)
            self.rules = load_rules(path)
        revised = self.reset + timedelta(minutes=10)
        self.evaluate(self.readings(reset_at=revised))
        self.assertEqual(len(self.sent), 1)
        self.evaluate(self.readings(reset_at=revised, checked_at=revised), revised)
        self.assertEqual(len(self.sent), 1)
        self.evaluate(self.readings(reset_at=revised + timedelta(days=7), checked_at=revised), revised)
        self.assertEqual(len(self.sent), 2)

    def test_unknown_reset_requires_fresh_zero_usage(self):
        self.evaluate(self.readings(20))
        self.evaluate(self.readings(21))
        self.evaluate(self.readings(20))
        self.evaluate(self.readings(100, error="Read failed."))
        self.evaluate(self.readings(20))
        self.assertEqual(len(self.sent), 1)
        self.evaluate(self.readings(100))
        self.evaluate(self.readings(20))
        self.assertEqual(len(self.sent), 2)

    def test_missing_reset_timestamp_does_not_clear_a_known_active_window(self):
        self.evaluate(self.readings(reset_at=self.reset))
        self.evaluate(self.readings(100))
        self.evaluate(self.readings(reset_at=self.reset))
        self.assertEqual(len(self.sent), 1)

    def test_failed_windows_submission_can_retry(self):
        def rejected(*_message):
            raise OSError("Windows rejected the notification.")

        self.assertFalse(evaluate_alerts(self.readings(), self.rules, rejected, self.now))
        self.assertTrue(self.evaluate(self.readings()))
        self.assertEqual(len(self.sent), 1)


class NotificationChannelTests(unittest.TestCase):
    def test_channels_roundtrip_and_defaults(self):
        from notification_channels import default_channels, load_channels, save_channels

        with TemporaryDirectory() as directory:
            path = Path(directory) / "channels.json"
            self.assertTrue(load_channels(path)["desktop"]["enabled"])
            channels = default_channels()
            channels["telegram"] = {"enabled": True, "bot_token": "123:abc", "chat_id": "42"}
            save_channels(path, channels)
            loaded = load_channels(path)
            self.assertEqual(loaded["telegram"], {"enabled": True, "bot_token": "123:abc", "chat_id": "42"})
            self.assertTrue(loaded["desktop"]["enabled"])

    def test_send_telegram_posts_json_and_redacts_token_on_error(self):
        from urllib.error import HTTPError
        from notification_channels import send_telegram

        class FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        captured = {}

        def fake_urlopen(req, timeout=0):
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data.decode("utf-8"))
            captured["timeout"] = timeout
            return FakeResponse()

        secret_token = "999999:SECRET_TOKEN_XYZ"
        with patch("notification_channels.url_request.urlopen", side_effect=fake_urlopen):
            send_telegram({"bot_token": secret_token, "chat_id": "12345"}, "Codex", "5-hour: 90% used")
        self.assertEqual(captured["url"], f"https://api.telegram.org/bot{secret_token}/sendMessage")
        self.assertEqual(captured["body"], {"chat_id": "12345", "text": "Codex\n5-hour: 90% used"})

        http_err = HTTPError(f"https://api.telegram.org/bot{secret_token}/sendMessage", 401, "Unauthorized", {}, None)
        with patch("notification_channels.url_request.urlopen", side_effect=http_err):
            with self.assertRaises(OSError) as ctx:
                send_telegram({"bot_token": secret_token, "chat_id": "12345"}, "Codex", "msg")
        self.assertNotIn(secret_token, str(ctx.exception))
        self.assertIn("401", str(ctx.exception))

    def test_send_whatsapp_and_sms_via_twilio(self):
        from urllib.parse import parse_qs
        from notification_channels import send_twilio

        requests = []

        class FakeResponse:
            status = 201

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        def fake_urlopen(req, timeout=0):
            requests.append((req.full_url, dict(req.header_items()), parse_qs(req.data.decode("utf-8"))))
            return FakeResponse()

        cfg = {
            "account_sid": "AC123",
            "auth_token": "tok_secret",
            "from_number": "+14155238886",
            "to_number": "+37060000000",
        }
        with patch("notification_channels.url_request.urlopen", side_effect=fake_urlopen):
            send_twilio(cfg, "Codex", "5-hour: 90% used", whatsapp=True)
            send_twilio(cfg, "Codex", "5-hour: 90% used", whatsapp=False)

        self.assertEqual(requests[0][0], "https://api.twilio.com/2010-04-01/Accounts/AC123/Messages.json")
        self.assertTrue(requests[0][1]["Authorization"].startswith("Basic "))
        self.assertEqual(requests[0][2]["From"], ["whatsapp:+14155238886"])
        self.assertEqual(requests[0][2]["To"], ["whatsapp:+37060000000"])
        self.assertEqual(requests[1][2]["From"], ["+14155238886"])
        self.assertEqual(requests[1][2]["To"], ["+37060000000"])

    def test_send_email_smtp_starttls(self):
        from notification_channels import send_email

        with patch("notification_channels.smtplib.SMTP") as mock_smtp:
            smtp = mock_smtp.return_value.__enter__.return_value
            send_email({
                "host": "smtp.example.com", "port": 587, "username": "bot@example.com",
                "password": "app-password", "from_addr": "", "to_addr": "user@example.com", "use_tls": True,
            }, "Claude Code", "Current session: 85% used")

        mock_smtp.assert_called_once_with("smtp.example.com", 587, timeout=10)
        smtp.starttls.assert_called_once()
        smtp.login.assert_called_once_with("bot@example.com", "app-password")
        smtp.send_message.assert_called_once()

    def test_send_webhook_rejects_non_http_and_posts_json(self):
        from notification_channels import send_webhook

        with self.assertRaises(OSError):
            send_webhook({"url": "file:///etc/passwd"}, "Codex", "msg")

        captured = {}

        class FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        def fake_urlopen(req, timeout=0):
            captured["headers"] = dict(req.header_items())
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return FakeResponse()

        with patch("notification_channels.url_request.urlopen", side_effect=fake_urlopen):
            send_webhook({"url": "https://ntfy.sh/test-topic", "auth_header": "Bearer abc"}, "Codex", "95% used")
        self.assertEqual(captured["headers"]["Authorization"], "Bearer abc")
        self.assertEqual(captured["body"], {"app": "Agent Quotas", "title": "Codex", "message": "95% used"})

    def test_centered_geometry_supports_negative_secondary_monitor(self):
        from quota_dashboard import centered_geometry

        self.assertEqual(centered_geometry(-1920, 100, 720, 475, 420, 300), "420x300+-1770+187")

    def test_launch_in_terminal_uses_cmd_k_on_windows(self):
        import platform_support

        with patch.object(platform_support.sys, "platform", "win32"), \
             patch("platform_support.subprocess.Popen") as mock_popen:
            platform_support.launch_in_terminal([r"C:\bin\codex.exe", "login"])
        args, kwargs = mock_popen.call_args
        self.assertEqual(args[0], ["cmd.exe", "/k", r"C:\bin\codex.exe", "login"])
        self.assertIn("creationflags", kwargs)

    def test_codex_executable_prefers_exe_over_cmd_on_windows(self):
        import quota_widget

        with patch.object(quota_widget.sys, "platform", "win32"), \
             patch("quota_widget.shutil.which", side_effect=lambda name: r"C:\bin\codex.exe" if name == "codex.exe" else r"C:\npm\codex.CMD"):
            self.assertEqual(quota_widget.codex_executable(), r"C:\bin\codex.exe")

    def test_cached_readings_roundtrip_and_corrupt_file_fallback(self):
        from quota_widget import load_cached_readings, save_cached_readings

        now = datetime(2026, 12, 2, 12, 30, tzinfo=timezone.utc)
        reset_at = now + timedelta(hours=4)
        sample = {
            "Codex": Reading("Codex", now, (
                Window("5-hour", 42, "used", "2026-12-02 16:30+00:00", reset_at, "primary"),
            )),
            "Google Antigravity": Reading("Google Antigravity", now, (
                Window("Gemini Models / 5-hour", 95, "remaining", None, None),
            )),
        }
        with TemporaryDirectory() as directory:
            cache_file = Path(directory) / "last_readings.json"
            self.assertEqual(load_cached_readings(cache_file), {})
            save_cached_readings(cache_file, sample)
            loaded = load_cached_readings(cache_file)
            self.assertEqual(loaded, sample)
            cache_file.write_text("{corrupt", encoding="utf-8")
            self.assertEqual(load_cached_readings(cache_file), {})


class SystemTrayTests(unittest.TestCase):
    def test_detect_tray_backend_by_os(self):
        import os
        from system_tray import detect_tray_backend

        self.assertEqual(detect_tray_backend("win32"), "win32")

        with patch("system_tray.find_spec", return_value=object()):
            self.assertEqual(detect_tray_backend("darwin"), "pystray")
            with patch.dict(os.environ, {"DISPLAY": ":0"}, clear=False):
                self.assertEqual(detect_tray_backend("linux"), "pystray")
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(detect_tray_backend("linux"), "none")

        with patch("system_tray.find_spec", return_value=None):
            self.assertEqual(detect_tray_backend("darwin"), "none")
            with patch.dict(os.environ, {"DISPLAY": ":0"}, clear=False):
                self.assertEqual(detect_tray_backend("linux"), "none")

    def test_build_tray_ico_bytes_valid_header(self):
        import struct
        from system_tray import build_tray_ico_bytes

        data = build_tray_ico_bytes()
        reserved, kind, count = struct.unpack("<HHH", data[:6])
        width, height = data[6], data[7]
        self.assertEqual((reserved, kind, count, width, height), (0, 1, 1, 32, 32))
        self.assertEqual(len(data), 6 + 16 + 40 + 32 * 32 * 4 + 32 * 4)

    def test_format_tray_tooltip_summarizes_highest_usage(self):
        from system_tray import format_tray_tooltip

        now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
        readings = [
            Reading("Codex", now, (
                Window("5-hour", 100, "used", None),
                Window("7-day", 16, "used", None),
            )),
            Reading("Claude Code", now, (
                Window("Current session", 12, "used", None),
                Window("Current week (all models)", 16, "used", None),
            )),
            Reading("Google Antigravity", now, (
                Window("Gemini Models / 5-hour", 55, "remaining", None),
                Window("Gemini Models / Weekly", 86, "remaining", None),
                Window("Third-party models (Claude / GPT) / 5-hour", 100, "remaining", None),
                Window("Third-party models (Claude / GPT) / Weekly", 100, "remaining", None),
            )),
        ]
        tooltip = format_tray_tooltip(readings)
        self.assertEqual(
            tooltip,
            "Agent Quotas\nCodex: 100% / 16% wk\nClaude: 12% / 16% wk\nAGY Gemini: 45% / 14% wk\nAGY Claude/GPT: 0% / 0% wk",
        )
        self.assertLessEqual(len(tooltip), 127)
        self.assertEqual(format_tray_tooltip([]), "Agent Quotas")

    def test_app_icon_assets_exist_and_valid(self):
        import struct
        from platform_support import app_asset_path

        ico_path = app_asset_path("agent-quotas.ico")
        png_path = app_asset_path("agent-quotas.png")
        self.assertTrue(ico_path.is_file())
        self.assertTrue(png_path.is_file())

        ico_data = ico_path.read_bytes()
        reserved, kind, count = struct.unpack("<HHH", ico_data[:6])
        self.assertEqual((reserved, kind), (0, 1))
        self.assertGreaterEqual(count, 4)

        png_data = png_path.read_bytes()
        self.assertTrue(png_data.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_dashboard_fit_to_content_is_snug_without_bottom_gap(self):
        import tkinter as tk
        from quota_dashboard import QuotaDashboard

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        root.withdraw()
        try:
            dashboard = QuotaDashboard(root, lambda: None, lambda: None, quota_groups, 15)
            now = datetime(2026, 12, 2, 17, 46, tzinfo=timezone.utc)
            readings = [
                Reading("Codex", now, (
                    Window("5-hour", 0, "used", None, now + timedelta(hours=5)),
                    Window("7-day", 16, "used", None, now + timedelta(days=7)),
                )),
                Reading("Claude Code", now, (
                    Window("Current session", 0, "used", None),
                    Window("Current week (all models)", 17, "used", None, now + timedelta(days=6)),
                )),
                Reading("Google Antigravity", now, (
                    Window("Gemini Models / 5-hour", 95, "remaining", None, now + timedelta(hours=4)),
                    Window("Gemini Models / Weekly", 82, "remaining", None, now + timedelta(days=6)),
                    Window("Third-party models (Claude / GPT) / 5-hour", 100, "remaining", None),
                    Window("Third-party models (Claude / GPT) / Weekly", 100, "remaining", None),
                )),
            ]
            dashboard.update(readings, {r.source: r for r in readings}, [])
            dashboard.fit_to_content()
            root.deiconify()
            root.update()
            geom = root.geometry().split("+")[0]
            _w, h = (int(part) for part in geom.split("x"))
            expected = dashboard.header.winfo_reqheight() + dashboard.grid.winfo_reqheight() + dashboard.footer_wrap.winfo_reqheight()
            self.assertLessEqual(abs(h - expected), 45)
            self.assertLess(h, 620)
        finally:
            root.destroy()

    def test_set_windows_app_id_calls_shell32(self):
        from unittest.mock import MagicMock
        import platform_support

        fake_windll = MagicMock()
        with patch.object(platform_support.sys, "platform", "win32"), \
             patch.object(platform_support.ctypes, "windll", fake_windll, create=True):
            platform_support.set_windows_app_id("gorodonoff.AgentQuotas")
        fake_windll.shell32.SetCurrentProcessExplicitAppUserModelID.assert_called_once_with("gorodonoff.AgentQuotas")

    def test_install_desktop_shortcut_linux_and_macos_and_windows(self):
        from platform_support import install_desktop_shortcut

        with TemporaryDirectory() as directory:
            base = Path(directory)
            linux_paths = install_desktop_shortcut(base_dir=base / "linux", platform="linux")
            self.assertEqual(len(linux_paths), 1)
            desktop_text = linux_paths[0].read_text(encoding="utf-8")
            self.assertIn("Name=Agent Quotas", desktop_text)
            self.assertIn("Terminal=false", desktop_text)
            self.assertIn("StartupWMClass=AgentQuotas", desktop_text)

            mac_paths = install_desktop_shortcut(base_dir=base / "mac", platform="darwin")
            self.assertEqual(len(mac_paths), 1)
            self.assertTrue((mac_paths[0] / "Contents" / "Info.plist").is_file())
            self.assertTrue((mac_paths[0] / "Contents" / "MacOS" / "AgentQuotas").is_file())

            with patch("platform_support.subprocess.run") as mock_run:
                win_paths = install_desktop_shortcut(base_dir=base / "win", platform="win32")
            self.assertEqual(len(win_paths), 1)
            self.assertEqual(win_paths[0].name, "Agent Quotas.lnk")
            mock_run.assert_called_once()
            ps_cmd = mock_run.call_args[0][0][-1]
            self.assertIn("WScript.Shell", ps_cmd)
            self.assertIn("agent-quotas.ico", ps_cmd)

    def test_dashboard_cards_remain_visible_after_second_update(self):
        import tkinter as tk
        from quota_dashboard import QuotaDashboard

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        root.withdraw()
        try:
            dashboard = QuotaDashboard(root, lambda: None, lambda: None, quota_groups, 15)
            now = datetime(2026, 12, 2, 18, 10, tzinfo=timezone.utc)
            readings = [
                Reading("Codex", now, (
                    Window("5-hour", 2, "used", None, now + timedelta(hours=5)),
                    Window("7-day", 16, "used", None, now + timedelta(days=7)),
                )),
                Reading("Claude Code", now, (
                    Window("Current session", 0, "used", None),
                    Window("Current week (all models)", 17, "used", None, now + timedelta(days=6)),
                )),
                Reading("Google Antigravity", now, (
                    Window("Gemini Models / 5-hour", 84, "remaining", None, now + timedelta(hours=4)),
                    Window("Gemini Models / Weekly", 78, "remaining", None, now + timedelta(days=6)),
                    Window("Third-party models (Claude / GPT) / 5-hour", 100, "remaining", None),
                    Window("Third-party models (Claude / GPT) / Weekly", 100, "remaining", None),
                )),
            ]
            dashboard.update(readings, {r.source: r for r in readings}, [])
            dashboard.fit_to_content()
            root.deiconify()
            root.update()

            # Simulate background refresh completing after window is visible
            dashboard.update(readings, {r.source: r for r in readings}, [])
            root.update()

            self.assertEqual(len(dashboard.cards), 4)
            for card in dashboard.cards:
                self.assertGreaterEqual(card.winfo_height(), 100)
            _w, h = (int(part) for part in root.geometry().split("+")[0].split("x"))
            expected = dashboard.header.winfo_reqheight() + dashboard.grid.winfo_reqheight() + dashboard.footer_wrap.winfo_reqheight()
            self.assertLessEqual(abs(h - expected), 50)
            self.assertLess(h, 650)
        finally:
            root.destroy()

    def test_apply_window_icon_win32_sends_wm_seticon(self):
        from unittest.mock import MagicMock
        import platform_support

        fake_windll = MagicMock()
        fake_windll.user32.GetAncestor.return_value = 12345
        fake_windll.user32.LoadImageW.side_effect = [111, 222]
        fake_root = MagicMock()
        fake_root.winfo_id.return_value = 999
        ico_path = platform_support.app_asset_path("agent-quotas.ico")

        with patch.object(platform_support.sys, "platform", "win32"), \
             patch.object(platform_support.ctypes, "windll", fake_windll, create=True):
            applied = platform_support.apply_window_icon_win32(fake_root, ico_path)

        self.assertTrue(applied)
        self.assertEqual(fake_windll.user32.SendMessageW.call_count, 2)
        self.assertEqual(fake_root._win_hicons, (111, 222))


if __name__ == "__main__":
    unittest.main()
