"""研究専用。python -m research.verification.allocation --cache hist/ensemble"""

import argparse
import json
from pathlib import Path
from statistics import fmean

from cbot import momentum
from cbot.account import Account
from cbot.util import D, load_toml

from .downtrend import END, PAIRS, load_prices, ms, quote, split_portfolio

# 上昇条件を要求するか、銘柄別買い枠・売り枠
RULES = {
    "fixed": (False, 0.25, 0.05),
    "gate": (True, 0.25, 0.05),
    "size": (False, 0.30, 0.10),
    "dynamic": (True, 0.30, 0.10),
    "no_short": (True, 0.30, 0.0),
}


def regime(history):
    if len(history) < 200:
        raise ValueError("履歴不足")
    now, past, avg = history[-1], history[-29], fmean(history[-200:])
    if now > max(past, avg):
        return 1
    if now < min(past, avg):
        return -1
    return 0


def signals(rows, first, delay):
    closes = [r[3] for r in rows]
    weights = momentum.ensemble_weights(closes)
    out = []
    for i in range(first, len(rows)):
        j = i - delay
        if j < 199 or weights[j] is None:
            raise ValueError("履歴不足")
        out.append((regime(closes[j - 199 : j + 1]), weights[j]))
    return out


def replay(
    cfg,
    data,
    first,
    decisions,
    rule,
    factor=1,
    *,
    scales=None,
    record=None,
    finalize=True,
    short_log=None,
):
    pairs = tuple(data)
    if len(pairs) != 2:
        raise ValueError("2銘柄が必要")
    gate, buy, sell = RULES[rule]
    acc = Account.fresh(cfg, data[pairs[0]][first][5])
    base = cash = peak = cfg["account"]["initial_cash"]
    rate = cfg["costs"]["short_interest_daily_bps"] * factor / 10000
    units = dict.fromkeys(pairs, 0.0)
    ledger = {}
    shorts = {}  # 売却代金は現金に入れず、差額だけ精算
    path = []
    trades = stops = flat = 0
    halted = False
    costs = 0.0

    def value(prices):
        return (
            cash
            + sum(units[p] * prices[p] for p in pairs)
            + sum(qty * (entry - prices[p]) for p, (qty, entry) in shorts.items())
        )

    def cover(p, price):
        nonlocal cash, trades, costs
        qty, entry = shorts.pop(p)
        fee = qty * price * friction[p]
        if short_log is not None:
            trade = ledger.pop(p)
            trade["net_yen"] += qty * (entry - price) - fee
            short_log.append(trade)
        cash += qty * (entry - price) - fee
        costs += fee
        trades += 1

    n = len(data[pairs[0]])
    for k, i in enumerate(range(first, n)):
        opens = {p: data[p][i][0] for p in pairs}
        closes = {p: data[p][i][3] for p in pairs}
        friction = {}
        for p in pairs:
            prev = data[p][i - 1]
            turn = prev[3] * prev[4]
            half = quote(1, turn, cfg)["ask"] - 1
            friction[p] = factor * (acc.fee(p) + acc.slip(p, turn) + half)
        equity = value(opens)
        halted |= equity <= peak * (1 - cfg["limits"]["halt_drawdown_pct"] / 100)
        existing = set(shorts)
        for p in pairs:
            state, weight = decisions[p][k]
            scale = scales[p][k] if scales is not None else 1.0
            px = opens[p]
            if p in shorts:
                gap = px >= shorts[p][1] * 1.05
                if gap or state != -1 or halted:
                    cover(p, px)
                    stops += int(gap)
            target = (
                0 if halted or (gate and state != 1) else buy * weight * equity * scale
            )
            diff = target - units[p] * px
            if abs(diff) > 0.05 * buy * equity or (not target and units[p]):
                fee = abs(diff) * friction[p]
                cash -= diff + fee
                costs += fee
                trades += 1
                units[p] = target / px
            if (
                sell
                and not halted
                and state == -1
                and p not in existing
                and p in cfg["universe"]["short_allowed"]
            ):
                shorts[p] = (sell * scale * equity / px, px)
                fee = sell * scale * equity * friction[p]
                if short_log is not None:
                    ledger[p] = {"pair": p, "days": 0, "net_yen": -fee}
                costs += fee
                cash -= fee
                trades += 1
        if cash < 0:
            raise ValueError("現金不足")
        flat += int(not shorts and not any(units.values()))
        for p, (qty, entry) in list(shorts.items()):
            interest = qty * entry * rate
            if short_log is not None:
                ledger[p]["days"] += 1
                ledger[p]["net_yen"] -= interest
            cash -= interest
            costs += interest
            if data[p][i][1] >= entry * 1.05:
                cover(p, entry * 1.05)
                stops += 1
        nav = value(closes)
        peak = max(peak, nav)
        halted |= nav <= peak * (1 - cfg["limits"]["halt_drawdown_pct"] / 100)
        if halted or (finalize and i == n - 1):
            for p in list(shorts):
                cover(p, closes[p])
            for p in pairs:
                if units[p]:
                    fee = units[p] * closes[p] * friction[p]
                    cash += units[p] * closes[p] - fee
                    costs += fee
                    units[p] = 0.0
                    trades += 1
        path.append(value(closes))
    if record is not None:
        record.extend(x / base for x in path)
    return dict(
        momentum.metrics(path, base),
        trades=trades,
        stops=stops,
        flat_days=flat,
        costs_yen=round(costs),
        halted=halted,
    )


def study(root):
    cfg = load_toml("config.toml")
    rows = {p: load_prices(root, p) for p in PAIRS}
    acc = Account.fresh(cfg, END)
    costs = {p: acc.fee(p) + acc.slip(p, None) for p in PAIRS}
    results = {}
    for year in [None, 2022, 2023, 2024, 2025, 2026]:
        start = ms(f"{year or 2025}-01-01")
        end = min(END, ms(f"{(year or 2026) + 1}-01-01"))
        first = 460
        data = {
            p: [r for r in rows[p] if start - first * D <= r[5] < end] for p in PAIRS
        }
        if any(r[first][5] != start or r[-1][5] != end - D for r in data.values()):
            raise ValueError("日足の期間不一致")
        refs = momentum.portfolio_window(data, costs, start, end)
        refs.update(split_portfolio(cfg, data, costs, start, end))
        results[year or "all"] = refs
        for suffix, delay, factor in [("", 1, 1), ("_double", 1, 2), ("_delay", 2, 1)]:
            decisions = {p: signals(data[p], first, delay) for p in PAIRS}
            for rule in RULES:
                refs[rule + suffix] = replay(cfg, data, first, decisions, rule, factor)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("hist/ensemble"))
    print(json.dumps(study(parser.parse_args().cache), ensure_ascii=False, indent=2))
