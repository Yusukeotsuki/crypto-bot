"""2022年以降のBTC・ETH円。マクロのラグは仮定であり、改訂前の公表値の復元ではない。"""

import argparse
import csv
import json
from bisect import bisect_right
from datetime import date
from io import TextIOWrapper
from math import isfinite
from pathlib import Path
from statistics import fmean
from zipfile import ZipFile

from cbot import momentum
from cbot.account import Account
from cbot.util import D, load_toml

from .allocation import replay, signals
from .downtrend import END, PAIRS, load_prices, ms
from .ensemble import cached

FIRST = 460
START = ms("2022-01-01")
BIS_URL = "https://data.bis.org/static/bulk/WS_GLI_csv_flat.zip"
# 観測日からの最低待機日数、比較する観測数、データ鮮度の上限
PARAM = {
    "DFII10": (5, 63, 12),
    "DTWEXBGS": (14, 63, 24),
    "M2SL": (75, 3, 111),
    "GLI": (150, 1, 248),
}
RULES = (
    "price",
    "no_short",
    "cycle",
    "extend",
    "macro_extend",
    "macro_gate",
    "usd_gate",
)


def bis_data(path):
    series = {}
    with ZipFile(path) as archive, archive.open("WS_GLI_csv_flat.csv") as raw:
        for row in csv.reader(TextIOWrapper(raw, encoding="utf-8-sig")):
            # WS_GLI 四半期、米国外の非銀行へのドル建て信用の前年比
            if [s.split(":")[0] for s in row[3:11]] != [
                "Q",
                "USD",
                "3P",
                "N",
                "A",
                "I",
                "B",
                "771",
            ]:
                continue
            year, q = map(int, row[11].split("-Q"))
            following = date(year + int(q == 4), q % 4 * 3 + 1, 1)
            stamp = ms(following.isoformat()) - D
            if stamp in series:
                raise ValueError("BISの重複")
            series[stamp] = float(row[12])
    return series


def macro_data(root):
    out = {}
    for name in PARAM:
        if name == "GLI":
            file = root / "bisflat.zip"
            if not file.exists():
                cached(file, BIS_URL)
            out[name] = bis_data(file)
        else:
            csv_raw = cached(
                root / f"{name}.csv",
                f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={name}",
            )
            values = {}
            for row in csv.DictReader(csv_raw.decode("utf-8-sig").splitlines()):
                if row[name] not in ("", "."):
                    day = ms(row["observation_date"])
                    if day in values:
                        raise ValueError("FREDの重複")
                    values[day] = float(row[name])
            out[name] = values
    return {name: (sorted(series), series) for name, series in out.items()}


def adverse(macro, t, extra=0):
    flags = {}
    for name, (lag, steps, stale) in PARAM.items():
        dates, values = macro[name]
        i = bisect_right(dates, t - (lag + extra) * D) - 1
        if i < steps or t - dates[i] > (stale + extra) * D:
            raise ValueError(f"{name}の履歴不足")
        a, b = dates[i - steps], dates[i]
        low, high = {"M2SL": (89, 92), "GLI": (89, 92)}.get(name, (82, 100))
        if not low * D <= b - a <= high * D or not all(
            isfinite(values[k]) for k in (a, b)
        ):
            raise ValueError(f"{name}の間隔・値が不正")
        change = values[b] - values[a]
        flags[name] = change > 0 if name in ("DFII10", "DTWEXBGS") else change < 0
    return flags


def regimes(rows, delay=1):
    closes = [r[3] for r in rows]
    out = []
    for i in range(FIRST, len(rows)):
        j = i - delay
        marks = [closes[j - 63], closes[j - 126], fmean(closes[j - 199 : j + 1])]
        out.append(
            (sum(closes[j] < m for m in marks), sum(closes[j] > m for m in marks))
        )
    return out


