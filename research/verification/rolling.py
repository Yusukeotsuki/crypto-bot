"""年次の戦略選択と固定戦略を同じ約定条件で比較する。"""

import argparse
import itertools
import json
from math import sqrt
from pathlib import Path
from statistics import pstdev

from cbot import momentum
from cbot.account import Account
from cbot.util import D, load_toml

from .allocation import replay, signals
from .downtrend import END, PAIRS, load_prices, ms

FIRST = 460
NAMES = ("dynamic", "vol", "relative")
YEARS = range(2022, 2027)


def scale(prices):
    """30日間の実現ボラが年率40%を超える場合のみ枠を絞る。"""
    if len(prices) != 31:
        raise ValueError("31終値が必要")
    sigma = pstdev(b / a - 1 for a, b in itertools.pairwise(prices)) * sqrt(365)
    return 1 if sigma <= 0.4 else 0.4 / sigma


def inputs(data, delay):
    if delay not in (1, 2):
        raise ValueError("約定ラグが不正")
    prices = {p: [r[3] for r in data[p]] for p in PAIRS}
    scales = {p: [] for p in PAIRS}
    pair = {p: [] for p in PAIRS}
    for i in range(FIRST, len(prices[PAIRS[0]])):
        j = i - delay
        scores = {}
        for p, c in prices.items():
            scales[p].append(scale(c[j - 30 : j + 1]))
            scores[p] = c[j] / c[j - 28]
        for p, other in zip(PAIRS, reversed(PAIRS)):
            diff = scores[p] - scores[other]
            state = 1 if diff > 0 else -1 if diff < 0 else 0
            # dynamic の買い枠30%の1/3で10%。空売りも新規時10%。
            pair[p].append((state, 1 / 3 if state == 1 else 0))
    return scales, pair


def choose(history, year):
    def score(name):
        values = []
        for y in (year - 2, year - 1):
            s = history[y][name]["sharpe"]
            if s is None:
                return float("-inf")
            values.append(s)
        return sum(values) / 2

    return max(NAMES, key=score)


def chain(parts):
    path = []
    base = 1
    for part in parts:
        path.extend(base * v for v in part)
        base = path[-1]
    return momentum.metrics(path)


def study(root):
    cfg = load_toml("config.toml")
    rows = {p: load_prices(root, p) for p in PAIRS}
    refs = {"hold": [], "28d": [], "ensemble": []}
    acc = Account.fresh(cfg, END)
    results = {}
    picks = {}
    for scenario, delay, factor in [
        ("normal", 1, 1),
        ("double", 1, 2),
        ("delay", 2, 1),
    ]:
        history, paths = {}, {}
        for year in YEARS:
            if year >= 2024 and scenario == "normal":
                picks[year] = choose(history, year)
            start = ms(f"{year}-01-01")
            end = min(END, ms(f"{year + 1}-01-01"))
            data = {
                p: [r for r in rows[p] if start - FIRST * D <= r[5] < end]
                for p in PAIRS
            }
            if any(
                [r[5] for r in bars] != list(range(start - FIRST * D, end, D))
                for bars in data.values()
            ):
                raise ValueError("日足の期間不一致")
            if scenario == "normal" and year >= 2024:
                for label, parts in refs.items():
                    legs = []
                    for p, bars in data.items():
                        c = [b[3] for b in bars]
                        if label == "hold":
                            w = [1.0] * len(c)
                        elif label == "28d":
                            w = momentum.tranche_weights(momentum.momentum_on(c))
                        else:
                            w = momentum.ensemble_weights(c)
                        cost = acc.fee(p) + acc.slip(p, None)
                        legs.append(momentum.simulate(bars, w, cost, FIRST)["equity"])
                    parts.append([(a + b) / 2 for a, b in zip(*legs, strict=True)])
            baseline = {p: signals(data[p], FIRST, delay) for p in PAIRS}
            scales, pair = inputs(data, delay)
            history[year], paths[year] = {}, {}
            for name in NAMES:
                path = []
                history[year][name] = replay(
                    cfg,
                    data,
                    FIRST,
                    pair if name == "relative" else baseline,
                    "dynamic",
                    factor,
                    scales=scales if name == "vol" else None,
                    record=path,
                )
                paths[year][name] = path
        total = {
            name: chain(
                paths[y][picks[y] if name == "selected" else name] for y in picks
            )
            for name in (*NAMES, "selected")
        }
        results[scenario] = {"years": history, "total": total}
    return {
        "picks": picks,
        "results": results,
        "refs": {k: chain(v) for k, v in refs.items()},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("hist/ensemble"))
    print(json.dumps(study(parser.parse_args().cache), ensure_ascii=False, indent=2))
