"""先物、出来高、局面分類を動的配分と比較する。"""

import argparse
import json
from datetime import date, timedelta
from pathlib import Path
from statistics import fmean, pstdev

from cbot import momentum
from cbot.account import Account
from cbot.util import D, load_toml

from .allocation import replay, signals
from .downtrend import PAIRS, load_prices, ms
from .ensemble import flags, funding, interest
from .rolling import scale

FIRST = 800
START = ms("2024-05-01")
END = ms("2026-12-01")
LABELS = (0, -1, 1)


def features(rows, i):
    if i < 30:
        raise ValueError("履歴不足")
    c = rows[i][3]
    return (
        c / rows[i - 7][3] - 1,
        c / rows[i - 28][3] - 1,
        pstdev(rows[k][3] / rows[k - 1][3] - 1 for k in range(i - 29, i + 1)),
        fmean(r[4] for r in rows[i - 6 : i + 1])
        / fmean(r[4] for r in rows[i - 29 : i + 1])
        - 1,
    )


def label(change):
    return 1 if change > 0.03 else -1 if change < -0.03 else 0


def fit(rows, last):
    """最後の教師ラベルがlastの終値で判明。"""
    x = []
    y = []
    for j in range(last - 736, last - 6):
        x.append(features(rows, j))
        y.append(label(rows[j + 7][3] / rows[j][3] - 1))
    sd = [pstdev(col) or 1 for col in zip(*x, strict=True)]
    centers = {}
    for group in LABELS:
        members = [v for v, g in zip(x, y, strict=True) if g == group]
        if members:
            centers[group] = tuple(fmean(col) for col in zip(*members, strict=True))

    def classify(v):
        return min(
            centers,
            key=lambda g: sum(
                ((a - b) / s) ** 2 for a, b, s in zip(v, centers[g], sd, strict=True)
            ),
        )

    return classify, max(LABELS, key=y.count)


def plans(rows, delay, derivatives=None, freeze=False):
    if delay not in (1, 2):
        raise ValueError("不正な遅延")
    base = signals(rows, FIRST, delay)
    out = {"dynamic": base, "vol": base, "volume": [], "ml": []}
    if derivatives:
        out.update(funding=[], oi=[], either=[])
    scales = []
    predictions = []
    year = None
    for i, (state, w) in enumerate(base, FIRST):
        j = i - delay
        t = rows[i][5]
        current = (date(1970, 1, 1) + timedelta(days=t // D)).year
        if year is None or (not freeze and current != year):
            classify, majority = fit(rows, j)
            year = current
        v = features(rows, j)
        pred = classify(v)
        predictions.append((j, pred, majority))
        scales.append(scale([r[3] for r in rows[j - 30 : j + 1]]))
        # 上昇中の出来高減少で買い目標を半減。売りは維持。
        out["volume"].append((state, w / 2 if v[0] > 0 and v[3] < 0 else w))
        out["ml"].append((0, 0) if state * pred < 0 else (state, w))
        if derivatives:
            hot = flags(t - (delay - 1) * D, *derivatives)
            for key in ("funding", "oi", "either"):
                out[key].append((state, w / 2 if hot[key] else w))
    return out, scales, predictions


def evaluate(cfg, data, inputs, stop, factor=1, finalize=True):
    paths = {}
    for name in inputs[PAIRS[0]][0]:
        path = []
        replay(
            cfg,
            {p: rows[:stop] for p, rows in data.items()},
            FIRST,
            {p: x[0][name] for p, x in inputs.items()},
            "dynamic",
            factor,
            scales={p: x[1] for p, x in inputs.items()} if name == "vol" else None,
            record=path,
            finalize=finalize,
        )
        paths[name] = path
    return paths


def study(root):
    cfg = load_toml("config.toml")
    data = {
        p: [r for r in load_prices(root, p) if START - FIRST * D <= r[5] < END]
        for p in PAIRS
    }
    deriv = {}
    for p, rows in data.items():
        if [r[5] for r in rows] != list(range(START - FIRST * D, END, D)):
            raise ValueError("期間不一致")
        sym = p[:3].upper()
        deriv[p] = (funding(root / "archive", sym), interest(root / "archive", sym))
    a = Account.fresh(cfg, START)
    result = {
        "refs": momentum.portfolio_window(
            data, {p: a.fee(p) + a.slip(p, None) for p in PAIRS}, START, END
        )
    }
    split = (ms("2026-01-01") - START) // D
    for delay in (1, 2):
        inputs = {p: plans(rows, delay, deriv[p]) for p, rows in data.items()}
        for factor in [1, 2] if delay == 1 else [1]:
            paths = evaluate(cfg, data, inputs, None, factor)
            key = "delay" if delay == 2 else "double" if factor == 2 else "normal"
            result[key] = {n: momentum.metrics(path) for n, path in paths.items()}
            if key == "normal":
                result["late"] = {
                    n: momentum.metrics(path[split:], path[split - 1])
                    for n, path in paths.items()
                }
                result["accuracy"] = {}
                for p, (_, _, pred) in inputs.items():
                    rows = data[p]
                    truth = [
                        (label(rows[j + 7][3] / rows[j][3] - 1), g, m)
                        for j, g, m in pred
                        if j + 7 < len(rows)
                    ]
                    result["accuracy"][p] = [
                        len(truth),
                        sum(y == g for y, g, m in truth),
                        sum(y == m for y, g, m in truth),
                    ]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("hist/ensemble"))
    print(json.dumps(study(parser.parse_args().cache), ensure_ascii=False, indent=2))
