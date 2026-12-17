"""利益確率と費用後リターン予測を比較。運用から独立した日足検証。"""

import argparse
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit

from cbot import momentum
from cbot.account import Account
from cbot.util import D, load_toml

from .allocation import regime, replay, signals
from .downtrend import PAIRS, load_prices, quote
from .meta import (
    END,
    FIRST,
    FOLDS,
    START,
    binary_model,
    market,
    outcome,
    tree_model,
    vector,
)
from .sizing import COLS, reality

HORIZON = 5
CAL = 180
REMOVED = tuple("drop_" + c for c in COLS)
CROSS = {
    "tb_old_meta": "meta",
    "tb_old_ev": "ev",
    "daily_tb_meta": "tb_meta",
    "daily_tb_ev": "tb_ev",
}
MAIN = ("dynamic", "meta", "ev", "raw", "cal", "tb_all", "tb_meta", "tb_ev")


def barrier(row, entry, side, age):
    """窓開けは始値。高安の順序不明なら損切りを先とする。"""
    o, h, l, c = row[:4]
    stop = entry * (1 - side * 0.05)
    take = entry * (1 + side * 0.05)
    if side * (o - stop) <= 0:
        return o, "gap_stop"
    if side * (o - take) >= 0:
        return o, "gap_take"
    loss = l <= stop if side == 1 else h >= stop
    gain = h >= take if side == 1 else l <= take
    if loss:
        return stop, "both_stop" if gain else "stop"
    if gain:
        return take, "take"
    if age >= HORIZON:
        return c, "time"
    return None, ""


def target(rows, j, side, fee, rate):
    entry = rows[j + 1][0]
    for age in range(1, HORIZON + 1):
        px, why = barrier(rows[j + age], entry, side, age)
        if px is not None:
            ratio = px / entry
            days = age - int(why.startswith("gap"))
            return (
                side * (ratio - 1)
                - fee * (1 + ratio)
                - (rate * days if side < 0 else 0)
            )
    raise ValueError("決済なし")


def samples(cfg, history, cutoff):
    acc = Account.fresh(cfg, cutoff)
    rate = cfg["costs"]["short_interest_daily_bps"] / 10000
    records = []
    for p in PAIRS:
        fee = acc.fee(p) + acc.slip(p, None) + (quote(1, 1e15, cfg)["ask"] - 1)
        rows = [r for r in history[p] if r[5] < cutoff]
        if len(rows) < FIRST + 735 or rows[-1][5] != cutoff - D:
            raise ValueError("履歴不足")
        c = [r[3] for r in rows]
        weights = momentum.ensemble_weights(c)
        for j in range(len(rows) - 735, len(rows) - 5):
            s = regime(c[j - 199 : j + 1])
            if s == -1 or (s == 1 and weights[j] > 0):
                records.append(
                    (
                        rows[j][5],
                        vector(rows, j, s, weights[j]),
                        outcome(rows, j, s, fee, rate),
                        target(rows, j, s, fee, rate),
                    )
                )
    return tuple(map(np.asarray, zip(*records, strict=True)))


def calibrate(logits, y):
    def loss(params):
        a, b = params
        z = a * logits + b
        return np.sum(np.logaddexp(0, z) - y * z) + 0.5 * a * a

    fit = minimize(
        loss, [1.0, 0.0], bounds=[(0, None), (None, None)], method="L-BFGS-B"
    )
    if not fit.success:
        raise ValueError(fit.message)
    return fit.x


def calibration_masks(dates, cutoff):
    start = cutoff - (CAL + HORIZON) * D
    # 最後の学習ラベルが補正期間の開始よりも前に確定。
    train = dates + HORIZON * D < start
    hold = (dates >= start) & (dates + HORIZON * D < cutoff)
    return train, hold


