"""采集 Google Play、苹果 App Store 和鸿蒙 HarmonyOS 公开政策；正文可离线提取。"""

from __future__ import annotations

import http.client
import re
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from urllib.parse import unquote_plus, urljoin, urlsplit, urlunsplit

from lxml import etree
from lxml import html as lxml_html
from webchanges.filters import Html2TextFilter
from webchanges.handler import JobState
from webchanges.jobs import UrlJob


@dataclass(frozen=True)
class Source:
    platform: str
    label: str
    url: str
    language: str
    media_type: str


# url 是供人工核对的页面；网络目标不依赖可由调用方修改的公开字典。
_GOOGLE = "https://support.google.com/googleplay/android-developer/"
_APPLE = "https://developer.apple.com"
_HUAWEI = "https://developer.huawei.com/consumer/cn/doc/doccenter-submission/"
_SOURCES = {
    "announcements": Source("Google Play", "政策公告", _GOOGLE + "announcements/13412212?hl=en", "en", "text/html"),
    "deadlines": Source("Google Play", "政策截止日期", _GOOGLE + "table/12921780?hl=en", "en", "text/html"),
    "requirements": Source("Google Play", "产品要求", _GOOGLE + "topic/18850941?hl=en", "en", "text/html"),
    "requirements_memory": Source("Google Play", "内存与 DEX 要求", _GOOGLE + "answer/18852573?hl=en", "en", "text/html"),
    "apple_review": Source("苹果 App Store", "审核指南", _APPLE + "/app-store/review/guidelines/", "en", "text/html"),
    "apple_requirements": Source("苹果 App Store", "上架要求", _APPLE + "/support/upcoming-requirements/", "en", "text/html"),
    "harmony_review": Source("鸿蒙 HarmonyOS", "华为应用市场通用指南", _HUAWEI + "50104", "zh-CN", "text/markdown"),
    "harmony_requirements": Source("鸿蒙 HarmonyOS", "上架要求", _HUAWEI + "agc-help-release-app-prepare-0000002306311921",
                                   "zh-CN", "text/markdown"),
}
SOURCES: dict[str, str] = {key: source.url for key, source in _SOURCES.items()}
_APPLE_TITLES = {
    "apple_review": ("App Review Guidelines", "App Review Guidelines - Apple Developer"),
    "apple_requirements": ("Upcoming Requirements", "Upcoming Requirements - Support - Apple Developer"),
}
# 带 Preview 前缀的文档转正后会去掉前缀，两版标题都接受；其余来源仍精确匹配。
_TITLES: dict[str, tuple[str, ...]] = {
    "announcements": ("Announcements",),
    "deadlines": ("Policy Deadlines", "Developer Program Deadlines"),
    "requirements": ("Product Requirements",),
    "requirements_memory": ("Preview: Memory Usage Optimization", "Memory Usage Optimization"),
}
# 每个来源只对应一个结构明确的正文容器。
_SELECTORS = {
    "announcements": "article .announcement",
    "deadlines": "article .table-section",
    "requirements": "article section.topic-container",
    "requirements_memory": "article section.article-container",
}

# 限制单页大小和网络超时；传输与解析均不加载任何子资源。
_MAX_BYTES = 8 * 1024 * 1024
_TIMEOUT_SECONDS = 25


class SourceError(ValueError):
    """可安全记录的错误，不包含原始响应、输入地址或底层异常文本。"""


def source_info(key: str) -> Source:
    """只接受约定的来源键，不把用户输入用作地址。"""
    if not isinstance(key, str) or key not in _SOURCES:
        raise SourceError("Unknown source")
    return _SOURCES[key]


