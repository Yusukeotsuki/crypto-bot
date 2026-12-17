"""未観測90日を固定ルールで並行評価。公開日足以外は不要。"""

import argparse
import hashlib
import json
from datetime import UTC, date, datetime
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

from cbot import momentum
from cbot.account import Account
from cbot.util import D, load_toml

from .downtrend import PAIRS, ms
from .ensemble import cached
from .filters import FIRST, evaluate, plans

START = ms("2026-12-18")
LIMIT = START + 90 * D


def load(root, pair, start, end):
    bars = []
    for year in range(2024, 2028):
        if ms(f"{year}-01-01") >= end:
            break
        url = f"https://public.bitbank.cc/{pair}/candlestick/1day/{year}"
        raw = json.loads(cached(root / "cache" / f"{pair}-{year}.json", url))
        rows = raw if isinstance(raw, list) else raw["data"]["candlestick"][0]["ohlcv"]
        for o, h, l, c, v, t in rows:
            if start - FIRST * D <= int(t) < end:
                vals = list(map(float, (o, h, l, c, v)))
                if (
                    not all(isfinite(x) and x > 0 for x in vals)
                    or not vals[2]
                    <= min(vals[0], vals[3])
                    <= max(vals[0], vals[3])
                    <= vals[1]
                ):
                    raise ValueError("異常な日足")
                bars.append([*vals, int(t)])
    if [r[5] for r in bars] != list(range(start - FIRST * D, end, D)):
        raise ValueError(f"{pair} 日足欠損または重複")
    return bars


def paper(root, start, end, final):
    cfg = load_toml("config.toml")
    data = {p: load(root, p, start, end) for p in PAIRS}
    inputs = {p: plans(rows, 1, freeze=True) for p, rows in data.items()}
    paths = evaluate(cfg, data, inputs, None, finalize=final)
    acc = Account.fresh(cfg, start)
    costs = {p: acc.fee(p) + acc.slip(p, None) for p in PAIRS}
    return {
        "days": (end - start) // D,
        "liquidated_at_end": final,
        "bars_sha256": hashlib.sha256(
            json.dumps(data, sort_keys=True).encode()
        ).hexdigest(),
        "refs": momentum.portfolio_window(data, costs, start, end),
        "paper": {n: momentum.metrics(v) for n, v in paths.items()},
        "equity_yen": {
            n: round(v[-1] * cfg["account"]["initial_cash"]) for n, v in paths.items()
        },
    }


def run(root, asof):
    today = ms(datetime.now(UTC).date().isoformat())
    if asof > today:
        raise ValueError("未確定日を指定")
    end = min(asof, LIMIT)
    if end <= START:
        return {"days": 0, "status": "確定足待ち"}
    return paper(root, START, end, end == LIMIT)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--asof", type=date.fromisoformat, default=datetime.now(UTC).date()
    )
    parser.add_argument(
        "--cache", type=Path, help="検証用ローカル日足。通常は毎回新規取得"
    )
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        print(
            json.dumps(
                run(args.cache or Path(tmp), ms(args.asof.isoformat())),
                ensure_ascii=False,
                indent=2,
            )
        )
