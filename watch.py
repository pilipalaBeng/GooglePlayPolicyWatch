"""三平台公开政策晨检：原文基线、持久待处理队列与运行状态。"""

import argparse
import contextlib
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
import sys

from webchanges.differs import UnifiedDiffer
from webchanges.handler import JobState
from webchanges.jobs import UrlJob
from webchanges.storage import SsdbDirStorage

from sources import source_info

# 连续失败达到该次数才告警；告警后仍未恢复时每 7 天提醒一次，恢复时补一封恢复通知。
ALERT_AFTER_FAILURES = 2
ALERT_REMIND_DAYS = 7
FAILED_STATES = ("failed", "started")


def clock():
    """使用调度机器本地时间，并保留 UTC 偏移供审计。"""
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def connect(root):
    """每页维护最后一次有效正文；事件和基线前移在同一 SQLite 事务提交。"""
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / "policy.sqlite3", timeout=10)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sources (
            source TEXT PRIMARY KEY, body TEXT NOT NULL, last_ok TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS checks (
            day TEXT, source TEXT, started TEXT NOT NULL, status TEXT NOT NULL,
            error TEXT, PRIMARY KEY(day, source));
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY, source TEXT NOT NULL, previous_ok TEXT NOT NULL,
            detected TEXT NOT NULL, old TEXT NOT NULL, new TEXT NOT NULL,
            assessment TEXT, raw_sent INTEGER DEFAULT 0, final_sent INTEGER DEFAULT 0,
            popup_done INTEGER DEFAULT 0, problems TEXT, model_tries INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS failure_alerts (
            source TEXT PRIMARY KEY, alerted_day TEXT, alerted_streak INTEGER, resolved_day TEXT);
    """)
    # 保留已经建好的本机基线和历史事件，升级时只补一个可选的重试计数。
    if not any(row["name"] == "model_tries" for row in db.execute("PRAGMA table_info(events)")):
        with db:
            db.execute("ALTER TABLE events ADD COLUMN model_tries INTEGER NOT NULL DEFAULT 0")
    return db


def record_success(db, key, body, now, started=None):
    """只接收来源适配器已校验的正文；首次不生成变更，之后每次都与最近成功版比。"""
    started = started or now
    if not body or not body.strip():
        raise ValueError("empty validated body")
    with db:
        previous = db.execute("SELECT * FROM sources WHERE source=?", (key,)).fetchone()
        state = "baseline" if previous is None else "unchanged"
        if previous and previous["body"] != body:
            state = "changed"
            db.execute("INSERT INTO events(source,previous_ok,detected,old,new) VALUES(?,?,?,?,?)",
                       (key, previous["last_ok"], now, previous["body"], body))
        db.execute("INSERT INTO sources VALUES(?,?,?) ON CONFLICT(source) DO UPDATE SET "
                   "body=excluded.body,last_ok=excluded.last_ok", (key, body, now))
        db.execute("INSERT INTO checks(day,source,started,status) VALUES(?,?,?,?) "
                   "ON CONFLICT(day,source) DO UPDATE SET status=excluded.status,error=NULL",
                   (started[:10], key, started, state))
    return state


def collect(db, keys, fetch, get_time=clock):
    """逐来源占用请求开始日的名额；即使跨午夜，也不会重复抓次日的第二页。"""
    failed = False
    for key in keys:
        now = get_time()
        with db:
            claimed = db.execute("INSERT OR IGNORE INTO checks(day,source,started,status) "
                                 "VALUES(?,?,?,'started')", (now[:10], key, now)).rowcount
        if not claimed:
            status = db.execute("SELECT status FROM checks WHERE day=? AND source=?",
                                (now[:10], key)).fetchone()[0]
            failed |= status in ("failed", "started")
            continue
        try:
            state = record_success(db, key, fetch(key), get_time(), now)
        except Exception as exc:
            # 无效页面/网络错误不能覆盖旧正文；公开来源适配器只抛无凭据的错误。
            with db:
                db.execute("UPDATE checks SET status='failed',error=? WHERE day=? AND source=?",
                           (str(exc)[:350], now[:10], key))
            state, failed = "failed", True
        print(f"{key}: {state}")
    return not failed


def failure_streak(db, key):
    """按天回溯连续失败的检查；运行中断留下的 started 也算失败，避免崩溃被当成正常。"""
    rows = db.execute("SELECT day, status, error FROM checks WHERE source=? ORDER BY day DESC",
                      (key,)).fetchall()
    streak, first, error = 0, None, None
    for row in rows:
        if row["status"] not in FAILED_STATES:
            break
        streak += 1
        first = row["day"]
        if error is None:
            error = row["error"] or ("运行中断，未完成" if row["status"] == "started" else "未记录原因")
    return streak, first, error


def _failure_mail(items, sources, *, platform, recovered):
    """只写可核对的状态字段，不附页面内容，也不把失败说成政策变化。"""
    names = "、".join(item["source"] for item in items)
    subject = f"【{platform}】政策监测 采集{'已恢复' if recovered else '连续失败'} · {names}"
    lines = []
    for item in items:
        key = item["source"]
        lines.extend([
            f"来源：{key}（{source_info(key).label}）",
            f"官方页面：{sources[key]}",
        ])
        if recovered:
            lines.extend([
                f"最近成功：{item['last_ok']}",
                f"此前告警：{item['alerted_day']}（当时连续失败 {item['alerted_streak']} 次）",
            ])
        else:
            lines.extend([
                f"连续失败：{item['streak']} 次（{item['first']} 至 {item['today']}）",
                f"最近错误：{item['error']}",
                f"最近一次成功：{item['last_ok'] or '尚无成功基线'}",
            ])
        lines.append("")
    if recovered:
        lines.append("说明：页面已重新成功获取，基线已按正常规则更新；此后如有正文变化，另按既有规则通知。")
    else:
        lines.extend([
            "说明：本机目前无法确认页面内容；失败期间不会更新基线，也不会误发政策变化邮件。",
            "建议：检查运行机网络或代理，以及页面是否改版；恢复后会再发一封恢复通知。",
        ])
    lines.append("本工具只读取公开页面，不登录任何账号。")
    return subject, "\n".join(lines)


def process_failures(db, sources, cfg, adapters):
    """连续失败时告警一次、按周提醒，恢复后补一封通知；发信失败不落状态以便重试。"""
    latest = db.execute("SELECT max(day) FROM checks").fetchone()[0]
    if not latest:
        return True
    today = dt.date.fromisoformat(latest)
    alerts, recovered = [], []
    for key in sources:
        streak, first, error = failure_streak(db, key)
        state = db.execute("SELECT * FROM failure_alerts WHERE source=?", (key,)).fetchone()
        opened = bool(state and state["alerted_day"] and not state["resolved_day"])
        if streak >= ALERT_AFTER_FAILURES:
            due = not opened
            if opened:
                try:
                    due = (today - dt.date.fromisoformat(state["alerted_day"])).days >= ALERT_REMIND_DAYS
                except ValueError:
                    due = True
            if due:
                baseline = db.execute("SELECT last_ok FROM sources WHERE source=?", (key,)).fetchone()
                alerts.append({"source": key, "streak": streak, "first": first, "today": latest,
                               "error": error, "last_ok": baseline["last_ok"] if baseline else None})
        elif streak == 0 and opened:
            baseline = db.execute("SELECT last_ok FROM sources WHERE source=?", (key,)).fetchone()
            recovered.append({"source": key, "last_ok": baseline["last_ok"] if baseline else None,
                              "alerted_day": state["alerted_day"], "alerted_streak": state["alerted_streak"]})
    # 同平台同类型合并；一个分组失败不影响其他平台记录成功并停止重试。
    groups = {}
    for batch, is_recovery in ((alerts, False), (recovered, True)):
        for item in batch:
            platform = source_info(item["source"]).platform
            groups.setdefault((is_recovery, platform), []).append(item)
    good = True
    for (is_recovery, platform), items in groups.items():
        subject, body = _failure_mail(items, sources, platform=platform, recovered=is_recovery)
        try:
            adapters.send_mail(cfg, subject, body)
        except Exception as exc:
            # 与事件投递一致：外部 SMTP 失败时不写成功状态，下一天继续尝试。
            print(f"alert: mail failed: {exc}", file=sys.stderr)
            good = False
            continue
        with db:
            for item in items:
                if is_recovery:
                    db.execute("UPDATE failure_alerts SET resolved_day=? WHERE source=?",
                               (latest, item["source"]))
                else:
                    db.execute("INSERT INTO failure_alerts(source,alerted_day,alerted_streak,resolved_day) "
                               "VALUES(?,?,?,NULL) ON CONFLICT(source) DO UPDATE SET "
                               "alerted_day=excluded.alerted_day, alerted_streak=excluded.alerted_streak, "
                               "resolved_day=NULL", (item["source"], latest, item["streak"]))
    return good


def event_diff(root, event, url):
    """直接复用已固定版本的 webchanges 统一差异引擎，保留增删两侧和上下文。"""
    state = JobState(SsdbDirStorage(root), UrlJob(url=url))
    state.old_data, state.new_data = event["old"], event["new"]
    state.old_timestamp = dt.datetime.fromisoformat(event["previous_ok"]).timestamp()
    state.new_timestamp = dt.datetime.fromisoformat(event["detected"]).timestamp()
    return UnifiedDiffer(state).differ({"context_lines": 4}, "plain")["plain"]


def mail_content(event, url, diff, assessment):
    """仅使用本地元数据生成标题，正文给出可核对的变更证据。"""
    info = source_info(event["source"])
    number = event["id"]
    label = {"material": "条款变化", "uncertain": "待人工核验"}.get(
        (assessment or {}).get("kind"), "原文有变化，待解读")
    prefix = "解读补充：" if assessment and event["raw_sent"] else ""
    subject = f"【{info.platform}】政策 #{number} {prefix}{label} · {info.label}"
    text = [subject, f"官方原文：{url}", f"本地首次发现此差异：{event['detected']}",
            "发现时间不代表政策公告日或生效日。本工具未检查任何项目包。"]
    if assessment:
        fields = [("解读", "summary"), ("旧依据", "old_quote"), ("新依据", "new_quote"),
                  ("适用日期", "effective"), ("建议核验", "action")]
        text.extend(f"{title}：{assessment[name] or '原文未给出/不适用'}" for title, name in fields)
    else:
        text.append("解读模型尚未完成判读；此消息不等于有新规，请按原文人工核验。")
    text.extend(["", "原文差异（最多 6000 字符）：", diff[:6000]])
    if len(diff) > 6000:
        text.append(f"……以下省略；管理员可在运行机执行 watch.py event {number} 查看完整差异。")
    return subject, "\n".join(text)


def process_events(db, root, sources, cfg, adapters):
    """每条变化独立判读/投递；配置补齐后可不重新抓取网页而补发。"""
    good, model_issue, mail_issue = True, None, None
    rows = db.execute("SELECT * FROM events WHERE assessment IS NULL OR final_sent=0 "
                      "ORDER BY raw_sent, model_tries, id").fetchall()
    for row in rows:
        eid, url = row["id"], sources[row["source"]]
        delta = event_diff(root, row, url)
        result = json.loads(row["assessment"]) if row["assessment"] else None
        problems = []
        if result is None and model_issue:
            problems.append(model_issue)
        elif result is None:
            try:
                result = adapters.interpret(cfg, url=url, old=row["old"], new=row["new"], diff=delta)
                with db:
                    db.execute("UPDATE events SET assessment=? WHERE id=?",
                               (json.dumps(result, ensure_ascii=False), eid))
            except Exception as exc:
                with db:
                    db.execute("UPDATE events SET model_tries=model_tries+1 WHERE id=?", (eid,))
                model_issue = f"model: {exc}"
                problems.append(model_issue)
        if result and result["kind"] == "editorial":
            # 以显式类型表明归档，不能误显示为发过邮件。
            with db:
                db.execute("UPDATE events SET final_sent=2,problems=NULL WHERE id=?", (eid,))
            continue
        subject, message = mail_content(row, url, delta, result)
        field = "final_sent" if result else "raw_sent"
        if not row[field] and mail_issue:
            problems.append(mail_issue)
        elif not row[field]:
            try:
                adapters.send_mail(cfg, subject, message)
                # 外部 SMTP 和 SQLite 不是一个事务；事件号可识别极少数崩溃后的重复投递。
                with db:
                    db.execute(f"UPDATE events SET {field}=1 WHERE id=?", (eid,))
            except Exception as exc:
                mail_issue = f"mail: {exc}"
                problems.append(mail_issue)
        if cfg.get("popup_enabled", True) and not row["popup_done"]:
            try:
                detail = result["summary"] if result else "官方正文出现差异，尚待解读。"
                adapters.popup(subject, detail[:240])
                with db:
                    db.execute("UPDATE events SET popup_done=1 WHERE id=?", (eid,))
            except Exception as exc:
                problems.append(f"popup: {exc}")
        with db:
            db.execute("UPDATE events SET problems=? WHERE id=?", ("; ".join(problems)[:800] or None, eid))
        good &= not bool(problems)
    return good


@contextlib.contextmanager
def single_run(root):
    """调度与手动补投共用 OS 锁，进程崩溃由系统释放。"""
    with (root / "run.lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _secret_present(name):
    """进程环境优先；SMTP 口令允许使用当前 Windows 用户已保存的值。"""
    if os.getenv(name):
        return True
    if name == "GPW_SMTP_PASSWORD":
        try:
            import channels
            return bool(channels.credential_ready())
        except Exception:
            return False
    return False


def show_status(db, cfg, root):
    """只输出配置是否就绪，不打印地址、凭据或请求头。"""
    print(f"state: {root}")
    required = {"model": ["model_url", "model_id"],
                "mail": ["smtp_host", "smtp_port", "smtp_mode", "smtp_user", "mail_from", "mail_to"]}
    for group, keys in required.items():
        missing = [k for k in keys if not cfg.get(k)]
        secret = "GPW_MODEL_KEY" if group == "model" else "GPW_SMTP_PASSWORD"
        if not _secret_present(secret):
            missing.append(secret)
        print(f"{group}: " + ("not configured: " + ", ".join(missing) if missing else "fields present (unverified)"))
    print(f"popup: {'on' if cfg.get('popup_enabled', True) else 'off'}")
    for row in db.execute("SELECT source,last_ok,length(body) AS chars FROM sources ORDER BY source"):
        streak, first, _ = failure_streak(db, row["source"])
        since = f" since={first}" if first else ""
        print(f"baseline: {row['source']} last_ok={row['last_ok']} chars={row['chars']}"
              f" streak={streak}{since}")
    for row in db.execute("SELECT source,alerted_day,alerted_streak,resolved_day FROM failure_alerts "
                          "ORDER BY source"):
        print(f"alert: {row['source']} alerted={row['alerted_day']} "
              f"streak={row['alerted_streak']} resolved={row['resolved_day']}")
    for row in db.execute("SELECT day,source,status,error FROM checks ORDER BY day DESC, source LIMIT 10"):
        print("check:", dict(row))
    counts = db.execute("SELECT count(*) total, count(CASE WHEN final_sent=0 THEN 1 END) pending, "
                        "count(CASE WHEN final_sent=1 THEN 1 END) mailed, "
                        "count(CASE WHEN final_sent=2 THEN 1 END) editorial FROM events").fetchone()
    print("events:", dict(counts))
    for row in db.execute("SELECT id,source,detected,raw_sent,final_sent,problems FROM events ORDER BY id DESC LIMIT 10"):
        print("event:", dict(row))


def execute(command, item, root):
    """执行单个动作；状态和正文查看不访问网络。"""
    from sources import SOURCES, fetch_body
    import channels
    with contextlib.closing(connect(root)) as db:
        if command == "snapshot":
            row = db.execute("SELECT body FROM sources WHERE source=?", (item,)).fetchone()
            if row is None:
                raise ValueError("没有该来源的有效基线")
            print(row["body"])
            return 0
        if command == "event":
            row = db.execute("SELECT * FROM events WHERE id=?", (item,)).fetchone()
            if row is None:
                raise ValueError("没有该编号的变更事件")
            print(event_diff(root, row, SOURCES[row["source"]]))
            if row["assessment"]:
                print(row["assessment"])
            return 0
        # 配置错误只阻断通知；已获授权的公开采集与基线仍正常执行。
        try:
            conf = root / "settings.json"
            cfg = json.loads(conf.read_text(encoding="utf-8-sig")) if conf.exists() else {}
            if not isinstance(cfg, dict):
                raise ValueError("settings must be an object")
            config_ok = True
        except (OSError, ValueError):
            print("settings.json invalid; notifications paused", file=sys.stderr)
            cfg, config_ok = {}, False
        if command == "status":
            show_status(db, cfg, root)
            return 0 if config_ok else 2
        with single_run(root):
            parsed = collect(db, SOURCES, fetch_body) if command == "run" else True
            notified = config_ok and process_events(db, root, SOURCES, cfg, channels)
            alerted = config_ok and process_failures(db, SOURCES, cfg, channels)
            return 0 if parsed and notified and alerted else 2


def main():
    """调度由 pythonw 无窗口启动；将最近一次任务结果留在私有目录。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("run", "status", "deliver", "event", "snapshot"))
    parser.add_argument("item", nargs="?", help="event 的事件号或 snapshot 的来源名")
    parser.add_argument("--state", type=Path, help="独立状态目录；默认当前用户的 LocalAppData")
    parser.add_argument("--scheduled", action="store_true", help="写入无人值守任务运行日志")
    args = parser.parse_args()
    root = (args.state or Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local" / "state")))
            / "SurvivorPlayPolicyWatch").resolve()
    if not args.scheduled:
        return execute(args.command, args.item, root)
    root.mkdir(parents=True, exist_ok=True)
    with (root / "last-run.log").open("w", encoding="utf-8") as log, \
            contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        print(f"started: {clock()}", flush=True)
        try:
            result = execute(args.command, args.item, root)
        except Exception as exc:
            # 仅写异常类型，避免第三方异常携带私有连接参数。
            print(f"failed: {type(exc).__name__}")
            result = 2
        print(f"finished: {clock()} result={result}")
        return result


if __name__ == "__main__":
    raise SystemExit(main())