def _download(key: str) -> bytes:
    """一次匿名 HTTPS GET；不跳转、不重试、不持有 Cookie 或身份。"""
    info = source_info(key)
    target = urlsplit(info.url + (".md" if info.media_type == "text/markdown" else ""))
    resource = target.path + ("?" + target.query if target.query else "")
    headers = {
        "Accept": info.media_type, "Accept-Language": info.language, "Accept-Encoding": "identity",
        "User-Agent": "GooglePlayPolicyWatch/1.0",
    }
    try:
        with closing(http.client.HTTPSConnection(target.hostname, timeout=_TIMEOUT_SECONDS)) as conn:
            conn.request("GET", resource, headers=headers)
            with closing(conn.getresponse()) as response:
                if response.status != 200:
                    raise SourceError(f"HTTP {response.status}")
                media, *params = response.getheader("Content-Type", "").lower().split(";")
                if media.strip() != info.media_type:
                    raise SourceError("Unexpected response type")
                for param in params:
                    name, _, value = param.partition("=")
                    if name.strip() == "charset" and value.strip().strip('"') not in {"utf-8", "utf8"}:
                        raise SourceError("Unexpected response charset")
                if response.getheader("Content-Range") is not None:
                    raise SourceError("Partial response")
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise SourceError("Unexpected content encoding")
                length = response.getheader("Content-Length")
                # Markdown 没有 HTML 的闭合标记，不能仅凭连接关闭判定传输完整。
                if (info.media_type == "text/markdown" and length is None
                        and response.getheader("Transfer-Encoding", "").lower() != "chunked"):
                    raise SourceError("Unframed Markdown response")
                if length is not None and (not length.isdecimal() or len(length) > 10 or int(length) > _MAX_BYTES):
                    raise SourceError("Invalid response length")
                data = response.read(_MAX_BYTES + 1)
                if not data or len(data) > _MAX_BYTES or (length is not None and len(data) != int(length)):
                    raise SourceError("Incomplete or oversized response")
                return data
    except (OSError, http.client.HTTPException):
        raise SourceError("HTTPS request failed") from None


def _document(key: str, html: str) -> lxml_html.HtmlElement:
    """核对英语、规范地址和挑战表单；不解释脚本、不加载外部文档。"""
    info = source_info(key)
    if info.media_type != "text/html" or not isinstance(html, str) or not html or len(html) > _MAX_BYTES:
        raise SourceError("Invalid HTML")
    # 固定端点发送闭合的文档；避免 HTML 容错模式把半个列表补成完整页面。
    if not html.rstrip()[-7:].lower() == "</html>":
        raise SourceError("Incomplete HTML document")
    try:
        parser = lxml_html.HTMLParser(encoding="utf-8", no_network=True, remove_comments=True)
        root = lxml_html.document_fromstring(html.encode("utf-8"), parser=parser)
    except (etree.LxmlError, UnicodeError):
        raise SourceError("Invalid HTML") from None
    lang = root.get("lang", "").strip().lower()
    if key in _TITLES:  # Google 同时使用 en-US 等变体，canonical 有时省略语言参数。
        lang = lang.split("-", 1)[0]
    canonical = root.xpath('/html/head/link[@rel="canonical"]/@href')
    if lang != info.language or canonical not in ([info.url], [info.url.removesuffix("?hl=en")]):
        raise SourceError("Unverified language or page identity")
    password = root.xpath('//input[translate(@type,"PASSWORD","password")="password"]')
    if password or root.cssselect('form#captcha-form, .g-recaptcha, iframe[src*="/recaptcha/"]'):
        raise SourceError("Sign-in or verification page")
    return root


def _one(nodes: list) -> lxml_html.HtmlElement:
    """结构节点缺失或重复均拒收，避免错误内容形成新基线。"""
    if len(nodes) != 1:
        raise SourceError("Missing or ambiguous page structure")
    return nodes[0]


def _line(text: str) -> str:
    """合并排版空白，正文的行边界由调用方保留。"""
    return " ".join(text.split())


def _require_prose(text: str) -> None:
    """除语言声明外，要求实际有英文叙述，排除加载、验证码和错误占位。"""
    compact = _line(text)
    # 与声明的 lang、英文标题交叉验证；不能只数拉丁字母（它们并不等同于英语）。
    english = re.search(r"\b(?:the|of|to|and|or|for|on|in|with|that|this|will|must|may|are|is|"
                        r"we|you|your|our|new|updated|required|requirements|developers|apps)\b", compact, re.I)
    interstitial = re.match(
        r"(?:sign[- ]in (?:to continue|required)|log[- ]?in required|please (?:wait|sign in|complete the captcha)|"
        r"verify (?:that )?you(?:'re| are) (?:a )?human|(?:our systems have detected )?unusual traffic|"
        r"enable javascript to continue|something went wrong|temporarily unavailable|captcha|not found|"
        r"no results|placeholder)\b", compact, re.I,
    )
    if (not english or len(re.findall(r"[A-Za-z]{2,}", compact)) < 3 or interstitial
            or re.fullmatch(r"(?:loading|coming soon)[\s.!…]*", compact, re.I)):
        raise SourceError("Missing English policy content")


