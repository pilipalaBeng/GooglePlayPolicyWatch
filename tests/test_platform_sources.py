"""三平台来源白名单、离线正文及单次 HTTPS 传输契约。"""

import pathlib
import sys
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import sources  # noqa: E402

GOOGLE = "https://support.google.com/googleplay/android-developer/"
APPLE = "https://developer.apple.com"
HUAWEI = "https://developer.huawei.com/consumer/cn/doc/doccenter-submission/"
PAGES = {
    "announcements": ("Google Play", "政策公告", GOOGLE + "announcements/13412212?hl=en"),
    "deadlines": ("Google Play", "政策截止日期", GOOGLE + "table/12921780?hl=en"),
    "requirements": ("Google Play", "产品要求", GOOGLE + "topic/18850941?hl=en"),
    "requirements_memory": ("Google Play", "内存与 DEX 要求", GOOGLE + "answer/18852573?hl=en"),
    "apple_review": ("苹果 App Store", "审核指南", APPLE + "/app-store/review/guidelines/"),
    "apple_requirements": ("苹果 App Store", "上架要求", APPLE + "/support/upcoming-requirements/"),
    "harmony_review": ("鸿蒙 HarmonyOS", "华为应用市场通用指南", HUAWEI + "50104"),
    "harmony_requirements": ("鸿蒙 HarmonyOS", "上架要求", HUAWEI + "agc-help-release-app-prepare-0000002306311921"),
}


APPLE_REVIEW = f"""<html lang="en"><head><title>App Review Guidelines - Apple Developer</title>
<link rel="canonical" href="{PAGES['apple_review'][2]}"></head><body>
<main id="main"><h1>App Review Guidelines</h1><section class="section section-guidelines">
<div>Sidebar noise</div><div id="content-container"><nav>Navigation</nav><script>volatile</script>
<h3 id="safety">1. Safety</h3><ul><li>1.1 Apps must protect children.</li></ul>
<h3 id="performance">2. Performance</h3><p>Test your app before submission.</p>
<h3 id="business">3. Business</h3><p>Apps must explain subscription fees.</p>
<h3 id="design">4. Design</h3><p>Use the platform interface conventions.</p>
<h3 id="legal">5. Legal</h3><p>Comply with all applicable laws.</p>
<p aria-hidden="true">Invisible</p><p>Last Updated: <a href="/news/?id=42&amp;utm_source=a">October 16, 2026</a></p>
</div></section></main><footer>Footer</footer></body></html>"""

ITEM = """<article class="divider requirement-item"><div class="requirement-content">
<a href="/support/requirement-1"><h2 class="category-title">SDK minimum requirements</h2></a>
<h5 class="rn-date lighter">Since April 28, 2026</h5>
<p class="rn-description"><p>Apps must target iOS 13 or later.</p><p><a href="/ios/?utm_medium=x">Learn about the SDK</a></p></p>
<p style="display:none">Keywords</p></div></article>"""
APPLE_REQUIREMENTS = f"""<html lang="en"><head><title>Upcoming Requirements - Support - Apple Developer</title>
<link rel="canonical" href="{PAGES['apple_requirements'][2]}"></head><body><main id="main">
<article><h1>Upcoming Requirements</h1>{ITEM}{ITEM.replace('SDK minimum', 'Other')}</article></main></body></html>"""

HARMONY_REVIEW = """# 应用审核指南

## 1. 应用信息
1.1 应用名称不得超过15个汉字。
![](https://image.example/code.png?HW-CC-Date=day&HW-CC-Sign=temporary "点击放大")
## 7. 用户隐私
7.1 应用必须提供[隐私声明](https://developer.huawei.com/privacy?docScope=all&utm_source=a#rules)。
## 13. 不收录类型
1. 应用不得包含违法内容。![示例说明](https://image.example/code.png?HW-CC-Sign=temporary)
"""
HARMONY_REQUIREMENTS = """# 发布准备工作
## 了解上架规则
阅读[审核指南](https://developer.huawei.com/consumer/cn/doc/doccenter-submission/50104)。
## 准备应用软件包
|检查项|说明|
|:----|----:|
|APP包名|必须与创建HarmonyOS应用时的包名一致。|
|APP包大小|不超过4GB。|
|API Level|APP包使用的API Level ≥ 10。|

## 准备发布信息与素材
|准备项|说明|发布中国大陆地区的应用|发布非中国大陆地区的应用|
|---|---|---|---|
|隐私声明|提供隐私政策地址。|涉及|涉及|
"""


