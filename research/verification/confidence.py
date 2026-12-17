"""売買日を固定し、方向の一致度で初回の配分だけを変える研究。"""

import argparse
import json
from math import exp, isclose, log
from pathlib import Path
from random import Random
from statistics import fmean, median

from cbot import momentum
from cbot.account import Account
from cbot.util import D, load_toml

from .allocation import replay, signals
from .downtrend import END, PAIRS, load_prices, ms, quote
from .rolling import FIRST

START = ms("2022-01-01")
RULES = ("base", "flat", "long", "short", "both", "inverse")


def agreement(closes, other, j, side):
    """0〜1票、2票、3〜4票を低・中・高にまとめる。勝率ではない。"""
    if j < 90 or side not in (-1, 1):
        raise ValueError("履歴または向きが不正")
    changes = (
        closes[j] - closes[j - 7],
        closes[j] - closes[j - 90],
        closes[j] - fmean(closes[j - 49 : j + 1]),
        other[j] - other[j - 28],
    )
    votes = sum(side * x > 0 for x in changes)
    return -1 if votes < 2 else 1 if votes > 2 else 0


def weights(rule, level, constant=None):
    if rule == "matched" and constant is not None:
        if not (0 < constant[0] <= 1 and 0 < constant[1] <= 0.15):
            raise ValueError("固定倍率が範囲外")
        return constant
    if rule not in RULES or level not in (-1, 0, 1):
        raise ValueError("配分条件が不正")
    if rule == "inverse":
        level = -level
    buy = (
        1
        if rule in ("base", "short")
        else (0.75 if rule == "flat" else 0.75 + 0.25 * level)
    )
    sell = 0.10 if rule in ("base", "flat", "long") else 0.10 + 0.05 * level
    return buy, sell


def prepare(cfg, data, delay, factor, first=FIRST):
    if delay not in (1, 2) or factor < 1:
        raise ValueError("判断ラグ・費用が不正")
    decisions = {p: signals(data[p], first, delay) for p in PAIRS}
    closes = {p: [x[3] for x in data[p]] for p in PAIRS}
    acc = Account.fresh(cfg, data[PAIRS[0]][first][5])
    days = []
    for i in range(first, len(data[PAIRS[0]])):
        day = []
        for p, other in zip(PAIRS, reversed(PAIRS), strict=True):
            state, w = decisions[p][i - first]
            level = (
                agreement(closes[p], closes[other], i - delay, state) if state else 0
            )
            prev = data[p][i - 1]
            turn = prev[3] * prev[4]
            fee = factor * (
                acc.fee(p) + acc.slip(p, turn) + (quote(1, turn, cfg)["ask"] - 1)
            )
            o, h, _, c, _, ts = data[p][i]
            day.append((p, o, h, c, state, w, level, fee, turn, ts))
        days.append(day)
    return decisions, days