def fit(cfg, history, cutoff):
    dates, x, y, tb = samples(cfg, history, cutoff)
    train, hold = calibration_masks(dates, cutoff)
    raw = binary_model(x[train], y[train] > 0)
    a, b = calibrate(raw.predict(x[hold], raw_score=True, num_threads=1), y[hold] > 0)
    models = {
        "meta": binary_model(x, y > 0),
        "ev": tree_model(x, y, "regression"),
        "tb_meta": binary_model(x, tb > 0),
        "tb_ev": tree_model(x, tb, "regression"),
    }
    for i, n in enumerate(REMOVED):
        models[n] = binary_model(np.delete(x, i, axis=1), y > 0)

    def predict(values):
        z = raw.predict(values, raw_score=True, num_threads=1)
        scores = {"raw": expit(z), "cal": expit(a * z + b)}
        for k, model in models.items():
            v = np.delete(values, REMOVED.index(k), axis=1) if k in REMOVED else values
            scores[k] = model.predict(v, num_threads=1)
        return scores

    return predict


def plans(rows, models, delay):
    base = signals(rows, FIRST, delay)
    x = np.asarray(
        [vector(rows, i - delay, s, w) for i, (s, w) in enumerate(base, FIRST)]
    )
    scores = {n: [] for n in (*MAIN, *REMOVED) if n not in ("dynamic", "tb_all")}
    for lo, hi, predict in zip(FOLDS[:-1], FOLDS[1:], models, strict=True):
        values = predict(x[(lo - START) // D : (hi - START) // D])
        for n, column in scores.items():
            column.extend(values[n])
    orders = {"dynamic": base, "tb_all": base}
    for n, v in scores.items():
        orders[n] = [
            signal if (score > 0 if n.endswith("ev") else score >= 0.5) else (0, 0)
            for signal, score in zip(base, v, strict=True)
        ]
    orders.update({n: orders[source] for n, source in CROSS.items()})
    return orders, scores


def triple(cfg, data, orders, factor, *, exit_rule=None):
    """1銘柄1建玉。建てた後は決済まで再判定しない。"""
    acc = Account.fresh(cfg, START)
    rate = cfg["costs"]["short_interest_daily_bps"] * factor / 10000
    positions = {}
    cash = peak = 1.0
    exits = Counter()
    path = []
    halted = False
    limit = 1 - cfg["limits"]["halt_drawdown_pct"] / 100

    def nav(i, col):
        return cash + sum(
            q * s * (data[p][i][col] - entry)
            for p, (q, s, entry, _) in positions.items()
        )

    def close(p, px, why):
        nonlocal cash
        q, s, entry, _ = positions.pop(p)
        cash += q * (s * (px - entry) - px * fees[p])
        exits[why] += 1

    n = len(data[PAIRS[0]])
    for k, i in enumerate(range(FIRST, n)):
        equity = nav(i, 0)
        halted |= equity <= peak * limit
        fees = {}
        for p in PAIRS:
            prev = data[p][i - 1]
            turn = prev[3] * prev[4]
            fees[p] = factor * (
                acc.fee(p) + acc.slip(p, turn) + (quote(1, turn, cfg)["ask"] - 1)
            )
            px = data[p][i][0]
            if halted and p in positions:
                close(p, px, "halt")
            s, w = orders[p][k]
            if halted or p in positions or not s or (s == 1 and not w):
                continue
            if s == -1 and p not in cfg["universe"]["short_allowed"]:
                continue
            amount = equity * (0.3 * w if s == 1 else 0.1)
            positions[p] = (amount / px, s, px, i)
            cash -= amount * fees[p]
        for p, (q, s, entry, opened) in list(positions.items()):
            if exit_rule is None:
                px, why = barrier(data[p][i], entry, s, i - opened + 1)
            else:
                px, why = exit_rule(data[p], opened, i, s)
            if s < 0 and not why.startswith("gap"):
                cash -= q * entry * rate
            if px is not None:
                close(p, px, why)
        mark = nav(i, 3)
        peak = max(mark, peak)
        halted |= mark <= peak * limit
        if halted or i == n - 1:
            for p in list(positions):
                close(p, data[p][i][3], "halt" if halted else "end")
        path.append(nav(i, 3))
    return path, dict(exits)


def regimes(rows, paths):
    states = np.array([s for s, _ in signals(rows, FIRST, 1)])
    result = {}
    for key, state in (("up", 1), ("mixed", 0), ("down", -1)):
        mask = states == state
        result[key] = {"days": int(mask.sum())}
        for n in MAIN:
            v = np.asarray([1.0, *paths[n]])
            result[key][n] = round(float(np.mean((v[1:] / v[:-1] - 1)[mask]) * 1e4), 3)
    return result


def diagnostics(cfg, data, inputs):
    acc = Account.fresh(cfg, START)
    rate = cfg["costs"]["short_interest_daily_bps"] / 10000
    bins = []
    for p, rows in data.items():
        fee = acc.fee(p) + acc.slip(p, None) + (quote(1, 1e15, cfg)["ask"] - 1)
        orders, scores = inputs[p]
        for k, (s, w) in enumerate(orders["dynamic"]):
            j = FIRST + k - 1
            if j + 5 >= len(rows) or not s or (s > 0 and not w):
                continue
            y = outcome(rows, j, s, fee, rate)
            bins.append(
                [
                    s,
                    y,
                    target(rows, j, s, fee, rate),
                    *(scores[n][k] for n in ("raw", "cal", "meta", "ev", "tb_ev")),
                ]
            )
    result = {}
    for group, side in (("all", 0), ("long", 1), ("short", -1)):
        v = np.asarray([b for b in bins if not side or b[0] == side])
        metrics = {"n": len(v)}
        for i, n in enumerate(("raw", "cal", "meta"), 3):
            metrics[n] = round(float(np.mean((v[:, i] - (v[:, 1] > 0)) ** 2)), 5)
        for i, n, j in ((6, "ev", 1), (7, "tb_ev", 2)):
            metrics[n] = [
                round(float(np.mean(v[:, j][m]) * 100), 3) if m.any() else None
                for m in (v[:, i] > 0, v[:, i] <= 0)
            ]
        result[group] = metrics
    return result


def study(root):
    cfg = load_toml("config.toml")
    history = {p: load_prices(root, p) for p in PAIRS}
    results = {}
    for delay in (1, 2):
        models = [fit(cfg, history, t - (delay - 1) * D) for t in FOLDS[:-1]]
        for key in ("bitbank", "bitstamp"):
            local = deepcopy(cfg)
            if key == "bitstamp":
                local["costs"]["thin_turnover_jpy"] = 0
            data = {p: market(root, p, key == "bitstamp") for p in PAIRS}
            inputs = {p: plans(data[p], models, delay) for p in PAIRS}
            if delay == 1:
                acc = Account.fresh(local, START)
                costs = {p: acc.fee(p) + acc.slip(p, None) for p in PAIRS}
                results[key] = {
                    "refs": momentum.portfolio_window(data, costs, START, END),
                    "diagnostics": diagnostics(local, data, inputs),
                }
            result = results[key]
            for factor in [1, 2] if delay == 1 else [1]:
                name = "delay" if delay == 2 else "double" if factor == 2 else "normal"
                paths = {}
                stats = {}
                for n in (*MAIN, *REMOVED, *CROSS):
                    orders = {p: inputs[p][0][n] for p in PAIRS}
                    if n.startswith("tb_"):
                        path, exits = triple(local, data, orders, factor)
                        stats[n] = {**momentum.metrics(path), "exits": exits}
                    else:
                        path = []
                        stats[n] = replay(
                            local, data, FIRST, orders, "dynamic", factor, record=path
                        )
                    paths[n] = path
                    j = (FOLDS[-2] - START) // D
                    stats[n]["late"] = momentum.metrics(path[j:], path[j - 1])
                result[name] = stats
                if name == "normal":
                    result["regimes"] = regimes(data["btc_jpy"], paths)
                    result["test"] = reality(paths, candidates=tuple(paths))
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("hist/ensemble"))
    print(json.dumps(study(parser.parse_args().cache), ensure_ascii=False, indent=2))
