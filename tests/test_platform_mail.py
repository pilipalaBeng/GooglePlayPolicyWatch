"""三平台晨检通知：仅用临时 SQLite、模拟邮件和模型响应。"""

import contextlib
import difflib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import channels  # noqa: E402
import sources  # noqa: E402
import watch  # noqa: E402


PLATFORMS = {
    "【Google Play】": ("announcements", "deadlines", "requirements", "requirements_memory"),
    "【苹果 App Store】": ("apple_review", "apple_requirements"),
    "【鸿蒙 HarmonyOS】": ("harmony_review", "harmony_requirements"),
}


def verdict(kind, old, new):
    return dict(kind=kind, summary="核对变更。", old_quote=old, new_quote=new, effective="原文未说明", action="核对原文。")


class PlatformMailTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = watch.connect(self.root)
        self.addCleanup(self.db.close)
        self.adapter = Mock(spec=["interpret", "send_mail", "popup"])
        self.adapter.interpret.return_value = verdict("material", "旧条款", "新条款")

    def day(self, day, *, failed=(), changed=()):
        def fetch(key):
            if key in failed:
                raise sources.SourceError("HTTP 429")
            return "新条款" if key in changed else "旧条款"

        with contextlib.redirect_stdout(io.StringIO()):
            return watch.collect(self.db, sources.SOURCES, fetch, lambda: f"2026-12-{day:02d}T09:00:00+08:00")

    def events(self):
        return watch.process_events(self.db, self.root, sources.SOURCES, {}, self.adapter)

    def alerts(self):
        return watch.process_failures(self.db, sources.SOURCES, {}, self.adapter)

    def mails(self):
        return [call.args[1:] for call in self.adapter.send_mail.call_args_list]

    def test_initial_snapshot_is_silent_and_failure_does_not_block_other_platforms(self):
        self.assertTrue(self.day(1))
        self.assertTrue(self.day(1, changed=sources.SOURCES))  # 同日不抓第二次
        self.assertTrue(self.day(2))
        self.assertTrue(self.events())
        self.assertTrue(self.alerts())
        self.assertEqual(self.adapter.mock_calls, [])
        self.assertFalse(self.day(3, failed={"apple_review"}, changed={"harmony_review", "announcements"}))
        self.assertTrue(self.events())
        self.assertEqual({title for title, _ in self.mails()}, {
            "【Google Play】政策 #1 条款变化 · 政策公告", "【鸿蒙 HarmonyOS】政策 #2 条款变化 · 华为应用市场通用指南"})
        row = self.db.execute("SELECT body FROM sources WHERE source='apple_review'").fetchone()
        self.assertEqual(row[0], "旧条款")

    def test_raw_once_then_supplement_once_with_same_platform_and_number(self):
        self.day(1)
        self.day(2, changed=sources.SOURCES)
        self.adapter.interpret.side_effect = RuntimeError("模型未配置")
        self.assertFalse(self.events())
        self.assertFalse(self.events())
        self.adapter.interpret.side_effect = None
        self.adapter.interpret.return_value = verdict("uncertain", "旧条款", "新条款")
        self.assertTrue(self.events())
        self.assertTrue(self.events())
        rows = self.db.execute("SELECT id,source,raw_sent,final_sent FROM events").fetchall()
        self.assertEqual(len(rows), 8)
        sent = dict(self.mails())
        self.assertEqual(len(self.mails()), 16)
        popups = {call.args[0]: call.args[1] for call in self.adapter.popup.call_args_list}
        self.assertEqual(self.adapter.popup.call_count, 8)
        for eid, key, raw_sent, final_sent in rows:
            prefix = next(p for p, keys in PLATFORMS.items() if key in keys)
            label = sources.source_info(key).label
            raw = f"{prefix}政策 #{eid} 原文有变化，待解读 · {label}"
            supplement = f"{prefix}政策 #{eid} 解读补充：待人工核验 · {label}"
            self.assertEqual((raw_sent, final_sent), (1, 1))
            self.assertIn(raw, popups)
            self.assertNotIn("英文", popups[raw])
            for title in (raw, supplement):
                self.assertIn(title, sent)
                self.assertIn("官方原文：" + sources.SOURCES[key], sent[title])
                self.assertIn("原文差异", sent[title])
                self.assertIn("+新条款", sent[title])
                self.assertNotIn("英文", sent[title])

    def test_alert_weekly_reminder_and_recovery_are_each_split_by_platform(self):
        for day in range(1, 11):
            self.day(day, failed=sources.SOURCES if day < 10 else ())
            self.assertTrue(self.alerts())
            mails = self.mails()
            self.adapter.send_mail.reset_mock()
            if day not in (2, 9, 10):
                self.assertEqual(mails, [])
                continue
            self.assertEqual(len(mails), 3)
            for prefix, keys in PLATFORMS.items():
                [(title, body)] = [m for m in mails if m[0].startswith(prefix)]
                self.assertIn("已恢复" if day == 10 else "连续失败", title)
                self.assertIn("、".join(keys), title)
                self.assertNotIn("英文", body)
                for key, url in sources.SOURCES.items():
                    self.assertEqual(url in body, key in keys)
        self.adapter.interpret.assert_not_called()

    def test_only_failed_group_retried_for_alert_and_recovery(self):
        def fail_apple(cfg, subject, body):
            if subject.startswith("【苹果 App Store】"):
                raise RuntimeError("offline failure")

        self.day(1, failed=sources.SOURCES)
        for day in (2, 3):
            self.day(day, failed=sources.SOURCES if day == 2 else ())
            self.adapter.send_mail.side_effect = fail_apple
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertFalse(self.alerts())
            self.assertEqual(len(self.mails()), 3)
            self.adapter.send_mail.reset_mock(side_effect=True)
            self.assertTrue(self.alerts())
            self.assertTrue(self.alerts())
            [(title, body)] = self.mails()
            self.assertTrue(title.startswith("【苹果 App Store】"))
            self.assertIn("连续失败" if day == 2 else "已恢复", title)
            self.assertEqual(body.count("来源："), 2)
            self.adapter.send_mail.reset_mock()

    def test_recovery_does_not_merge_with_new_alert_on_same_platform(self):
        self.day(1, failed={"apple_review"})
        self.day(2, failed={"apple_review", "apple_requirements"})
        self.assertTrue(self.alerts())
        self.adapter.send_mail.reset_mock()
        self.day(3, failed={"apple_requirements"})
        self.assertTrue(self.alerts())
        self.assertEqual(len(self.mails()), 2)
        for title, body in self.mails():
            self.assertTrue(title.startswith("【苹果 App Store】"))
            key = "apple_review" if "已恢复" in title else "apple_requirements"
            self.assertIn(sources.SOURCES[key], body)
            self.assertEqual(body.count("来源："), 1)


