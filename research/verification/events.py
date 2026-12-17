"""朝の相場観の追加項目を検証し、当時確認済みの材料だけを集計する。外部アクセスなし。"""

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

PAIRS = ("btc_jpy", "eth_jpy")
POLICY = {"tighten": -1, "ease": 1, "unchanged": 0}
SECURITY = {"incident": -1, "resolved": 0}
WATCH = {"warning", "reassurance", "research", "rumor"}
TTL = timedelta(hours=72)


def instant(value):
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError("時差が必要")
    return t.astimezone(timezone.utc)


def validate(e):
    for key in (
        "story",
        "topic",
        "scope",
        "action",
        "source",
        "url",
        "published_at",
        "seen_at",
    ):
        if not isinstance(e.get(key), str) or not e[key].strip():
            raise ValueError(f"イベントの {key} がない")
    url = urlsplit(e["url"])
    if url.scheme != "https" or not url.hostname or url.username is not None:
        raise ValueError("出典の https URL が必要")
    if e["scope"] not in (*PAIRS, "market") or e["source"] not in (
        "primary",
        "press",
        "unverified",
    ):
        raise ValueError("対象または出典区分が不正")
    topics = {
        "trade": POLICY,
        "macro": POLICY,
        "ai_security": SECURITY,
        "security": SECURITY,
    }
    topic = e["topic"]
    if topic not in topics or e["action"] not in set(topics[topic]) | WATCH | {
        "withdrawn"
    }:
        raise ValueError("分類と事実の組合せが不正")
    pub, seen = instant(e["published_at"]), instant(e["seen_at"])
    if seen < pub:
        raise ValueError("公表より前の観測")
    return pub, seen


def digest(events, at, *, ttl=TTL):
    """同一案件・対象の正式更新だけが旧判断を置換。転載で有効期限は延びない。"""
    latest, watch = {}, set()
    for e in events:
        pub, seen = validate(e)
        if seen > at:
            continue
        key = (e["story"], e["scope"])
        action = e["action"]
        if e["source"] != "primary" or action in WATCH:
            if at < pub + ttl:
                watch.add((*key, action))
            continue
        if key not in latest or pub > latest[key][0]:
            latest[key] = pub, {action}
        elif pub == latest[key][0]:
            latest[key][1].add(action)

    result = {}
    for pair in PAIRS:
        active = {}
        for (story, scope), (pub, actions) in latest.items():
            if scope not in ("market", pair) or at >= pub + ttl:
                continue
            signs = {(POLICY | SECURITY).get(a, 0) for a in actions}
            if signs != {0}:
                active[f"{scope}/{story}"] = sorted(signs)
        sides = {s for values in active.values() for s in values}
        result[pair] = {
            "bias": next(iter(sides)) if len(sides) == 1 else 0,
            "conflict": len(sides) > 1,
            "active": active,
            "watch": sorted([s, a] for s, sc, a in watch if sc in ("market", pair)),
        }
    return result


def archive(root, at):
    events = []
    scans = {}
    for file in sorted(root.glob("*.json")):
        daily = json.loads(file.read_text(encoding="utf-8"))
        if "events" not in daily and "event_scan" not in daily:
            continue
        written = instant(daily["written_at"])
        if written > at:
            continue
        if daily.get("event_scan") not in (
            "complete",
            "partial",
            "missing",
        ) or not isinstance(daily.get("events"), list):
            raise ValueError(f"{file}: 調査状態または一覧が不正")
        if daily["event_scan"] == "missing" and daily["events"]:
            raise ValueError("未取得とイベントの記録が矛盾")
        scans[written] = daily["event_scan"]
        for event in daily["events"]:
            if validate(event)[1] > written:
                raise ValueError(f"{file}: 作成後に観測した情報")
            events.append(event)
    last = max(scans, default=None)
    status = scans[last] if last and at - last < timedelta(hours=36) else "missing"
    pairs = digest(events, at)
    if status != "complete":
        for summary in pairs.values():
            summary["bias"] = 0
    return {"scan": status, "as_of": at.isoformat(), "pairs": pairs}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("outlook"))
    parser.add_argument("--at", type=instant)
    args = parser.parse_args()
    print(
        json.dumps(
            archive(args.root, args.at or datetime.now(timezone.utc)),
            ensure_ascii=False,
            indent=2,
        )
    )