def _public_link(base: str, href: str) -> str | None:
    """仅保留真实公开 HTTPS 引用；去掉会话/统计参数，不改条款参数和锚点。"""
    href = href.strip()
    if not href or re.search(r"[\x00-\x20\\]", href):
        return None
    try:
        u = urlsplit(urljoin(base, href))
        if (u.scheme != "https" or not u.hostname or u.username is not None or u.password is not None
                or u.port not in (None, 443)):
            return None
    except ValueError:
        return None
    # 账户/开发者控制台不是公开政策引用；仍保留原文标签。
    if u.hostname in {"accounts.google.com", "myaccount.google.com"} or (
        u.hostname == "play.google.com" and (u.path == "/console" or u.path.startswith("/console/"))
    ):
        return None
    fields = []
    for field in u.query.split("&"):
        name = unquote_plus(field.partition("=")[0]).lower()
        if name in {"access_token", "token", "auth", "authuser", "code", "key", "signature"}:
            return None
        if name.startswith("utm_") or name in {"sjid", "visit_id", "rd", "sid", "sid_i", "gclid", "fbclid"}:
            continue
        if field:
            fields.append(field)
    return urlunsplit(("https", u.netloc, u.path, "&".join(fields), u.fragment))


def _render(node: lxml_html.HtmlElement, converter: Html2TextFilter, *, source_lines: bool = False) -> str:
    """在已界定的正文节点上调用 webchanges 正式过滤器，保留段落和链接。"""
    if source_lines and len(node) == 0:
        # 索引摘录是带原始换行的纯文本；用安全的 DOM 文本节点保留这些行边界。
        lines = iter(node.text_content().splitlines())
        node = lxml_html.Element("p")
        node.text = next(lines, "")
        for line in lines:
            etree.SubElement(node, "br").tail = line
    fragment = lxml_html.tostring(node, encoding="unicode", with_tail=False)
    text, _ = converter.filter(fragment, "text/html", {"ignore_emphasis": True, "skip_internal_links": False})
    return "\n".join(filter(None, map(_line, text.splitlines())))


def _announcements(section: lxml_html.HtmlElement, converter: Html2TextFilter) -> list[str]:
    """读取列表每一条实际可见的标题、正文和详情引用，不打开详情页。"""
    listing = _one(section.xpath("./ol"))
    posts = listing.xpath("./li")
    if not posts:
        raise SourceError("Missing announcement entries")
    blocks = []
    for post in posts:
        if "announcement__post" not in post.classes:
            raise SourceError("Invalid announcement entry")
        title = _line(_one(post.cssselect("h2.announcement__post-title")).text_content())
        body = _one(post.cssselect(".announcement__post-body-content"))
        target = _one(post.cssselect("a.announcement__post-body-read-more-link")).get("href", "")
        if not title or not re.fullmatch(r"https://support\.google\.com/googleplay/android-developer/answer/\d+(?:[?#].*)?", target):
            raise SourceError("Missing announcement title or article link")
        _require_prose(" ".join(body.itertext()))
        content = _render(body, converter, source_lines=True)
        subtitles = [_render(node, converter) for node in post.cssselect(".announcement__post-sub-head")
                     if _line(node.text_content())]
        blocks.append("\n".join(filter(None, [title, *subtitles, content, f"Read more: {target}"])))
    return blocks


