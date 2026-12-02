from datetime import datetime, timedelta, timezone
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from quota_alerts import AlertRule, load_rules, save_rules
from quota_widget import (
    Reading, SourceError, Window, evaluate_alerts, parse_agy, parse_claude, parse_codex, reading_lines,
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
        windows = parse_claude(json.dumps({
            "type": "result", "subtype": "success", "is_error": False,
            "result": "Account metadata\nCurrent session: 0% used\n"
                      "Current week (all models): 15% used · resets Dec 8, 1am (UTC)\n"
                      "Current week (Opus): 3% used\nUnrelated counter: 1% used",
        }), datetime(2026, 12, 2, tzinfo=timezone.utc))
        self.assertEqual(windows, (
            Window("Current session", 0, "used", None),
            Window("Current week (all models)", 15, "used", "Dec 8, 1am (UTC)",
                   datetime(2026, 12, 8, 1, tzinfo=timezone.utc)),
            Window("Current week (Opus)", 3, "used", None),
        ))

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


if __name__ == "__main__":
    unittest.main()
