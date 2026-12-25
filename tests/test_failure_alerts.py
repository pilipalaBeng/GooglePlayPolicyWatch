"""离线验证连续失败告警：不访问网络，不真实发信。"""

import contextlib
import io
import pathlib
import shutil
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import sources  # noqa: E402
import watch  # noqa: E402

URLS = dict(sources.SOURCES)


class Adapter:
    """记录待发邮件的假通道；可模拟 SMTP 不可用。"""

    def __init__(self, fail=False):
        self.fail = fail
        self.sent = []

    def send_mail(self, cfg, subject, body):
        if self.fail:
            raise RuntimeError("SMTP not_sent: credentials_missing")
        self.sent.append((subject, body))

    def interpret(self, *args, **kwargs):
        raise AssertionError("告警不应调用模型")

    def popup(self, *args, **kwargs):
        raise AssertionError("告警不应弹窗")


class FailureAlertTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="gpw-alert-"))
        self.db = watch.connect(self.root)
        self.adapter = Adapter()

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.root, ignore_errors=True)

    def day(self, day, *, ok=False, keys=("announcements",)):
        def fetch(key):
            if not ok:
                raise sources.SourceError("HTTPS request failed")
            return "stable policy body"

        with contextlib.redirect_stdout(io.StringIO()):
            watch.collect(self.db, list(keys), fetch, get_time=lambda: f"{day}T09:00:00+08:00")

    def alerts(self, adapter=None):
        return watch.process_failures(self.db, URLS, {}, adapter or self.adapter)

    def test_no_alert_after_one_failure(self):
        self.day("2026-01-01")
        self.assertTrue(self.alerts())
        self.assertEqual(self.adapter.sent, [])

    def test_alert_on_second_consecutive_failure(self):
        self.day("2026-01-01")
        self.alerts()
        self.day("2026-01-02")
        self.assertTrue(self.alerts())
        self.assertEqual(len(self.adapter.sent), 1)
        subject, body = self.adapter.sent[0]
        self.assertIn("连续失败", subject)
        self.assertIn("announcements", subject)
        self.assertIn("连续失败：2 次（2026-01-01 至 2026-01-02）", body)
        self.assertIn("HTTPS request failed", body)
        self.assertIn("尚无成功基线", body)
        self.assertEqual(self.db.execute("SELECT count(*) FROM events").fetchone()[0], 0)

    def test_alert_once_then_weekly_reminder(self):
        days = [f"2026-01-{n:02d}" for n in range(1, 11)]
        for day in days:
            self.day(day)
            self.alerts()
        self.assertEqual(len(self.adapter.sent), 2)
        self.assertIn("连续失败：9 次", self.adapter.sent[1][1])
        state = self.db.execute("SELECT alerted_day,alerted_streak FROM failure_alerts").fetchone()
        self.assertEqual(tuple(state), ("2026-01-09", 9))

    def test_recovery_mail_once(self):
        self.day("2026-01-01")
        self.alerts()
        self.day("2026-01-02")
        self.alerts()
        self.assertEqual(len(self.adapter.sent), 1)
        self.day("2026-01-03", ok=True)
        self.assertTrue(self.alerts())
        self.assertEqual(len(self.adapter.sent), 2)
        self.assertIn("已恢复", self.adapter.sent[1][0])
        self.assertIn("2026-01-03T09:00:00+08:00", self.adapter.sent[1][1])
        self.day("2026-01-04", ok=True)
        self.alerts()
        self.assertEqual(len(self.adapter.sent), 2)
        state = self.db.execute("SELECT resolved_day FROM failure_alerts").fetchone()
        self.assertEqual(state["resolved_day"], "2026-01-03")

    def test_started_rows_count_as_failures(self):
        with self.db:
            for day in ("2026-01-01", "2026-01-02"):
                self.db.execute("INSERT INTO checks(day,source,started,status) VALUES(?,?,?,'started')",
                                (day, "announcements", f"{day}T09:00:00+08:00"))
        self.assertTrue(self.alerts())
        self.assertEqual(len(self.adapter.sent), 1)
        self.assertIn("运行中断，未完成", self.adapter.sent[0][1])

    def test_two_sources_share_one_mail(self):
        self.day("2026-01-01", keys=("announcements", "deadlines"))
        self.alerts()
        self.day("2026-01-02", keys=("announcements", "deadlines"))
        self.assertTrue(self.alerts())
        self.assertEqual(len(self.adapter.sent), 1)
        subject, body = self.adapter.sent[0]
        self.assertIn("announcements、deadlines", subject)
        self.assertEqual(body.count("来源："), 2)

    def test_mail_failure_is_retried_without_losing_alert(self):
        self.day("2026-01-01")
        self.alerts()
        self.day("2026-01-02")
        failing = Adapter(fail=True)
        self.assertFalse(self.alerts(failing))
        self.assertEqual(self.db.execute("SELECT count(*) FROM failure_alerts").fetchone()[0], 0)
        self.assertTrue(self.alerts())
        self.assertEqual(len(self.adapter.sent), 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM failure_alerts").fetchone()[0], 1)

    def test_no_check_means_no_alert(self):
        self.assertTrue(self.alerts())
        self.assertEqual(self.adapter.sent, [])

    def test_empty_body_still_rejected(self):
        with self.assertRaises(ValueError):
            watch.record_success(self.db, "announcements", "  ", "2026-01-01T09:00:00+08:00")


if __name__ == "__main__":
    unittest.main(verbosity=2)