def _deadlines(section: lxml_html.HtmlElement, converter: Html2TextFilter) -> list[str]:
    """只解析政策表的数据行及正文导言；保留日期、适用条件、公布日和资源。"""
    table = _one(section.cssselect(".dyn-table > table"))
    headings = [_line(n.text_content()) for n in table.xpath("./thead/tr/th")]
    rows = table.xpath("./tbody/tr")
    # 页面改名为 Developer Program Deadlines 后，第二列由 Policy change 简化为 Change。
    if headings not in (["Deadline (YYYY-MM-DD)", "Policy change", "Resources"],
                        ["Deadline (YYYY-MM-DD)", "Change", "Resources"]) or not rows:
        raise SourceError("Missing policy deadline columns or rows")
    blocks = [_render(n, converter) for n in section.xpath('./div[contains(concat(" ", @class, " "), " cc ")]')
              if "table-footer" not in n.classes]
    for row in rows:
        cells = row.xpath("./td")
        if len(cells) != 3:
            raise SourceError("Invalid policy deadline row")
        when, change, resources = cells
        day = _line(when.text_content())
        try:
            valid_date = date.fromisoformat(day).isoformat() == day
        except ValueError:
            valid_date = False
        if not valid_date:
            raise SourceError("Invalid policy deadline date")
        # 链接标题和公布日本身不是要求；只用其外的叙述验证（输出仍保留完整原文及链接）。
        narrative = " ".join(change.xpath(".//text()[not(ancestor::a)]"))
        _require_prose(re.sub(r"\bAnnounced\s+\d{4}-\d{2}-\d{2}\b", " ", narrative, flags=re.I))
        if not (change.xpath(".//a[@href]") or resources.xpath(".//a[@href]")):
            raise SourceError("Missing policy references")
        lines = [f"Deadline: {day}", _render(change, converter)]
        references = _render(resources, converter)
        if references:
            lines.extend(["Resources:", references])
        blocks.append("\n".join(lines))
    return blocks


def _requirements(section: lxml_html.HtmlElement) -> list[str]:
    """读取产品要求目录的条目标题与官方详情引用，不打开详情页。"""
    listing = _one(section.xpath(
        "./div[contains(concat(' ', normalize-space(@class), ' '), ' topic-content ')]"))
    children = _one(listing.xpath(
        "./div[contains(concat(' ', normalize-space(@class), ' '), ' topic-children ')]"))
    posts = _one(children.xpath("./ul")).xpath("./li")
    if not posts:
        raise SourceError("Missing product requirement entries")
    blocks = []
    for post in posts:
        if "topic-content-child" not in post.classes:
            raise SourceError("Invalid product requirement entry")
        anchor = _one(post.xpath("./a"))
        label = _line(anchor.text_content())
        target = anchor.get("href", "")
        if not label or not re.fullmatch(
                r"https://support\.google\.com/googleplay/android-developer/answer/\d+(?:[?#].*)?", target):
            raise SourceError("Missing product requirement link")
        blocks.append(f"{label}\nLink: {target}")
    return blocks


def _requirements_doc(section: lxml_html.HtmlElement, converter: Html2TextFilter) -> list[str]:
    """渲染产品要求正文；只取文章内容容器，排除反馈调查与页面导航。"""
    content = _one(section.xpath(
        "./div[contains(concat(' ', normalize-space(@class), ' '), ' article-content-container ')]"))
    _require_prose(content.text_content())
    return [_render(content, converter)]


def _hidden(node: lxml_html.HtmlElement) -> bool:
    """识别 Google 页面和 HTML 的显式隐藏标记，不渲染网页或运行脚本。"""
    return ("hidden" in node.attrib or node.get("aria-hidden", "").lower() == "true"
            or "hidden" in node.get("class", "").split()
            or bool(re.search(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\s*(?:!important\s*)?(?:;|$)",
                              node.get("style", ""), re.I)))


def _apple_review(main: lxml_html.HtmlElement, converter: Html2TextFilter) -> list[str]:
    content = _one(main.cssselect("section.section-guidelines #content-container"))
    # 章节标题和正文是兄弟节点；不得用后续章节的内容替空章通过验证。
    for chapter in ("safety", "performance", "business", "design", "legal"):
        heading = _one(content.cssselect(f"h3#{chapter}"))
        if not _line(heading.text_content()):
            raise SourceError("Missing guideline chapter title")
        prose = []
        for node in heading.itersiblings():
            if node.tag == "h3":
                break
            prose.extend(node.xpath(".//text()[not(ancestor::a)]"))
        _require_prose(" ".join(prose))
    # 标题数字与句点后的文字可能被图标隔开；统一过滤器对有序列表的转义。
    return [re.sub(r"(?m)^(### \d+)\\\.", r"\1.", _render(content, converter))]


