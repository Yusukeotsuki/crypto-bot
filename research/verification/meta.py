"""BTC・ETHだけで学習した売買フィルターを他銘柄・別市場へ移す。"""

import argparse
import json
from copy import deepcopy
from math import isfinite
from pathlib import Path
from statistics import fmean

from cbot import momentum
from cbot.account import Account
from cbot.util import D, load_toml

from .allocation import regime, replay, signals
from .downtrend import PAIRS, load_prices, ms, quote
from .ensemble import cached
from .filters import END, START, features
from .rolling import FIRST, scale

FOLDS = (START, ms("2025-01-01"), ms("2026-01-01"), END)
ALT = ("xrp_jpy", "doge_jpy")
NAMES = ("dynamic", "volume", "vol", "combined", "loss", "meta", "half")


def market(root, pair, usd):
    coin = pair.split("_")[0]
    rows = []
    if usd:
        for since in (1617667200, 1704067200, 1790467200):
            url = f"https://www.bitstamp.net/api/v2/ohlc/{coin}usd/?step=86400&limit=1000&start={since}"
            raw = json.loads(cached(root / "cache" / f"{coin}-{since}.json", url))
            for r in raw["data"]["ohlc"]:
                vals = [float(r[k]) for k in ("open", "high", "low", "close", "volume")]
                rows.append([*vals, int(r["timestamp"]) * 1000])
    else:
        for y in range(2023, 2027):
            url = f"https://public.bitbank.cc/{pair}/candlestick/1day/{y}"
            raw = json.loads(cached(root / "cache" / f"{pair}-{y}.json", url))
            candles = (
                raw if isinstance(raw, list) else raw["data"]["candlestick"][0]["ohlcv"]
            )
            rows.extend([*map(float, r[:5]), int(r[5])] for r in candles)
    rows = [r for r in rows if START - FIRST * D <= r[5] < END]
    if [r[5] for r in rows] != list(range(START - FIRST * D, END, D)):
        raise ValueError(f"日足欠損 {pair}")
    for o, h, l, c, v, _ in rows:
        if (
            not all(isfinite(x) and x > 0 for x in (o, h, l, c, v))
            or not l <= min(o, c) <= max(o, c) <= h
        ):
            raise ValueError("日足異常")
    return rows


def vector(rows, j, side, w):
    return (
        *features(rows, j),
        side,
        w,
        rows[j][3] / fmean(r[3] for r in rows[j - 199 : j + 1]) - 1,
    )


def outcome(rows, j, side, fee, rate):
    """翌始値から5日間、売りは5%ストップ。各候補を単独で評価。"""
    entry = rows[j + 1][0]
    exit_px = rows[j + 5][3]
    days = 5
    if side == -1:
        for k in range(1, 6):
            o, h = rows[j + k][:2]
            if h >= entry * 1.05:
                exit_px = max(o, entry * 1.05)
                days = k - 1 if o >= entry * 1.05 else k
                break
    ratio = exit_px / entry
    return side * (ratio - 1) - fee * (1 + ratio) - (rate * days if side == -1 else 0)


def examples(rows, cutoff, fee, rate):
    # cutoff は学習に使える最初の未確定足の時刻。
    history = [r for r in rows if r[5] < cutoff]
    if len(history) < FIRST + 735 or history[-1][5] != cutoff - D:
        raise ValueError("学習履歴不足")
    c = [r[3] for r in history]
    w = momentum.ensemble_weights(c)
    for j in range(len(c) - 735, len(c) - 5):
        side = regime(c[j - 199 : j + 1])
        if side == -1 or (side == 1 and w[j] > 0):
            yield vector(history, j, side, w[j]), outcome(history, j, side, fee, rate)


def training_data(cfg, history, cutoff):
    import numpy as np

    a = Account.fresh(cfg, cutoff)
    rate = cfg["costs"]["short_interest_daily_bps"] / 10000
    samples = []
    for p in PAIRS:
        fee = a.fee(p) + a.slip(p, None) + quote(1, 1e15, cfg)["ask"] - 1
        samples.extend(examples(history[p], cutoff, fee, rate))
    return tuple(map(np.asarray, zip(*samples, strict=True)))


def tree_model(x, target, objective, *, leaves=7, rounds=40):
    import lightgbm as lgb

    ds = lgb.Dataset(x, label=target)
    return lgb.train(
        {
            "objective": objective,
            "num_threads": 1,
            "learning_rate": 0.05,
            "num_leaves": leaves,
            "min_data_in_leaf": 40,
            "seed": 42,
            "verbosity": -1,
            "deterministic": True,
            "force_col_wise": True,
        },
        ds,
        num_boost_round=rounds,
    )


