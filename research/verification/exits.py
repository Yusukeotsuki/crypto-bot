"""決済・保有期限・軽量化・外部市場を独立に比較する。研究専用。"""

import argparse
import csv
import hashlib
import json
from bisect import bisect_right
from copy import deepcopy
from functools import partial
from itertools import pairwise, product
from math import isfinite
from pathlib import Path
from statistics import fmean

import numpy as np

from cbot import momentum
from cbot.account import Account
from cbot.util import D, load_toml

from .allocation import replay, signals
from .downtrend import PAIRS, load_prices
from .ensemble import cached, ms
from .expectancy import samples, triple
from .meta import END, FIRST, FOLDS, START, market, tree_model, vector
from .sizing import reality

DAYS = (1, 3, 5, 10, 20)
MODES = ("fixed", "trail", "atr", "atr_trail")
SERIES = {"NASDAQCOM": 2, "DTWEXBGS": 10, "DGS10": 3}
BASE = tuple(range(7))
SLIM = (0, 3, 6)
COLUMNS = {
    "meta": BASE,
    "three": SLIM,
    "tiny": SLIM,
    "small": BASE,
    "nasdaq": (*BASE, 7),
    "dollar": (*BASE, 8),
    "yield10": (*BASE, 9),
    "macro": tuple(range(10)),
}


def load_external(root):
    out = {}
    for code in SERIES:
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={code}"
        raw = cached(root / "macro" / f"{code}.csv", url)
        series = {}
        for r in csv.DictReader(raw.decode("utf-8-sig").splitlines()):
            if r[code] in ("", "."):
                continue
            t = ms(r["observation_date"])
            v = float(r[code])
            if t in series or not isfinite(v) or (v <= 0 and code != "DGS10"):
                raise ValueError(f"{code} 価格異常")
            series[t] = v
        out[code] = (sorted(series), series)
    return out


def external(data, day):
    """day は確定足の日付。翌UTC日開始時に使う情報を保守的に遅延させる。"""
    values = []
    for code, lag in SERIES.items():
        times, series = data[code]
        cutoff = day + (1 - lag) * D
        i = bisect_right(times, cutoff) - 1
        if i < 5 or cutoff - times[i] > 5 * D or times[i] - times[i - 5] > 14 * D:
            raise ValueError(f"{code} データ不足 {day}")
        a, b = series[times[i - 5]], series[times[i]]
        values.append(b - a if code == "DGS10" else b / a - 1)
    return values


def atr(rows, opened):
    if opened < 15:
        raise ValueError("ATR履歴不足")
    return fmean(
        max(rows[j][1], rows[j - 1][3]) - min(rows[j][2], rows[j - 1][3])
        for j in range(opened - 14, opened)
    )


def exit_price(rows, opened, i, side, *, mode, horizon):
    if mode not in MODES or horizon not in DAYS or side not in (-1, 1):
        raise ValueError("決済条件不正")
    entry = rows[opened][0]
    width = 2 * atr(rows, opened) if mode.startswith("atr") else 0.05 * entry
    if width <= 0:
        raise ValueError("ストップ幅不正")
    anchor = entry
    if mode.endswith("trail") and i > opened:
        # 当日の高値・安値による更新は翌日から。
        past = rows[opened:i]
        anchor = max(r[1] for r in past) if side == 1 else min(r[2] for r in past)
    stop = anchor - side * width
    o, h, l, c = rows[i][:4]
    if (o - stop) * side <= 0:
        return o, "gap_stop"
    hit = l <= stop if side == 1 else h >= stop
    if hit:
        return stop, "stop"
    if i - opened + 1 >= horizon:
        return c, "time"
    return None, ""


def train(cfg, history, cutoff, fred):
    dates, x, y, _ = samples(cfg, history, cutoff)
    x = np.column_stack((x, [external(fred, t) for t in dates]))
    models = {}
    for name, cols in COLUMNS.items():
        params = {"leaves": 4, "rounds": 20} if name in ("tiny", "small") else {}
        models[name] = tree_model(x[:, cols], (y > 0).astype(int), "binary", **params)
    return models