class EditorialGuardTests(unittest.TestCase):
    def editorial(self, old, new):
        cfg = {"model_url": "https://model.invalid/chat/completions", "model_id": "offline"}
        diff = "\n".join(difflib.unified_diff([old], [new], lineterm=""))
        message = {"role": "assistant", "content": json.dumps(verdict("editorial", old, new))}
        reply = json.dumps({"choices": [{"finish_reason": "stop", "message": message}]}).encode()
        with patch.dict(os.environ, {"GPW_MODEL_KEY": "offline-test-token", "GPW_SMTP_PASSWORD": ""}), \
                patch.object(channels, "_post", return_value=reply):
            result = channels.interpret(cfg, url=sources.SOURCES["harmony_review"], old=old, new=new, diff=diff)
        return result["kind"]

    def test_full_quotes_do_not_allow_silent_rule_or_threshold_changes(self):
        for before, after in (("必须", "可以"), ("允许", "不允许"), ("不得", "应当"), ("禁止", "允许"),
                              ("不超过4GB", "不超过2GB"), ("4GB", "4MB"), ("15个汉字", "16个汉字"),
                              ("≥10", "≤10"), (">=10", ">10"), ("2027年1月", "2027年2月"),
                              ("must", "may")):
            with self.subTest(before=before, after=after):
                self.assertEqual(self.editorial(f"要求：{before}。", f"要求：{after}。"), "uncertain")

    def test_unit_spacing_is_editorial_but_units_numbers_and_token_boundaries_matter(self):
        self.assertEqual(self.editorial("上限4 GB。", "上限4GB。"), "editorial")
        self.assertEqual(self.editorial("上限4 GB。", "上限4 MB。"), "uncertain")
        self.assertEqual(self.editorial("上限4 GB。", "上限3GB。"), "uncertain")
        self.assertEqual(self.editorial("上限1 4 GB。", "上限14GB。"), "uncertain")

    def test_plain_copy_edit_still_archives(self):
        self.assertEqual(self.editorial("应用须提供隐私政策。", "应用须提供隐私声明。"), "editorial")


if __name__ == "__main__":
    unittest.main()
