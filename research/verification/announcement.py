"""FOMC声明後15分・1時間・4時間の初動と、その後の追加下落。全てUTC。"""

import argparse
import json
from datetime import datetime, timedelta, timezone
from math import isfinite, prod
from pathlib import Path
from statistics import fmean
from zoneinfo import ZoneInfo

from cbot.account import Account
from cbot.util import D, H, load_toml

from .downtrend import PAIRS, load_prices, quote
from .ensemble import cached

BAR = H // 4


def announcements(book):
    from openpyxl import load_workbook

    data = load_workbook(book, read_only=True, data_only=True)
    try:
        values = iter(data["Monetary Events"].values)
        header = list(next(values))
        result = []
        for row in values:
            local = row[header.index("date_time")]
            if 2022 <= local.year <= 2026 and not row[header.index("Unscheduled")]:
                result.append(
                    int(
                        local.replace(tzinfo=ZoneInfo("America/New_York")).timestamp()
                        * 1000
                    )
                )
        if (
            len(result) != 40
            or result != sorted(set(result))
            or any(t % BAR for t in result)
        ):
            raise ValueError("声明時刻を確認")
        return result
    finally:
        data.close()


def candles(root, pair, t):
    day = datetime.fromtimestamp(t / 1000, timezone.utc)
    series = {}
    for k in (0, 1):
        stamp = (day + timedelta(days=k)).strftime("%Y%m%d")
        url = f"https://public.bitbank.cc/{pair}/candlestick/15min/{stamp}"
        raw = json.loads(cached(root / f"{pair}_{stamp}.json", url))
        chunk = raw["data"]["candlestick"][0]
        if chunk["type"] != "15min":
            raise ValueError("足種不一致")
        for o, h, l, c, _v, ts in chunk["ohlcv"]:
            prices = list(map(float, (o, h, l, c)))
            start = int(ts)
            if (
                start in series
                or start % BAR
                or not all(isfinite(v) and v > 0 for v in prices)
                or not prices[2]
                <= min(prices[0], prices[3])
                <= max(prices[0], prices[3])
                <= prices[1]
            ):
                raise ValueError("15分足の異常")
            series[start] = prices
    if not all(k in series for k in range(t, t + D, BAR)):
        raise ValueError(f"{pair} {day}: 発表前後の15分足不足")
    return series


def simulate(t, series, count, fee, rate):
    signal = t + count * BAR
    initial = series[signal - BAR][3] / series[t][0] - 1
    # 判定後にさらに15分待ち、発表24時間後の終値で手仕舞い。
    entry = signal + BAR
    px = series[entry][0]
    final = series[t + D - BAR][3]
    cover = final
    exit_at = t + D - BAR
    for k in range(entry, t + D, BAR):
        if series[k][1] >= px * 1.05:
            cover = max(px * 1.05, series[k][0])
            exit_at = k
            break
    cost = fee(entry) + fee(exit_at) * cover / px + rate
    short = (px - cover) / px - cost
    hold = (final - px) / px - fee(entry) - fee(t + D - BAR) * final / px
    return {
        "initial": initial,
        "next": final / px - 1,
        "hold": hold,
        "sell": short,
        "react": short if initial < 0 else 0.0,
    }


def aggregate(events):
    def total(name):
        return round(
            100 * (prod(1 + 0.1 * sum(x[name] for x in group) for group in events) - 1),
            3,
        )

    trades = [0.1 * sum(x["react"] for x in group) for group in events]
    nav = peak = 1.0
    dd = 0
    for change in trades:
        nav *= 1 + change
        peak = max(peak, nav)
        dd = max(dd, 1 - nav / peak)
    selected = [x for group in events for x in group if x["initial"] < 0]
    return {
        "meetings": len(events),
        "active_events": sum(any(x["initial"] < 0 for x in group) for group in events),
        "positive_events": sum(change > 0 for change in trades),
        "event_close_dd_pct": round(dd * 100, 3),
        "without_best_pct": round(100 * (nav / (1 + max(trades, default=0)) - 1), 3),
        "negative_pairs": len(selected),
        "continued": sum(x["next"] < 0 for x in selected),
        "mean_after_pct": round(fmean(x["next"] for x in selected) * 100, 3)
        if selected
        else None,
        "buy_pct": total("hold"),
        "sell_pct": total("sell"),
        "react_pct": total("react"),
    }


def study(root, cache, book, *, controls=True):
    cfg = load_toml("config.toml")
    times = announcements(book)
    acc = Account.fresh(cfg, times[0])
    rates = cfg["costs"]["short_interest_daily_bps"] / 10000
    cost = {}
    for p in PAIRS:
        cost[p] = {}
        for r in load_prices(cache, p):
            turn = r[3] * r[4]
            cost[p][r[5] + D] = (
                acc.fee(p) + acc.slip(p, turn) + quote(1, turn, cfg)["ask"] - 1
            )
    result = {}
    for label, offset, factor in [
        ("fomc", 0, 1),
        ("double", 0, 2),
        ("prior_week", 7, 1),
    ]:
        if offset and not controls:
            continue
        actions = {n: [] for n in (1, 4, 16)}
        for when in times:
            t = when - offset * D
            series = {p: candles(root, p, t) for p in PAIRS}
            for n, records in actions.items():
                group = [
                    simulate(
                        t,
                        series[p],
                        n,
                        lambda ts, p=p, f=factor: f * cost[p][ts // D * D],
                        rates * factor,
                    )
                    for p in PAIRS
                ]
                records.append(group)
        result[label] = {
            n * 15: {
                "all": aggregate(rows),
                "2022-25": aggregate(rows[:-8]),
                "2026": aggregate(rows[-8:]),
                "annual_pct": [
                    aggregate(rows[k : k + 8])["react_pct"] for k in range(0, 40, 8)
                ],
            }
            for n, rows in actions.items()
        }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("hist/ensemble"))
    parser.add_argument("--bars", type=Path, default=Path("hist/cycles"))
    parser.add_argument("--book", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(study(args.bars, args.cache, args.book), indent=2))