def binary_model(x, target):
    return tree_model(x, target.astype(int), "binary")


def train(cfg, history, cutoff):
    import numpy as np

    x, y = training_data(cfg, history, cutoff)
    models = [binary_model(x, target) for target in (y <= -0.03, y > 0)]

    def predict(values):
        return [m.predict(np.asarray(values), num_threads=1) for m in models]

    return predict, float((y <= -0.03).mean()), len(y)


def plans(rows, delay, models):
    base = signals(rows, FIRST, delay)
    out = {k: [] for k in NAMES}
    scales = {k: [] for k in NAMES}
    x = [vector(rows, i - delay, s, w) for i, (s, w) in enumerate(base, FIRST)]
    for start, stop, (predict, threshold, _) in zip(
        FOLDS[:-1], FOLDS[1:], models, strict=True
    ):
        a, b = (start - START) // D, (stop - START) // D
        risk, profit = predict(x[a:b])
        for k in range(a, b):
            j = FIRST + k - delay
            s, w = base[k]
            reduce = x[k][0] > 0 and x[k][3] < 0
            vol = scale([r[3] for r in rows[j - 30 : j + 1]])
            for name in NAMES:
                weight = w / 2 if name in ("volume", "combined") and reduce else w
                action = (
                    (0, 0) if name == "meta" and profit[k - a] < 0.5 else (s, weight)
                )
                out[name].append(action)
                mult = vol if name in ("vol", "combined") else 1.0
                scales[name].append(
                    0.5
                    if name == "half" or (name == "loss" and risk[k - a] > threshold)
                    else mult
                )
    return out, scales


def diagnostics(cfg, data, inputs):
    """手仕舞いまで追える5日候補だけを事後集計。ポートフォリオ取引とは別。"""
    groups = {k: [] for k in ("accepted", "rejected", "high_risk", "low_risk")}
    acc = Account.fresh(cfg, START)
    for p, rows in data.items():
        actions, scales = inputs[p]
        fee = acc.fee(p) + acc.slip(p, None) + (quote(1, 1e15, cfg)["ask"] - 1)
        for k in range(len(rows) - FIRST - 4):
            s, w = actions["dynamic"][k]
            if s == 0 or (s == 1 and not w):
                continue
            ret = outcome(
                rows,
                FIRST + k - 1,
                s,
                fee,
                cfg["costs"]["short_interest_daily_bps"] / 10000,
            )
            groups["accepted" if actions["meta"][k][0] else "rejected"].append(ret)
            groups["high_risk" if scales["loss"][k] < 1 else "low_risk"].append(ret)
    return {
        k: {
            "n": len(v),
            "profitable": sum(x > 0 for x in v),
            "severe": sum(x <= -0.03 for x in v),
        }
        for k, v in groups.items()
    }


def study(root):
    cfg = load_toml("config.toml")
    history = {p: load_prices(root, p) for p in PAIRS}
    results = {}
    for delay in (1, 2):
        models = [train(cfg, history, t - (delay - 1) * D) for t in FOLDS[:-1]]
        results[f"training_{delay}"] = [(n, r) for _, r, n in models]
        for usd in (False, True):
            local = deepcopy(cfg)
            if usd:
                # 比較用に通常時の費用率を固定。ドルの売買代金を円の閾値と比較しない。
                local["costs"]["thin_turnover_jpy"] = 0
            for pairs in (PAIRS, ALT):
                key = ("bitstamp" if usd else "bitbank") + "_" + pairs[0][:3]
                data = {p: market(root, p, usd) for p in pairs}
                inputs = {p: plans(data[p], delay, models) for p in pairs}
                if delay == 1:
                    acc = Account.fresh(local, START)
                    costs = {p: acc.fee(p) + acc.slip(p, None) for p in pairs}
                    results[key] = {
                        "refs": momentum.portfolio_window(data, costs, START, END),
                        "diagnostics": diagnostics(local, data, inputs),
                    }
                for factor in [1, 2] if delay == 1 else [1]:
                    label = (
                        "delay" if delay == 2 else "double" if factor == 2 else "normal"
                    )
                    stats = {}
                    for name in NAMES:
                        path = []
                        stats[name] = replay(
                            local,
                            data,
                            FIRST,
                            {p: inputs[p][0][name] for p in pairs},
                            "dynamic",
                            factor,
                            scales={p: inputs[p][1][name] for p in pairs},
                            record=path,
                        )
                        i = (FOLDS[-2] - START) // D
                        stats[name]["late"] = momentum.metrics(path[i:], path[i - 1])
                    results[key][label] = stats
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("hist/ensemble"))
    print(json.dumps(study(parser.parse_args().cache), ensure_ascii=False, indent=2))