def decide(base, votes, stress, rule):
    if rule not in RULES:
        raise ValueError("条件不明")
    last = 0
    plan = []
    for (state, weight), (down, up), risk in zip(base, votes, stress, strict=True):
        if rule == "cycle":
            if down == 3 or (last == -1 and down >= 2):
                state = -1
            elif up == 3 or (last == 1 and up >= 2):
                state = 1
            else:
                state = 0
        elif rule in ("extend", "macro_extend"):
            if last == -1 and down >= 2 and (rule == "extend" or risk):
                state = -1
        elif rule in ("macro_gate", "usd_gate") and state == -1 and not risk:
            state = 0
        plan.append((state, weight))
        last = state
    return plan


def window(cfg, rows, macro, start, end, mode):
    data = {p: [r for r in rows[p] if start - FIRST * D <= r[5] < end] for p in PAIRS}
    if any(v[FIRST][5] != start or v[-1][5] != end - D for v in data.values()):
        raise ValueError("価格不足")
    delay = 2 if mode == "late" else 1
    features = [
        adverse(macro, t, 30 if mode == "macro_late" else 0)
        for t in range(start, end, D)
    ]
    base = {p: signals(data[p], FIRST, delay) for p in PAIRS}
    votes = {p: regimes(data[p], delay) for p in PAIRS}
    acc = Account.fresh(cfg, start)
    fees = {p: acc.fee(p) + acc.slip(p, None) for p in PAIRS}
    out = momentum.portfolio_window(data, fees, start, end) if mode == "normal" else {}
    for rule in RULES:
        stress = [
            f["DTWEXBGS"] if rule == "usd_gate" else sum(f.values()) >= 3
            for f in features
        ]
        decisions = {p: decide(base[p], votes[p], stress, rule) for p in PAIRS}
        log = []
        stats = replay(
            cfg,
            data,
            FIRST,
            decisions,
            "no_short" if rule == "no_short" else "dynamic",
            factor=2 if mode == "double" else 1,
            short_log=log,
        )
        stats.update(
            shorts=len(log),
            net_short_yen=round(sum(x["net_yen"] for x in log)),
            max_days=max((x["days"] for x in log), default=0),
            mean_days=round(fmean(x["days"] for x in log), 1) if log else 0,
            days30=sum(x["days"] >= 30 for x in log),
        )
        out[rule] = stats
    return out


def diagnostic(rows, macro):
    # 重ならない63日ごとの単純な市場騰落率。運用成績とは分離。
    buckets = {k: [[], []] for k in (*PARAM, "combined")}
    prices = {p: {r[5]: r for r in rows[p]} for p in PAIRS}
    for t in range(START, END - 62 * D, 63 * D):
        flags = adverse(macro, t)
        flags["combined"] = sum(flags.values()) >= 3
        move = (
            fmean(prices[p][t + 62 * D][3] / prices[p][t][0] - 1 for p in PAIRS) * 100
        )
        for k, flag in flags.items():
            buckets[k][flag].append(move)
    return {
        k: [
            {
                "n": len(b),
                "mean": round(fmean(b), 2) if b else None,
                "down": sum(v < 0 for v in b),
            }
            for b in groups
        ]
        for k, groups in buckets.items()
    }


def study(cache, macro_root):
    cfg = load_toml("config.toml")
    rows = {p: load_prices(cache, p) for p in PAIRS}
    macro = macro_data(macro_root)
    out = {"market": diagnostic(rows, macro)}
    for mode in ("normal", "double", "late", "macro_late"):
        out[mode] = window(cfg, rows, macro, START, END, mode)
    for year in range(2022, 2027):
        out[year] = window(
            cfg,
            rows,
            macro,
            ms(f"{year}-01-01"),
            min(ms(f"{year + 1}-01-01"), END),
            "normal",
        )
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("hist/ensemble"))
    parser.add_argument("--macro", type=Path, default=Path("hist/cycles"))
    args = parser.parse_args()
    print(json.dumps(study(args.cache, args.macro), ensure_ascii=False, indent=2))