def _apple_requirements(main: lxml_html.HtmlElement, converter: Html2TextFilter) -> list[str]:
    records = main.cssselect("article.requirement-item")
    if not records or len(records) != len(main.cssselect(".requirement-content")):
        raise SourceError("Missing or unmatched Apple requirements")
    # 不依赖本机日期语言；保留原文中的 Since 等日期限定词。
    months = "January February March April May June July August September October November December".split()
    blocks = []
    for record in records:
        content = _one(record.cssselect(".requirement-content"))
        title = _line(_one(content.cssselect("h2.category-title")).text_content())
        when = _line(_one(content.cssselect("h5.rn-date")).text_content())
        match = re.search(r"\b([A-Z][a-z]+) (\d{1,2}), (\d{4})\b", when)
        if not title or not match:
            raise SourceError("Missing requirement title or date")
        try:
            date(int(match[3]), months.index(match[1]) + 1, int(match[2]))
        except ValueError:
            raise SourceError("Invalid requirement date") from None
        # 原站可能嵌套 p，HTML 解析器会自动闭合；验证所有可见段落，不用链接充当说明。
        _require_prose(" ".join(content.xpath(".//p//text()[not(ancestor::a)]")))
        blocks.append(_render(content, converter))
    return blocks


def _extract(key: str, html: str) -> str:
    """验证内容区域后仅运行与来源固定对应的提取器。"""
    doc = _document(key, html)
    head = _one(doc.xpath("/html/head/title")).text_content().strip()
    if key in _APPLE_TITLES:
        title, expected = _APPLE_TITLES[key]
        accepted, titles = (title,), {expected}
        section = _one(doc.cssselect("main#main"))
    else:
        accepted = _TITLES[key]
        titles = {f"{title} - Play Console Help" for title in accepted}
        section = _one(doc.cssselect(_SELECTORS[key]))
    if head not in titles:
        raise SourceError("Unexpected page title")
    if any(_hidden(node) for node in (section, *section.iterancestors())):
        raise SourceError("Hidden policy content")
    for node in list(section.iterdescendants()):
        if node.tag in {"script", "style", "noscript", "template", "nav", "footer", "aside"} or _hidden(node):
            node.drop_tree()
    heading = _line(_one(section.xpath(".//h1" if key in _APPLE_TITLES else "./h1")).text_content())
    if heading not in accepted:
        raise SourceError("Unexpected content heading")
    base = source_info(key).url
    for anchor in section.xpath(".//a[@href]"):
        link = _public_link(base, anchor.get("href"))
        if link:
            anchor.set("href", link)
        else:
            del anchor.attrib["href"]
    # 只用 webchanges 的离线过滤器，不建立其快照库，也不调用作业运行器或读取配置。
    converter = Html2TextFilter(JobState(None, UrlJob(url=base)))
    if key == "announcements":
        blocks = _announcements(section, converter)
    elif key == "deadlines":
        blocks = _deadlines(section, converter)
    elif key == "requirements":
        blocks = _requirements(section)
    elif key == "apple_review":
        blocks = _apple_review(section, converter)
    elif key == "apple_requirements":
        blocks = _apple_requirements(section, converter)
    else:
        blocks = _requirements_doc(section, converter)
    return "\n\n".join(filter(None, [heading, *blocks]))


def _harmony_table(lines: list[str], first_column: str) -> list[list[str]]:
    """从表头开始逐行验证，不能只靠关键词接受被截断的表格。"""
    rows = []
    for line in lines:
        if not rows and "|" not in line:  # 表前说明
            continue
        cells = [cell.strip() for cell in line[1:-1].split("|")]
        if (not line.startswith("|") or not line.endswith("|") or not all(cells)
                or (rows and len(cells) != len(rows[0]))):
            raise SourceError("Invalid submission table row")
        rows.append(cells)
    if len(rows) < 2 or rows[0][:2] != [first_column, "说明"]:
        raise SourceError("Missing submission table")
    return rows[1:]