def simulate(cfg, days, rule, *, factor=1, schedule=None, constant=None):
    """baseで注文日を記録し、他案では買いのリバランス日を同じにする。"""
    if factor < 1 or (rule != "base" and schedule is None):
        raise ValueError("費用または基準の売買日が不正")
    lim = cfg["limits"]
    rate = cfg["costs"]["short_interest_daily_bps"] * factor / 10000
    peak = cash = base = cfg["account"]["initial_cash"]
    units = dict.fromkeys(PAIRS, 0.0)
    shorts = {}
    multiplier = {}
    book = {}
    log = []
    path = []
    orders = set()
    costs = long_sum = short_sum = 0.0
    stops = clipped = trades = 0
    halted = False

    sizes = {p: [1.0] * len(days) for p in PAIRS} if rule == "base" else None

    def close_short(p, px, fee):
        nonlocal cash, costs, trades
        q, entry = shorts.pop(p)
        cost = q * px * fee
        delta = q * (entry - px) - cost
        cash += delta
        costs += cost
        trades += 1
        item = book.pop(p)
        item["pnl"] += delta
        log.append(item)

    def value(day, index):
        return (
            cash
            + sum(units[r[0]] * r[index] for r in day)
            + sum(
                shorts[r[0]][0] * (shorts[r[0]][1] - r[index])
                for r in day
                if r[0] in shorts
            )
        )

    def buy_to(p, px, fee, target, level):
        nonlocal cash, costs, trades
        diff = target - units[p] * px
        cost = abs(diff) * fee
        if units[p] == 0:
            book[p] = {
                "pair": p,
                "side": "long",
                "level": level,
                "pnl": 0.0,
                "deployed": 0.0,
            }
        book[p]["deployed"] += max(diff, 0)
        book[p]["pnl"] -= diff + cost
        cash -= diff + cost
        costs += cost
        trades += 1
        units[p] = target / px
        if not target:
            log.append(book.pop(p))
            multiplier.pop(p)

    for ix, day in enumerate(days):
        equity = value(day, 1)
        halted |= equity <= peak * (1 - lim["halt_drawdown_pct"] / 100)
        brake = equity <= peak * (1 - lim["brake_drawdown_pct"] / 100)
        old = set(shorts)
        for p, o, h, c, s, w, level, fee, turn, ts in day:
            if p in shorts:
                gap = o >= 1.05 * shorts[p][1]
                if gap or s != -1 or halted:
                    close_short(p, o, fee)
                    stops += int(gap)
                    orders.add((ts, p, "cover"))
            normal = 0.30 * w * equity if s == 1 and not halted else 0.0
            key = (ts, p, "buy_adjust")
            move = (
                (
                    abs(normal - units[p] * o) > 0.015 * equity
                    or (not normal and units[p])
                )
                if schedule is None
                else key in schedule
            )
            if move:
                if not units[p]:
                    multiplier[p] = weights(rule, level, constant)[0]
                buy_to(p, o, fee, normal * multiplier[p], level)
                orders.add(key)
        for p, o, h, c, s, w, level, fee, turn, ts in day:
            if (
                halted
                or s != -1
                or p in old
                or p not in cfg["universe"]["short_allowed"]
            ):
                continue
            request = weights(rule, level, constant)[1] * equity
            current = sum(shorts[r[0]][0] * r[1] for r in day if r[0] in shorts)
            longs = sum(units[r[0]] * r[1] for r in day)
            budget = equity * lim["risk_pct_short"] / 100 * (0.5 if brake else 1)
            amount = min(
                request,
                budget / (0.05 + fee * 2.05 + rate),
                lim["max_short_total_pct"] * equity / 100 - current,
                lim["max_position_pct"] * equity / 100,
                lim["max_gross_pct"] * equity / 100 - current - longs,
                turn * lim["max_turnover_share_pct"] / 100,
            )
            if amount < lim["min_notional_jpy"]:
                raise ValueError("売りの注文額が不足")
            clipped += int(amount < request - 1e-6)
            if sizes is not None:
                sizes[p][ix] = amount / request
            shorts[p] = (amount / o, o)
            cost = amount * fee
            book[p] = {
                "pair": p,
                "side": "short",
                "level": level,
                "pnl": -cost,
                "deployed": amount,
            }
            cash -= cost
            costs += cost
            trades += 1
            orders.add((ts, p, "sell"))
        if cash < 0:
            raise ValueError("現金不足")
        # 始値での調整後の時価。日中に決済する建玉も含む。
        long_sum += sum(units[r[0]] * r[1] for r in day) / equity
        short_sum += sum(shorts[r[0]][0] * r[1] for r in day if r[0] in shorts) / equity
        for p, o, h, c, s, w, level, fee, turn, ts in day:
            if p in shorts:
                q, px = shorts[p]
                interest = q * px * rate
                book[p]["pnl"] -= interest
                cash -= interest
                costs += interest
                if h >= px * 1.05:
                    close_short(p, px * 1.05, fee)
                    stops += 1
                    orders.add((ts, p, "stop"))
        nav = value(day, 3)
        peak = max(peak, nav)
        halted |= nav <= peak * (1 - lim["halt_drawdown_pct"] / 100)
        if halted or ix == len(days) - 1:
            for p, o, h, c, s, w, level, fee, turn, ts in day:
                if p in shorts:
                    close_short(p, c, fee)
                    orders.add((ts, p, "final_cover"))
                if units[p]:
                    buy_to(p, c, fee, 0, level)
                    orders.add((ts, p, "final_sell"))
        path.append(value(day, 3) / base)
    if schedule is not None and orders != schedule:
        raise ValueError("売買日が一致しない")
    if not isclose(sum(x["pnl"] for x in log), cash - base, abs_tol=1e-5):
        raise ValueError("損益が一致しない")
    result = momentum.metrics(path)
    result.update(
        trades=trades,
        stops=stops,
        clipped=clipped,
        halted=halted,
        costs=round(costs),
        long_pct=long_sum * 100 / len(days),
        short_pct=short_sum * 100 / len(days),
    )
    return result, path, orders, log, sizes


def match(cfg, days, schedule, target, factor):
    # 事後の診断専用。平均保有額を買い・売り別に揃えた固定倍率を求める。
    values = [0.75, 0.10]
    for _ in range(20):
        res, path, _, _, _ = simulate(
            cfg, days, "matched", factor=factor, schedule=schedule, constant=values
        )
        keys = ("long_pct", "short_pct")
        if all(abs(res[k] - target[k]) < 0.001 for k in keys):
            return res, path, values
        for i, key in enumerate(keys):
            if res[key]:
                values[i] = min((1, 0.15)[i], values[i] * target[key] / res[key])
    raise ValueError("配分の一致基準を満たさない")


