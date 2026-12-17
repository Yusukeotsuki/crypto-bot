"""上昇時の買い増し、複数期間、年次配分の比較。研究用。"""

import argparse
import json
from itertools import product
from math import sqrt
from pathlib import Path
from statistics import fmean, pstdev

from cbot import momentum
from cbot.util import D, load_toml

from .allocation import replay, signals
from .downtrend import END, PAIRS, load_prices, ms
from .rolling import FIRST, YEARS, chain, scale

LEGS = ("dynamic", "vol", "boost", "multi", "long28")
EQUAL = (0.2,) * len(LEGS)
GRID = [
    tuple(x / 4 for x in a) for a in product(range(3), repeat=len(LEGS)) if sum(a) == 4
]


def trend(c):
    if len(c) < 200:
        raise ValueError("履歴不足")
    avg = fmean(c[-200:])
    up = sum(c[-1] > c[-1 - n] for n in (28, 90, 180))
    down = sum(c[-1] < c[-1 - n] for n in (28, 90, 180))
    if c[-1] > avg and up >= 2:
        return 1, up / 3
    if c[-1] < avg and down >= 2:
        return -1, 0
    return 0, 0


def decisions(rows, delay):
    if delay not in (1, 2):
        raise ValueError("判定ラグ不正")
    c = [r[3] for r in rows]
    base = signals(rows, FIRST, delay)
    short_term = momentum.tranche_weights(momentum.momentum_on(c))
    out = {"dynamic": base, "vol": base, "boost": [], "multi": [], "long28": []}
    scales = []
    for i, (state, w) in enumerate(base, FIRST):
        j = i - delay
        hist = c[j - 199 : j + 1]
        scales.append(scale(hist[-31:]))
        strong = state == 1 and hist[-1] > hist[-91] and fmean(hist[-50:]) > fmean(hist)
        out["boost"].append((state, 1.0 if strong else w))
        out["multi"].append(trend(hist))
        out["long28"].append((1, short_term[j]))
    return out, scales


def blend(paths, weights):
    return [
        sum(w * v for w, v in zip(weights, day, strict=True))
        for day in zip(*(paths[n] for n in LEGS), strict=True)
    ]


def score(path):
    peak = 1.0
    dd = 0.0
    returns = []
    prev = 1.0
    for v in path:
        peak = max(peak, v)
        dd = max(dd, 1 - v / peak)
        returns.append(v / prev - 1)
        prev = v
    sd = pstdev(returns)
    return dd, fmean(returns) * sqrt(365) / sd if sd else 0.0


def optimize(history, year):
    def key(weights):
        first = blend(history[year - 2], weights)
        second = blend(history[year - 1], weights)
        dd, sr = score(first + [first[-1] * v for v in second])
        return (1, sr, -dd) if dd <= 0.10 else (0, -dd, sr)

    return max(GRID, key=key)


def study(root):
    cfg = load_toml("config.toml")
    rows = {p: load_prices(root, p) for p in PAIRS}
    picks = {}
    training = {}
    results = {}
    for label, delay, factor in [("normal", 1, 1), ("double", 1, 2), ("delay", 2, 1)]:
        history = {}
        annual = {}
        for y in YEARS:
            if y >= 2024 and label == "normal":
                picks[y] = optimize(history, y)
                training[y] = chain(blend(history[z], picks[y]) for z in (y - 2, y - 1))
            start = ms(f"{y}-01-01")
            end = min(END, ms(f"{y + 1}-01-01"))
            data = {
                p: [r for r in rows[p] if start - FIRST * D <= r[5] < end]
                for p in PAIRS
            }
            if any(
                [r[5] for r in bars] != list(range(start - FIRST * D, end, D))
                for bars in data.values()
            ):
                raise ValueError("日足不一致")
            inputs = {p: decisions(data[p], delay) for p in PAIRS}
            paths = {}
            for n in LEGS:
                paths[n] = []
                replay(
                    cfg,
                    data,
                    FIRST,
                    {p: inputs[p][0][n] for p in PAIRS},
                    "dynamic",
                    factor,
                    scales={p: inputs[p][1] for p in PAIRS} if n == "vol" else None,
                    record=paths[n],
                )
            paths["equal"] = blend(paths, EQUAL)
            if y >= 2024:
                paths["optimized"] = blend(paths, picks[y])
            history[y] = paths
            annual[y] = {n: momentum.metrics(v) for n, v in paths.items()}
        total = {
            n: chain(history[y][n] for y in picks)
            for n in (*LEGS, "equal", "optimized")
        }
        results[label] = {"annual": annual, "total": total}
    return {
        "training": training,
        "legs": LEGS,
        "grid": len(GRID),
        "weights": picks,
        "results": results,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("hist/ensemble"))
    print(json.dumps(study(parser.parse_args().cache), ensure_ascii=False, indent=2))
