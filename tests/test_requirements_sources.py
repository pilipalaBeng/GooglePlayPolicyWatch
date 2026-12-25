"""离线验证产品要求来源的结构校验与提取；不访问网络。"""

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import sources  # noqa: E402

HUB = """<!DOCTYPE html>
<html lang="en"><head><title>Product Requirements - Play Console Help</title>
<link rel="canonical" href="https://support.google.com/googleplay/android-developer/topic/18850941?hl=en">
</head><body><article>
<section class="topic-container"><h1>Product Requirements</h1>
<div class="topic-content"><div class="topic-children"><ul>
<li class="topic-content-child"><a href="/googleplay/android-developer/answer/18852573?hl=en&amp;ref_topic=18850941">Preview: Memory Usage Optimization</a></li>
<li class="topic-content-child"><a href="/googleplay/android-developer/answer/18948494?hl=en&amp;ref_topic=18850941">Preview: Product Requirements Enforcement</a></li>
</ul></div></div></section></article></body></html>"""

DOC = """<!DOCTYPE html>
<html lang="en"><head><title>{title} - Play Console Help</title>
<link rel="canonical" href="https://support.google.com/googleplay/android-developer/answer/18852573?hl=en">
</head><body><article>
<section class="article-container"><h1>{heading}</h1>
<div class="article-content-container"><p>The Requirement: apps and games must keep memory usage below the
P90 thresholds.</p><table><tr><th>App State</th><th>90th Percentile</th></tr>
<tr><td>Foreground</td><td>2 GB</td></tr></table></div></section></article></body></html>"""


class RequirementSourceTests(unittest.TestCase):
    def test_hub_lists_titles_and_public_links(self):
        body = sources.english_body("requirements", HUB)
        lines = body.splitlines()
        self.assertEqual(lines[0], "Product Requirements")
        self.assertIn("Preview: Memory Usage Optimization", body)
        self.assertIn("Preview: Product Requirements Enforcement", body)
        self.assertIn("https://support.google.com/googleplay/android-developer/answer/18852573"
                      "?hl=en&ref_topic=18850941", body)

    def test_document_keeps_prose_and_table(self):
        body = sources.english_body(
            "requirements_memory",
            DOC.format(title="Preview: Memory Usage Optimization", heading="Preview: Memory Usage Optimization"))
        self.assertTrue(body.startswith("Preview: Memory Usage Optimization\n\nThe Requirement:"))
        self.assertIn("2 GB", body)

    def test_document_accepts_final_title_without_preview(self):
        body = sources.english_body(
            "requirements_memory",
            DOC.format(title="Memory Usage Optimization", heading="Memory Usage Optimization"))
        self.assertTrue(body.startswith("Memory Usage Optimization\n\nThe Requirement:"))

    def test_unexpected_title_is_rejected(self):
        html = HUB.replace("<title>Product Requirements - Play Console Help</title>",
                           "<title>Something Else - Play Console Help</title>")
        with self.assertRaises(sources.SourceError):
            sources.english_body("requirements", html)


if __name__ == "__main__":
    unittest.main()