def diagnostic(log):
    out = {}
    for side in ("long", "short"):
        for level in (-1, 0, 1):
            items = [x for x in log if x["level"] == level and x["side"] == side]
            pnl = [x["pnl"] for x in items]
            pct = [100 * x["pnl"] / x["deployed"] for x in items]
            out[f"{side}_{level}"] = {
                "count": len(pnl),
                "mean_pct": round(fmean(pct), 2) if pct else None,
                "median_pct": round(median(pct), 2) if pct else None,
                "profit_factor": round(
                    sum(x for x in pnl if x > 0) / -sum(x for x in pnl if x < 0), 2
                )
                if any(x < 0 for x in pnl)
                else None,
                "wins": sum(x > 0 for x in pnl),
                "net_yen": round(sum(pnl)),
            }
    return out


def relative(paths, fixed, block=63, draws=5000):
    """固定配分に対する資産比。両案で同一の期間を抽出する。"""
    if not 0 < block <= len(paths):
        raise ValueError("ブロック長が不正")
    series = [0.0] + [log(x / y) for x, y in zip(paths, fixed, strict=True)]
    changes = [series[i + 1] - series[i] for i in range(len(paths))]
    n = len(changes)
    count, left = divmod(n, block)
    ring = changes + changes[:block]
    chunks = [sum(ring[i : i + block]) for i in range(n)]
    tails = [sum(ring[i : i + left]) for i in range(n)]
    rand = Random(20261218)
    vals = sorted(
        sum(rand.choices(chunks, k=count)) + rand.choice(tails) for _ in range(draws)
    )
    return [
        round(100 * (exp(v) - 1), 2)
        for v in (series[-1], vals[int(draws * 0.025)], vals[int(draws * 0.975)])
    ]


def window(cfg, raw, start, end, mode, previous=None, chain=None):
    data = {p: [r for r in raw[p] if start - FIRST * D <= r[5] < end] for p in PAIRS}
    if any(v[FIRST][5] != start or v[-1][5] != end - D for v in data.values()):
        raise ValueError("日足の期間が不一致")
    factor = 2 if mode == "double" else 1
    delay = 2 if mode == "late" else 1
    plan, days = prepare(cfg, data, delay, factor)
    acc = Account.fresh(cfg, start)
    fees = {p: acc.fee(p) + acc.slip(p, None) for p in PAIRS}
    out = momentum.portfolio_window(data, fees, start, end) if mode == "normal" else {}
    schedule = None
    paths = {}
    for rule in RULES:
        res, path, orders, log, sizes = simulate(
            cfg, days, rule, schedule=schedule, factor=factor
        )
        if rule == "base":
            schedule = orders
            out["levels"] = diagnostic(log)
            ref = []
            replay(cfg, data, FIRST, plan, "dynamic", factor, record=ref, scales=sizes)
            if not all(
                isclose(x, y, rel_tol=0, abs_tol=1e-9)
                for x, y in zip(path, ref, strict=True)
            ):
                raise ValueError("005と日次資産が不一致")
        out[rule] = res
        paths[rule] = path
    for name in ("long", "short", "both", "inverse"):
        res, control, values = match(cfg, days, schedule, out[name], factor)
        res["constant"] = values
        if mode == "normal" and start == START and end == END:
            res["relative_95"] = relative(paths[name], control)
        out[name + "_matched"] = res
    if previous is not None:
        # 1年前に確定した同じ条件の固定倍率を当年だけに適用。含み損益は年末に精算。
        for name in ("both", "inverse"):
            fixed = previous[name + "_matched"]["constant"]
            res, path, _, _, _ = simulate(
                cfg, days, "matched", factor=factor, schedule=schedule, constant=fixed
            )
            res["constant"] = fixed
            out[name + "_prior"] = res
            paths[name + "_prior"] = path
        if chain is not None:
            for k in chain:
                capital = chain[k][-1] if chain[k] else 1.0
                chain[k].extend(capital * x for x in paths[k])
    return out


def study(cache):
    cfg = load_toml("config.toml")
    data = {p: load_prices(cache, p) for p in PAIRS}
    out = {m: window(cfg, data, START, END, m) for m in ("normal", "late", "double")}
    chain = {k: [] for k in ("base", "both", "both_prior", "inverse", "inverse_prior")}
    for y in range(2022, 2027):
        out[str(y)] = window(
            cfg,
            data,
            ms(f"{y}-01-01"),
            min(ms(f"{y + 1}-01-01"), END),
            "normal",
            previous=out.get(str(y - 1)),
            chain=chain,
        )
    out["2023-26"] = {k: momentum.metrics(v) for k, v in chain.items()}
    for name in ("both", "inverse"):
        out["2023-26"][name]["relative_95"] = relative(
            chain[name], chain[name + "_prior"]
        )
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("hist/ensemble"))
    print(json.dumps(study(parser.parse_args().cache), ensure_ascii=False, indent=2))
