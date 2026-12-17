"""FOMCと通商政策の後に建玉が減った場合の検証。日付はUTC、実際の運用とは分離。"""

import argparse
import hashlib
import json
from datetime import timedelta
from math import isfinite
from pathlib import Path
from statistics import fmean, median

from cbot import momentum
from cbot.account import Account
from cbot.util import D, load_toml

from .allocation import replay, signals
from .downtrend import PAIRS, load_prices, ms
from .ensemble import EPOCH, H, funding, interest
from .event_study import sample
from .events import POLICY

START, STOP = ms("2024-02-01"), ms("2026-12-01")
FIRST = 460
SOURCE = "https://www.frbsf.org/wp-content/uploads/USMPD.xlsx"


def date_of(t):
    return (EPOCH + timedelta(days=t // D)).isoformat()


def surprises(book):
    # 研究時だけ openpyxl が必要。全期間で推定した主成分は使わない。
    from openpyxl import load_workbook

    data = load_workbook(book, read_only=True, data_only=True)
    try:
        rows = iter(data["Monetary Events"].values)
        columns = list(next(rows))
        out = {}
        for row in rows:
            day = ms(row[columns.index("Date")].date().isoformat())
            if not START <= day + 3 * D < STOP:
                continue
            bp = row[columns.index("MP2")]
            if day in out or bp is None or not isfinite(bp):
                raise ValueError("MP2 の重複・欠測")
            out[day] = round(100 * bp, 4)
        if len(out) != 23:
            raise ValueError("FOMC 23会合が必要")
        return out
    finally:
        data.close()


def calendar(mp2, policy):
    # 同じ日を1観測。相反する正式決定は方向ゼロ。監視段階は含めない。
    days = {d: {-1 if b >= 1 else 1 if b <= -1 else 0} for d, b in mp2.items()}
    for e in policy:
        if e["topic"] == "trade" and e["source"] == "primary" and e["action"] in POLICY:
            days.setdefault(ms(e["date"]), set()).add(POLICY[e["action"]])
    return {
        d: next(iter(v)) if len(v) == 1 else 0
        for d, v in sorted(days.items())
        if START <= d + 3 * D < STOP
    }


def unwind(day, rates, oi):
    # 公表日-1の資金調達率合計。OKX日次ラベルは公表日前後の16時UTC。
    # 取引は公表日+3の0時以降なので、直近ラベルから32時間空く。
    last = day + D + 16 * H
    rate, before, after = rates[day - D], oi[last - 2 * D], oi[last]
    if not all(map(isfinite, (rate, before, after))) or min(before, after) <= 0:
        raise ValueError("先物データ不正")
    return rate > 0 and after < before


def exposure(days, stress, mode, lag=0):
    # 悪材料で最大7日。新しい正式発表があればその時点で再評価。
    until = 0
    out = {}
    for t in range(START, STOP, D):
        d = t - (3 + lag) * D
        if d in days:
            triggered = days[d] < 0 and (mode == "news" or stress[d])
            until = t + 7 * D if triggered else 0
        out[t] = t < until
    return out


def plan_on(base, flag, mode):
    if mode == "price" or not flag or base[0] == -1:
        return base
    if mode == "short":
        return (-1, 0)
    return (0, 0) if base[0] == 1 else base


def observations(days, mp2, stressed, bars):
    rows = []
    for d, side in days.items():
        t = d + 3 * D
        if t + 21 * D > STOP:
            continue
        row = {
            "day": date_of(d),
            "bias": side,
            "mp2_bp": mp2.get(d),
            "stress": [p for p in PAIRS if stressed[p][d]],
        }
        for horizon in (1, 7, 21):
            row[horizon] = 100 * fmean(
                bars[p][t + (horizon - 1) * D][3] / bars[p][t][0] - 1 for p in PAIRS
            )
        rows.append(row)
    return rows


def summarize(rows):
    return (
        {
            h: {
                "n": len(rows),
                "down": sum(r[h] < 0 for r in rows),
                "mean": round(fmean(r[h] for r in rows), 2),
                "median": round(median(r[h] for r in rows), 2),
            }
            for h in (1, 7, 21)
        }
        if rows
        else {}
    )


def separate(rows):
    """近い発表の重複を外す感度確認。最初の発表から21日間は新規採用しない。"""
    kept = []
    for row in sorted(rows, key=lambda r: r["day"]):
        if not kept or ms(row["day"]) >= ms(kept[-1]["day"]) + 21 * D:
            kept.append(row)
    return kept


def study(cache, archive, book):
    mp2 = surprises(book)
    days = calendar(mp2, sample())
    data, stress = {}, {}
    for p in PAIRS:
        symbol = p.split("_")[0].upper()
        data[p] = [r for r in load_prices(cache, p) if START - FIRST * D <= r[5] < STOP]
        if data[p][FIRST][5] != START or data[p][-1][5] != STOP - D:
            raise ValueError("価格履歴不足")
        rate, oi = funding(archive, symbol), interest(archive, symbol)
        stress[p] = {d: unwind(d, rate, oi) for d in days}
    bars = {p: {r[5]: r for r in data[p]} for p in PAIRS}
    obs = observations(days, mp2, stress, bars)
    negative = [r for r in obs if r["bias"] < 0]
    groups = {
        "all": obs,
        "negative": negative,
        "negative_spaced": separate(negative),
        "other_fomc": [r for r in obs if r["bias"] >= 0 and r["mp2_bp"] is not None],
        "other": [r for r in obs if r["bias"] >= 0],
        "hawkish": [r for r in negative if r["mp2_bp"] is not None],
        "tariff": [r for r in negative if r["mp2_bp"] is None],
        "both": [r for r in negative if len(r["stress"]) == 2],
        "not_both": [r for r in negative if len(r["stress"]) < 2],
        "early": [r for r in negative if r["day"] < "2026"],
        "recent": [r for r in negative if r["day"] >= "2026"],
    }
    cfg = load_toml("config.toml")
    results = {}
    for label, start, end in [
        ("full", START, STOP),
        ("2024-25", START, ms("2026-01-01")),
        ("2026", ms("2026-01-01"), STOP),
    ]:
        sub = {
            p: [r for r in data[p] if start - FIRST * D <= r[5] < end] for p in PAIRS
        }
        acc = Account.fresh(cfg, start)
        fees = {p: acc.fee(p) + acc.slip(p, None) for p in PAIRS}
        out = momentum.portfolio_window(sub, fees, start, end)
        base = {p: signals(sub[p], FIRST, 1) for p in PAIRS}
        for mode, lag in [
            ("price", 0),
            ("news", 0),
            ("joint", 0),
            ("short", 0),
            ("news", 1),
            ("joint", 1),
            ("short", 1),
        ]:
            plan = {}
            for p in PAIRS:
                flags = exposure(days, stress[p], mode, lag)
                plan[p] = [
                    plan_on(b, flags[start + i * D], mode)
                    for i, b in enumerate(base[p])
                ]
            stat = replay(cfg, sub, FIRST, plan, "dynamic")
            stat["changes"] = sum(
                x != y for p in PAIRS for x, y in zip(base[p], plan[p])
            )
            out[mode + ("_late" if lag else "")] = stat
        results[label] = out
    return {
        "sha256": hashlib.sha256(book.read_bytes()).hexdigest(),
        "groups": {k: summarize(v) for k, v in groups.items()},
        "results": results,
        "events": obs,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("hist/ensemble"))
    parser.add_argument("--archive", type=Path, default=Path("hist/ensemble/archive"))
    parser.add_argument("--book", type=Path, required=True, help=SOURCE)
    a = parser.parse_args()
    print(json.dumps(study(a.cache, a.archive, a.book), ensure_ascii=False, indent=2))
