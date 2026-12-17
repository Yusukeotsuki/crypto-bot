"""朝の相場観に書いた事前予想と報道後の下落確率を、既存の日足から読み取り専用で採点。"""

import argparse
import json
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from statistics import fmean
from urllib.parse import urlsplit

from cbot.history import Store
from cbot.util import D

from .events import PAIRS, instant, validate

ACTIONS = {"tighten", "ease", "unchanged"}


def probability(value):
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ValueError("確率は0〜1")
    return value


def require(record, *keys):
    if not all(isinstance(record.get(k), str) and record[k].strip() for k in keys):
        raise ValueError(f"必須項目 {keys}")


def prior_key(prior, written):
    require(prior, "story", "scope", "topic", "due_at", "url")
    if prior["topic"] not in ("trade", "macro") or prior["scope"] not in (
        *PAIRS,
        "market",
    ):
        raise ValueError("事前予想の対象が不正")
    url = urlsplit(prior["url"])
    if url.scheme != "https" or not url.hostname or url.username is not None:
        raise ValueError("予想の出典が必要")
    if instant(prior["due_at"]) <= written:
        raise ValueError("事前登録が遅い")
    if prior.get("expected_action") not in ACTIONS:
        raise ValueError("予想区分が不正")
    return prior["story"], prior["scope"], prior["topic"]


def collect(root, at):
    priors, seen, records = {}, set(), []
    notes = []
    for file in sorted(root.glob("*.json")):
        doc = json.loads(file.read_text(encoding="utf-8"))
        if "expectations" not in doc and "events" not in doc:
            continue
        written = instant(doc["written_at"])
        if written <= at:
            notes.append((written, doc))
    for written, doc in sorted(notes, key=lambda item: item[0]):
        for item in doc.get("expectations", []):
            key = prior_key(item, written)
            priors.setdefault(key, []).append((written, item))
        for event in doc.get("events", []):
            reading = event.get("reading")
            if reading is None:
                continue
            pub, observed = validate(event)
            if observed > written:
                raise ValueError("記録後の観測")
            require(reading, "model", "channel", "invalidated_if")
            p = probability(reading["p_down_7d"])
            key = event["story"], event["scope"], event["topic"]
            identity = (*key, pub, event["action"])
            if identity in seen:
                continue
            seen.add(identity)
            # 同じ案件・期限内で直近の、公表より厳密に前の予想のみ。
            candidates = [
                x for t, x in priors.get(key, []) if t < pub <= instant(x["due_at"])
            ]
            expected = prior_url = None
            if (
                candidates
                and event["source"] == "primary"
                and event["action"] in ACTIONS
            ):
                expected = candidates[-1]["expected_action"]
                prior_url = candidates[-1]["url"]
            records.append(
                {
                    "story": key[0],
                    "scope": key[1],
                    "model": reading["model"],
                    "channel": reading["channel"],
                    "invalidated_if": reading["invalidated_if"],
                    "source": event["url"],
                    "prior_url": prior_url,
                    "published_at": pub.isoformat(),
                    "written_at": written.isoformat(),
                    "action": event["action"],
                    "expected": expected,
                    "surprise": None
                    if expected is None
                    else event["action"] != expected,
                    "p": p,
                }
            )
    return records


def prices(store):
    result = {}
    for pair in PAIRS:
        series = {}
        for row in store.load(pair, "1day")["bars"]:
            t = int(row[5])
            o, c = float(row[0]), float(row[3])
            if t % D or t in series or min(o, c) <= 0 or not all(map(isfinite, (o, c))):
                raise ValueError("日足の形式が不正")
            series[t] = (o, c)
        result[pair] = series
    return result


def score(record, bars, at):
    # 記録後の最初のUTC日足の始値から7日。方向の確率を評価し、投資収益には換算しない。
    first = (int(instant(record["written_at"]).timestamp() * 1000) // D + 1) * D
    if first + 7 * D > at.timestamp() * 1000:
        return {"status": "pending"}
    pairs = PAIRS if record["scope"] == "market" else [record["scope"]]
    if any(first + i * D not in bars[p] for p in pairs for i in range(7)):
        return {"status": "missing"}
    down = int(
        fmean(bars[p][first + 6 * D][1] / bars[p][first][0] - 1 for p in pairs) < 0
    )
    return {"status": "scored", "down": down, "brier": (record["p"] - down) ** 2}


def report(root, store, at):
    records = collect(root, at)
    bars = prices(store)
    rows = [r | score(r, bars, at) for r in records]
    values = [r["brier"] for r in rows if r["status"] == "scored"]
    return {
        "records": rows,
        "n_scored": len(values),
        "brier": fmean(values) if values else None,
        "constant_half": 0.25 if values else None,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("outlook"))
    parser.add_argument("--history", type=Path, default=Path("hist"))
    parser.add_argument("--at", type=instant)
    args = parser.parse_args()
    print(
        json.dumps(
            report(
                args.root, Store(args.history), args.at or datetime.now(timezone.utc)
            ),
            ensure_ascii=False,
            indent=2,
        )
    )
