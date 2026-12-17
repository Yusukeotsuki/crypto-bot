"""売買別学習・段階配分・出来高の全組合せを評価。研究専用。"""

import argparse
import json
from copy import deepcopy
from itertools import product
from pathlib import Path

import numpy as np

from cbot import momentum
from cbot.account import Account
from cbot.util import D, load_toml

from .allocation import replay, signals
from .downtrend import PAIRS, load_prices
from .meta import (
    ALT,
    END,
    FIRST,
    FOLDS,
    START,
    binary_model,
    market,
    outcome,
    training_data,
    vector,
)

COLS = ("r7", "r28", "vol30", "volume", "side", "weight", "ma200")
RULES = {
    model + ("_step" if step else "") + ("_volume" if volume else ""): (
        model,
        step,
        volume,
    )
    for model, step, volume in product(("meta", "split"), (False, True), (False, True))
}


def fit(cfg, history, cutoff):
    x, y = training_data(cfg, history, cutoff)
    models = {0: binary_model(x, y > 0)}
    for side in (-1, 1):
        take = x[:, 4] == side
        if len(np.unique(y[take] > 0)) < 2:
            raise ValueError("片側の学習例が不足")
        models[side] = binary_model(x[take], y[take] > 0)
    return models


def predict(model, x, explain):
    p = model.predict(x, num_threads=1)
    if not explain:
        return p, None
    values = model.predict(x, pred_contrib=True, num_threads=1)
    if not np.allclose(1 / (1 + np.exp(-values.sum(axis=1))), p):
        raise ValueError("SHAP寄与が予測と不一致")
    return p, values[:, :-1]


def fraction(p, step):
    if step:
        return 0.0 if p < 0.4 else 0.5 if p < 0.6 else 1.0
    return float(p >= 0.5)


def plans(rows, models, delay, audit=None, fee=0.0016, rate=0.0004):
    base = signals(rows, FIRST, delay)
    x = np.array(
        [vector(rows, i - delay, s, w) for i, (s, w) in enumerate(base, FIRST)]
    )
    probs = {key: np.zeros(len(x)) for key in ("meta", "split")}
    for start, end, fold in zip(FOLDS[:-1], FOLDS[1:], models, strict=True):
        lo, hi = (start - START) // D, (end - START) // D
        for side in (-1, 1):
            idx = np.array(
                [
                    k
                    for k in range(lo, hi)
                    if base[k][0] == side and (side == -1 or base[k][1] > 0)
                ],
                dtype=int,
            )
            if not len(idx):
                continue
            for name, m in (("meta", fold[0]), ("split", fold[side])):
                p, shap = predict(m, x[idx], audit is not None)
                probs[name][idx] = p
                if audit is not None:
                    for k, prob, v in zip(idx, p, shap, strict=True):
                        j = FIRST + k - 1
                        win = (
                            outcome(rows, j, side, fee, rate) > 0
                            if j + 5 < len(rows)
                            else None
                        )
                        audit.setdefault(
                            name + ("_long" if side == 1 else "_short"), []
                        ).append((prob, win, v))
    out = {"dynamic": (base, [1.0] * len(x))}
    for name, (model, step, volume) in RULES.items():
        decisions, scales = [], []
        for k, (s, w) in enumerate(base):
            size = fraction(probs[model][k], step)
            damp = volume and x[k, 0] > 0 and x[k, 3] < 0
            decisions.append((s, w / 2 if damp else w) if size else (0, 0))
            scales.append(size)
        out[name] = (decisions, scales)
    return out


def summarize(audit):
    out = {}
    for key, items in audit.items():
        shap = np.mean([np.abs(v) for _, _, v in items], axis=0)
        bins = []
        for size in (0, 0.5, 1):
            sample = [
                (p, y)
                for p, y, _ in items
                if y is not None and fraction(p, True) == size
            ]
            if sample:
                bins.append(
                    [
                        size,
                        len(sample),
                        round(float(np.mean([p for p, y in sample])), 3),
                        round(float(np.mean([y for p, y in sample])), 3),
                    ]
                )
        out[key] = {
            "n": len(items),
            "shap": dict(zip(COLS, shap.round(4).tolist(), strict=True)),
            "bins": bins,
        }
    return out


def reality(paths, block=14, reps=5000, benchmark="meta", candidates=RULES):
    """日次収益差の最大値。全案の同じ日を循環ブロックで抽出して中心化。"""
    names = [benchmark] + [n for n in candidates if n != benchmark]
    values = np.array([paths[n] for n in names])
    ret = values / np.column_stack((np.ones(len(names)), values[:, :-1])) - 1
    diff = ret[1:] - ret[0]
    mu = diff.mean(axis=1)
    n = diff.shape[1]
    rng = np.random.default_rng(42)
    null = []
    for offset in range(0, reps, 100):
        starts = rng.integers(
            n, size=(min(100, reps - offset), (n + block - 1) // block)
        )
        indices = ((starts[:, :, None] + np.arange(block)) % n).reshape(
            len(starts), -1
        )[:, :n]
        null.extend((diff[:, indices].mean(axis=2) - mu[:, None]).max(axis=0))
    return {
        "block": block,
        "best": names[1 + int(mu.argmax())],
        "max_daily_bps": round(float(mu.max() * 10000), 3),
        "p": round((1 + int(np.sum(np.asarray(null) >= mu.max()))) / (reps + 1), 4),
    }


def study(root):
    cfg = load_toml("config.toml")
    history = {p: load_prices(root, p) for p in PAIRS}
    result = {}
    for delay in (1, 2):
        models = [fit(cfg, history, t - (delay - 1) * D) for t in FOLDS[:-1]]
        for usd, pairs in product((False, True), (PAIRS, ALT)):
            key = ("bitstamp" if usd else "bitbank") + "_" + pairs[0][:3]
            local = deepcopy(cfg)
            if usd:
                local["costs"]["thin_turnover_jpy"] = 0
            data = {p: market(root, p, usd) for p in pairs}
            audit = {} if delay == 1 and key == "bitbank_btc" else None
            acc = Account.fresh(local, START)
            costs = {p: acc.fee(p) + acc.slip(p, None) for p in pairs}
            inputs = {
                p: plans(
                    data[p],
                    models,
                    delay,
                    audit,
                    costs[p] + local["backtest"]["spread_bps"] / 20000,
                    local["costs"]["short_interest_daily_bps"] / 10000,
                )
                for p in pairs
            }
            if delay == 1:
                result[key] = {
                    "refs": momentum.portfolio_window(data, costs, START, END)
                }
                if audit:
                    result["audit"] = summarize(audit)
            for factor in [1, 2] if delay == 1 else [1]:
                scenario = (
                    "delay" if delay == 2 else "double" if factor == 2 else "normal"
                )
                paths = {}
                stats = {}
                for name in ("dynamic", *RULES):
                    paths[name] = []
                    stats[name] = replay(
                        local,
                        data,
                        FIRST,
                        {p: inputs[p][name][0] for p in pairs},
                        "dynamic",
                        factor,
                        scales={p: inputs[p][name][1] for p in pairs},
                        record=paths[name],
                    )
                    i = (FOLDS[-2] - START) // D
                    stats[name]["late"] = momentum.metrics(
                        paths[name][i:], paths[name][i - 1]
                    )
                result[key][scenario] = stats
                if scenario == "normal":
                    result[key]["test"] = [reality(paths, b) for b in (14, 7, 28)]
                    result[key]["vs_dynamic"] = reality(paths, benchmark="dynamic")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("hist/ensemble"))
    print(json.dumps(study(parser.parse_args().cache), ensure_ascii=False, indent=2))