def plans(rows, delay, folds, fred):
    base = signals(rows, FIRST, delay)
    x = np.array(
        [
            (*vector(rows, i - delay, s, w), *external(fred, rows[i - delay][5]))
            for i, (s, w) in enumerate(base, FIRST)
        ]
    )
    out = {"dynamic": base, **{n: [] for n in COLUMNS}}
    for lo, hi, models in zip(FOLDS[:-1], FOLDS[1:], folds, strict=True):
        part = slice((lo - START) // D, (hi - START) // D)
        for n, cols in COLUMNS.items():
            probs = models[n].predict(x[part, cols], num_threads=1)
            out[n].extend(
                sig if p >= 0.5 else (0, 0)
                for sig, p in zip(base[part], probs, strict=True)
            )
    return out


def held(cfg, data, orders, mode, days, factor=1):
    rule = partial(exit_price, mode=mode, horizon=days)
    return triple(cfg, data, orders, factor, exit_rule=rule)


def select(cfg, data, orders):
    """2025年末で全決済して選択し、2026年は全案を現金から開始。"""
    split = (FOLDS[-2] - START) // D
    train_data = {p: r[: FIRST + split] for p, r in data.items()}
    test_data = {p: r[split:] for p, r in data.items()}
    test_orders = {p: r[split:] for p, r in orders.items()}
    result = {}
    for mode in MODES:
        scores = {}
        for days in DAYS:
            path, _ = held(cfg, train_data, orders, mode, days)
            scores[days] = momentum.metrics(path)["sharpe"]
        choice = max(
            DAYS, key=lambda d: scores[d] if scores[d] is not None else -np.inf
        )
        path, _ = held(cfg, test_data, test_orders, mode, choice)
        result[mode] = {
            "days": choice,
            "training": scores,
            "test": momentum.metrics(path),
        }
    path = []
    replay(cfg, test_data, FIRST, test_orders, "dynamic", record=path)
    result["meta"] = momentum.metrics(path)
    return result


def stability(path):
    """年ごとの連結口座リターンと上位5日の寄与を除いたストレス比較。"""
    values = np.asarray([1.0, *path])
    daily = values[1:] / values[:-1]
    if len(daily) <= 5:
        raise ValueError("期間不足")
    by_year = [
        round(float(values[(b - START) // D] / values[(a - START) // D] - 1) * 100, 2)
        for a, b in pairwise(FOLDS)
    ]
    return {
        "years": by_year,
        "without_best_5": round(float(np.prod(np.sort(daily)[:-5]) - 1) * 100, 2),
    }


def study(root):
    cfg = load_toml("config.toml")
    history = {p: load_prices(root, p) for p in PAIRS}
    fred = load_external(root)
    out = {
        "hash": {
            code: hashlib.sha256(
                json.dumps(
                    [(d, s[d]) for d in ts if ms("2022-01-01") <= d < END]
                ).encode()
            ).hexdigest()
            for code, (ts, s) in fred.items()
        }
    }
    for delay in (1, 2):
        folds = [train(cfg, history, t - (delay - 1) * D, fred) for t in FOLDS[:-1]]
        if delay == 1:
            out["bytes"] = {
                n: [len(f[n].model_to_string().encode()) for f in folds]
                for n in COLUMNS
            }
        for key in ("bitbank", "bitstamp"):
            local = deepcopy(cfg)
            if key == "bitstamp":
                local["costs"]["thin_turnover_jpy"] = 0
            data = {p: market(root, p, key == "bitstamp") for p in PAIRS}
            inputs = {p: plans(data[p], delay, folds, fred) for p in PAIRS}
            orders = {p: inputs[p]["meta"] for p in PAIRS}
            if delay == 1:
                acc = Account.fresh(local, START)
                costs = {p: acc.fee(p) + acc.slip(p, None) for p in PAIRS}
                out[key] = {
                    "refs": momentum.portfolio_window(data, costs, START, END),
                    "selection": select(local, data, orders),
                }
            for factor in [1, 2] if delay == 1 else [1]:
                label = "delay" if delay == 2 else "double" if factor == 2 else "normal"
                paths = {}
                stats = {}
                for name in ("dynamic", *COLUMNS):
                    paths[name] = []
                    stats[name] = replay(
                        local,
                        data,
                        FIRST,
                        {p: inputs[p][name] for p in PAIRS},
                        "dynamic",
                        factor,
                        record=paths[name],
                    )
                paths["take5"], counts = triple(local, data, orders, factor)
                stats["take5"] = {**momentum.metrics(paths["take5"]), "exits": counts}
                for mode, days in product(MODES, DAYS):
                    name = f"{mode}_{days}"
                    paths[name], counts = held(local, data, orders, mode, days, factor)
                    stats[name] = {**momentum.metrics(paths[name]), "exits": counts}
                j = (FOLDS[-2] - START) // D
                for name, path in paths.items():
                    stats[name]["late"] = momentum.metrics(path[j:], path[j - 1])
                out[key][label] = stats
                if label == "normal":
                    out[key]["stability"] = {
                        n: stability(paths[n]) for n in ("meta", "small")
                    }
                    out[key]["test"] = reality(paths, candidates=tuple(paths))
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("hist/ensemble"))
    print(json.dumps(study(parser.parse_args().cache), ensure_ascii=False, indent=2))