class SourceRegistryTests(unittest.TestCase):
    def test_display_urls_and_immutable_source_metadata(self):
        self.assertEqual(sources.SOURCES, {k: v[2] for k, v in PAGES.items()})
        for key, expected in PAGES.items():
            with self.subTest(key=key):
                info = sources.source_info(key)
                self.assertEqual((info.platform, info.label, info.url), expected)
                self.assertEqual((info.language, info.media_type),
                                 ("zh-CN", "text/markdown") if key.startswith("harmony_") else ("en", "text/html"))
                with self.assertRaises(AttributeError):
                    info.url = "https://example.org/"

    def test_unregistered_public_key_never_opens_connection(self):
        with patch.dict(sources.SOURCES, {"other": "https://example.org/"}), \
                patch("http.client.HTTPSConnection") as connect:
            for key in ("other", None, []):
                with self.assertRaises(sources.SourceError):
                    sources.source_info(key)
                with self.assertRaises(sources.SourceError):
                    sources.policy_body(key, HARMONY_REVIEW)
                with self.assertRaises(sources.SourceError):
                    sources.fetch_body(key)
            connect.assert_not_called()


class PolicyBodyTests(unittest.TestCase):
    def test_apple_review_preserves_clauses_and_ignores_page_chrome(self):
        body = sources.policy_body("apple_review", APPLE_REVIEW)
        for text in ("App Review Guidelines", "1.1 Apps must protect children.", "5. Legal",
                     "October 16, 2026", APPLE + "/news/?id=42"):
            self.assertIn(text, body)
        for text in ("Sidebar", "Invisible", "volatile", "Navigation", "Footer", "utm_source"):
            self.assertNotIn(text, body)
        noise = APPLE_REVIEW.replace("utm_source=a", "utm_source=b").replace("volatile", "updated")
        self.assertEqual(body, sources.policy_body("apple_review", noise))

    def test_apple_review_rejects_wrong_identity_hidden_or_partial_content(self):
        for old, new in (("lang=\"en\"", "lang=\"fr\""), ("/guidelines/", "/other/"),
                         (" - Apple Developer", " - Apple"), ("<h1>", "<h1>Wrong "),
                         ('id="main"', 'id="other"'), ('class="section section-guidelines"', "hidden"),
                         ('id="content-container"', 'id="content-container" hidden'),
                         ('id="legal"', 'id="missing"'), ("Apps must explain subscription fees.", "Loading"),
                         ("</main>", '<input type="password"></main>'), ("</html>", "")):
            with self.subTest(old=old), self.assertRaises(sources.SourceError):
                sources.policy_body("apple_review", APPLE_REVIEW.replace(old, new))

    def test_apple_requirements_preserves_each_record_and_detects_date_change(self):
        body = sources.policy_body("apple_requirements", APPLE_REQUIREMENTS)
        for text in ("SDK minimum requirements", "Other requirements", "Since April 28, 2026",
                     "iOS 13 or later", APPLE + "/support/requirement-1", APPLE + "/ios/"):
            self.assertIn(text, body)
        self.assertNotIn("Keywords", body)
        self.assertNotIn("utm_medium", body)
        self.assertNotEqual(body, sources.policy_body("apple_requirements", APPLE_REQUIREMENTS.replace("28,", "29,")))

    def test_one_broken_requirement_invalidates_the_whole_page(self):
        for old, new in (("requirement-item", "broken"), ("requirement-content", "broken"),
                         ("category-title", "wrong"), ("SDK minimum requirements", ""), ("rn-date", "missing"),
                         ("April 28, 2026", "April 31, 2026"), ("April 28, 2026", "Loading 28, 2026"),
                         ("Since April 28, 2026", "Loading"), ("Apps must target iOS 13 or later.", ""),
                         ("Apps must target iOS 13 or later.", "Please wait")):
            with self.subTest(old=old, new=new), self.assertRaises(sources.SourceError):
                sources.policy_body("apple_requirements", APPLE_REQUIREMENTS.replace(old, new, 1))

    def test_huawei_review_drops_image_urls_but_keeps_alt_and_public_links(self):
        body = sources.policy_body("harmony_review", HARMONY_REVIEW)
        for text in ("1.1 应用名称不得超过15个汉字。", "https://developer.huawei.com/privacy?docScope=all#rules", "示例说明"):
            self.assertIn(text, body)
        for text in ("image.example", "HW-CC", "utm_source", "点击放大", "\n\n"):
            self.assertNotIn(text, body)
        noise = HARMONY_REVIEW.replace("temporary", "new").replace("utm_source=a", "utm_source=b")
        self.assertEqual(body, sources.policy_body("harmony_review", noise))

    def test_huawei_rejects_wrong_guide_missing_chapters_or_empty_rules(self):
        for text in (HARMONY_REQUIREMENTS, HARMONY_REVIEW.replace("# 应用审核指南", "# 新闻"),
                     HARMONY_REVIEW.replace("## 7.", "## 8."), HARMONY_REVIEW.partition("## 13.")[0],
                     HARMONY_REVIEW.replace("应用名称不得超过15个汉字。", "Loading"),
                     HARMONY_REVIEW.replace("应用名称不得超过15个汉字。", "正在加载，请稍后重试。"),
                     HARMONY_REVIEW.rstrip()[:-1], HARMONY_REVIEW.partition("1. 应用不得")[0], "<html>captcha</html>"):
            with self.subTest(text=text[:30]), self.assertRaises(sources.SourceError):
                sources.policy_body("harmony_review", text)

    def test_huawei_review_rejects_cut_off_last_rule_after_complete_rules(self):
        full = HARMONY_REVIEW + "2. 应用不得仿冒其他应用或误导用户。\n\n"
        for text in (full[:-6], full.rstrip()[:-1] + "，\n", HARMONY_REVIEW + "2.\n"):
            with self.subTest(tail=text[-12:]), self.assertRaises(sources.SourceError):
                sources.policy_body("harmony_review", text)

    def test_huawei_review_accepts_new_rules_and_terminal_punctuation(self):
        for rule in ("2. 应用不得侵权。", "3. 禁止虚假宣传；", "请核对信息！", "是否符合要求？",
                     "注意：“不得误导用户。”", "**应用必须按规范提交。**", "请阅读[指南](https://example.org/)."):
            with self.subTest(rule=rule):
                body = sources.policy_body("harmony_review", HARMONY_REVIEW + rule + "  \r\n\n")
                self.assertTrue(body.endswith(rule))

    def test_huawei_tables_keep_thresholds_not_alignment_or_blank_lines(self):
        body = sources.policy_body("harmony_requirements", HARMONY_REQUIREMENTS)
        self.assertIn("|APP包大小|不超过4GB。|", body)
        self.assertIn("API Level ≥ 10", body)
        self.assertIn("提供隐私政策地址。", body)
        self.assertNotIn("---", body)
        noise = HARMONY_REQUIREMENTS.replace(":----", "---").replace("\n", "\r\n\r\n")
        self.assertEqual(body, sources.policy_body("harmony_requirements", noise))
        self.assertNotEqual(body, sources.policy_body("harmony_requirements", HARMONY_REQUIREMENTS.replace("4GB", "2GB")))

    def test_huawei_rejects_missing_or_partial_tables(self):
        for text in (HARMONY_REVIEW, HARMONY_REQUIREMENTS.partition("## 准备发布信息")[0],
                     HARMONY_REQUIREMENTS.partition("|隐私声明")[0], HARMONY_REQUIREMENTS.rstrip()[:-1],
                     HARMONY_REQUIREMENTS.replace("|涉及|涉及|", "|涉及|"),
                     HARMONY_REQUIREMENTS.replace("|不超过4GB。|", "||"),
                     HARMONY_REQUIREMENTS.replace("HarmonyOS", "Android"),
                     HARMONY_REQUIREMENTS.replace("API Level", ""), HARMONY_REQUIREMENTS.replace("APP", "")):
            with self.subTest(text=text[-40:]), self.assertRaises(sources.SourceError):
                sources.policy_body("harmony_requirements", text)

    def test_google_legacy_body_and_canonical_are_unchanged(self):
        html = f"""<html lang="en-US"><head><title>Product Requirements - Play Console Help</title>
        <link rel="canonical" href="{GOOGLE}topic/18850941"></head><body><article>
        <section class="topic-container"><h1>Product Requirements</h1><div class="topic-content">
        <div class="topic-children"><ul><li class="topic-content-child"><a href="../answer/18852573?hl=en">Memory</a>
        </li></ul></div></div></section></article></body></html>"""
        expected = f"Product Requirements\n\nMemory\nLink: {GOOGLE}answer/18852573?hl=en"
        self.assertEqual(sources.english_body("requirements", html), expected)
        self.assertEqual(sources.policy_body("requirements", html), expected)


