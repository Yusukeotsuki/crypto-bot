"""公表日だけを使う事後調査。毎朝の実測記録とは混ぜない。"""

import argparse
import csv
import itertools
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import correlation, fmean

from cbot import momentum
from cbot.account import Account
from cbot.util import D, load_toml

from .allocation import replay, signals
from .downtrend import END, PAIRS, load_prices, ms
from .events import digest, instant


def sample():
    with (
        Path(__file__).with_name("tariffs_security.csv").open(encoding="utf-8") as file
    ):
        rows = list(csv.DictReader(file))
    for row in rows:
        # 公表日の翌日正午UTCまで待つ。観測ログではなく、日付ベースの仮定。
        available = instant(row["date"] + "T12:00:00Z") + timedelta(days=1)
        row.update(published_at=available.isoformat(), seen_at=available.isoformat())
    return rows


def overlay(base, bias, rule):
    if rule not in ("price", "veto", "lead", "explore"):
        raise ValueError("条件不明")
    state, _weight = base
    if rule == "price" or not bias or bias == state:
        return base
    if rule == "explore":
        return (-1, 0) if bias < 0 else base
    if rule == "lead":
        # dynamicの買い枠30%×1/3。空売り枠は元から10%。
        return bias, 1 / 3
    return 0, 0


def sensitivity(path, btc):
    """米株と同じ暦日のBTC円日次変化。非営業日は除く。予測には使わない。"""
    observations = {}
    with path.open(encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            if row["NASDAQCOM"] not in ("", "."):
                observations[ms(row["observation_date"])] = float(row["NASDAQCOM"])
    dates = sorted(observations)
    if dates[-1] < END - D:
        raise ValueError("NASDAQCOMの終端が不足")
    out = {}
    for year in range(2021, 2027):
        start = ms(f"{year}-01-01")
        stop = min(ms(f"{year + 1}-01-01"), END)
        days = [(a, b) for a, b in itertools.pairwise(dates) if start <= b < stop]
        if len(days) < 225 or any(b - a > 5 * D for a, b in days):
            raise ValueError("NASDAQCOMの履歴不足")
        x = [observations[b] / observations[a] - 1 for a, b in days]
        y = [btc[b][3] / btc[b - D][3] - 1 for _, b in days]
        drops = [v * 100 for u, v in zip(x, y) if u <= -0.02]
        out[year] = {
            "n": len(x),
            "correlation": round(correlation(x, y), 3),
            "drops": len(drops),
            "mean_btc_pct": round(fmean(drops), 2) if drops else None,
        }
    return out


def study(cache, nasdaq=None):
    cfg = load_toml("config.toml")
    start, first = ms("2025-01-01"), 460
    rows = {p: load_prices(cache, p) for p in PAIRS}
    data = {p: [r for r in rows[p] if r[5] >= start - first * D] for p in PAIRS}
    if any(data[p][first][5] != start for p in PAIRS):
        raise ValueError("期間不一致")
    acc = Account.fresh(cfg, start)
    fees = {p: acc.fee(p) + acc.slip(p, None) for p in PAIRS}
    out = {"reference": momentum.portfolio_window(data, fees, start, END)}
    events = sample()
    days = [
        datetime.fromtimestamp(t / 1000, timezone.utc) for t in range(start, END, D)
    ]
    news = [digest(events, day) for day in days]
    base = {p: signals(data[p], first, 1) for p in PAIRS}
    # 7日騰落を見た後に足した探索。緩和・混在で価格ルールに戻る。
    week = [digest(events, day, ttl=timedelta(days=7)) for day in days]
    for rule, lag in [
        ("price", 0),
        ("veto", 0),
        ("lead", 0),
        ("veto", 1),
        ("lead", 1),
        ("explore", 0),
        ("explore", 1),
    ]:
        feed = week if rule == "explore" else news
        plan = {
            p: [
                overlay(signal, feed[k - lag][p]["bias"] if k >= lag else 0, rule)
                for k, signal in enumerate(base[p])
            ]
            for p in PAIRS
        }
        name = rule + ("_late" if lag else "")
        out[name] = replay(cfg, data, first, plan, "dynamic")
        out[name]["changed_pair_days"] = sum(
            a != b for p in PAIRS for a, b in zip(base[p], plan[p])
        )
    # 発表直後の急変とその後の継続を混同しない。初めて使える始値から計測。
    reactions = {}
    for date in sorted({e["date"] for e in events}):
        i = (ms(date) - start) // D + 2
        if i < 0 or i + 7 > len(days):
            raise ValueError("観察期間が不足")
        reactions[date] = {}
        for p in PAIRS:
            j = first + i
            reactions[date][p] = {
                "bias": news[i][p]["bias"],
                "pct_1_7": [
                    round((data[p][j + h - 1][3] / data[p][j][0] - 1) * 100, 2)
                    for h in (1, 7)
                ],
            }
    out["reactions"] = reactions
    if nasdaq:
        out["nasdaq"] = sensitivity(nasdaq, {r[5]: r for r in rows["btc_jpy"]})
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("hist/ensemble"))
    parser.add_argument("--nasdaq", type=Path)
    args = parser.parse_args()
    print(json.dumps(study(args.cache, args.nasdaq), ensure_ascii=False, indent=2))