def _harmony_body(key: str, text: str) -> str:
    if not isinstance(text, str) or not text or len(text) > _MAX_BYTES:
        raise SourceError("Invalid Markdown")
    base = source_info(key).url

    def clean_link(match: re.Match) -> str:
        label, href = match.groups()
        link = _public_link(base, href)
        return f"[{label}]({link})" if link else label

    image = re.compile(r"!\[([^\[\]\n]*)\]\([^)\n]*\)")
    if key == "harmony_review":
        # 末章前面的完整条款不能掩盖末句截断。忽略尾随示例图，允许引号及 Markdown 强调标记收尾。
        tail = image.sub("", text).rstrip().rsplit("\n", 1)[-1]
        if not any(c.isalpha() for c in tail) or not re.search(r'''[。！？；.!?;…][”’」』）】)"'*_]*$''', tail):
            raise SourceError("Incomplete final review rule")
    # 示例图带短期签名，只保留替代文字；公开文档链接保留条款参数和锚点。
    text = image.sub(r"\1", text)
    if re.search(r"HW-CC-(?:Date|Sign)=", text, re.I):
        raise SourceError("Unrecognized signed image")
    text = re.sub(r"\[([^\[\]\n]*)\]\(([^()\s]+)\)", clean_link, text)
    lines = [_line(line) for line in text.splitlines()]
    lines = [line for line in lines if line and not re.fullmatch(r"\|(?:\s*:?-+:?\s*\|)+", line)]
    title = "# 应用审核指南" if key == "harmony_review" else "# 发布准备工作"
    if not lines or lines[0] != title:
        raise SourceError("Unexpected Markdown title")
    sections = {}
    current = []
    for line in lines[1:]:
        if line.startswith("# ") or (line.startswith("## ") and line in sections):
            raise SourceError("Ambiguous Markdown heading")
        if line.startswith("## "):
            current = sections[line] = []
        else:
            current.append(line)
    if key == "harmony_review":
        chapters = []
        for heading, content in sections.items():
            match = re.fullmatch(r"## (\d+)\. .*[\u4e00-\u9fff].*", heading)
            if match:
                chapters.append(int(match[1]))
                if not any(re.search(r"[\u4e00-\u9fff]{4}", line)
                           and not re.match(r"[\d. ]*(?:正在加载|加载中|请稍后|请稍候|请先登录|访问异常)", line)
                           for line in content):
                    raise SourceError("Missing Chinese review rules")
        if not {1, 7, 13}.issubset(chapters) or chapters != sorted(set(chapters)):
            raise SourceError("Missing or ambiguous review chapters")
    else:
        package = _harmony_table(sections.get("## 准备应用软件包", []), "检查项")
        _harmony_table(sections.get("## 准备发布信息与素材", []), "准备项")
        if (not any(row[0].startswith("APP") for row in package)
                or not any("HarmonyOS" in row[1] for row in package)
                or not any(row[0] == "API Level" and re.search(r"\d", row[1]) for row in package)):
            raise SourceError("Missing HarmonyOS package requirements")
    return "\n".join(lines)


def policy_body(key: str, text: str) -> str:
    """离线校验指定来源并返回分行政策正文；错误不返回任何部分结果。"""
    try:
        if source_info(key).media_type == "text/markdown":
            return _harmony_body(key, text)
        return _extract(key, text)
    except SourceError:
        raise
    except Exception:
        # 底层解析错误可能引用输入片段；只向调用方提供固定诊断。
        raise SourceError("Policy extraction failed") from None


def english_body(key: str, html: str) -> str:
    """兼容原有英文 HTML 的离线提取入口。"""
    if source_info(key).language != "en":
        raise SourceError("Not an English source")
    return policy_body(key, html)


def fetch_body(key: str) -> str:
    """单次获取 UTF-8 原页并完成同样的校验，返回可用于快照的正文。"""
    try:
        text = _download(key).decode("utf-8-sig")
    except UnicodeDecodeError:
        raise SourceError("Invalid response encoding") from None
    return policy_body(key, text)