class TransportTests(unittest.TestCase):
    def test_public_mapping_does_not_select_download_target(self):
        for key, (_, _, url) in PAGES.items():
            with self.subTest(key=key), patch.dict(sources.SOURCES, {key: "https://example.org/"}), \
                    patch("http.client.HTTPSConnection") as connect:
                response = connect.return_value.getresponse.return_value
                response.status = 302
                with self.assertRaises(sources.SourceError):
                    sources.fetch_body(key)
                target = urlsplit(url)
                connect.assert_called_once_with(target.hostname, timeout=25)
                request = connect.return_value.request
                request.assert_called_once()
                path = target.path + ("?hl=en" if target.query else "")
                markdown = key.startswith("harmony_")
                self.assertEqual(request.call_args.args, ("GET", path + (".md" if markdown else "")))
                headers = request.call_args.kwargs["headers"]
                self.assertEqual(headers["Accept"], "text/markdown" if markdown else "text/html")
                self.assertEqual(headers["Accept-Language"], "zh-CN" if markdown else "en")
                self.assertEqual(headers["Accept-Encoding"], "identity")
                self.assertEqual(set(headers), {"User-Agent", "Accept", "Accept-Language", "Accept-Encoding"})
                response.read.assert_not_called()

    def test_download_matches_offline_utf8_body_for_each_new_source(self):
        for key, text in (("apple_review", APPLE_REVIEW), ("apple_requirements", APPLE_REQUIREMENTS),
                          ("harmony_review", HARMONY_REVIEW), ("harmony_requirements", HARMONY_REQUIREMENTS)):
            with self.subTest(key=key), patch("http.client.HTTPSConnection") as connect:
                response = connect.return_value.getresponse.return_value
                response.status = 200
                data = text.encode("utf-8-sig")
                mime = "text/markdown" if key.startswith("harmony_") else "text/html"
                response.getheader.side_effect = {"Content-Type": mime + "; charset=UTF-8", "Content-Length": str(len(data))}.get
                response.read.return_value = data
                self.assertIn(key, sources.SOURCES)
                self.assertEqual(sources.fetch_body(key), sources.policy_body(key, text))
                connect.return_value.request.assert_called_once()

    def test_markdown_without_content_length_requires_chunked_transfer(self):
        with patch("http.client.HTTPSConnection") as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            headers = {"Content-Type": "text/markdown"}
            response.getheader.side_effect = headers.get
            response.read.return_value = HARMONY_REVIEW.encode()
            with self.assertRaises(sources.SourceError):
                sources.fetch_body("harmony_review")
            headers["Transfer-Encoding"] = "chunked"
            self.assertEqual(sources.fetch_body("harmony_review"), sources.policy_body("harmony_review", HARMONY_REVIEW))

    def test_invalid_responses_never_become_baselines(self):
        valid = HARMONY_REQUIREMENTS.encode()
        for extra, data in (({"Content-Type": "text/html"}, valid), ({"Content-Type": "text/plain"}, valid),
                            ({"Content-Type": "text/markdown; charset=gbk"}, valid),
                            ({"Content-Encoding": "gzip"}, valid), ({"Content-Length": "4"}, valid),
                            ({"Content-Length": str(8 * 1024 * 1024 + 1)}, valid),
                            ({"Content-Range": "bytes 0-20/200"}, valid), ({}, b""), ({}, valid + b"\xff")):
            with self.subTest(extra=extra, size=len(data)), patch("http.client.HTTPSConnection") as connect:
                response = connect.return_value.getresponse.return_value
                response.status = 200
                response.getheader.side_effect = {"Content-Type": "text/markdown", "Content-Length": str(len(data)), **extra}.get
                response.read.return_value = data
                with self.assertRaises(sources.SourceError):
                    sources.fetch_body("harmony_requirements")
                connect.return_value.request.assert_called_once()


if __name__ == "__main__":
    unittest.main()
