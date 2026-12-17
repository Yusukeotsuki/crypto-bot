"""BTC・ETHの下落局面だけを対象にする模擬売買。tick、運用口座、発注には接続しない。
python -m research.verification.downtrend [--cache hist/ensemble]
"""

from __future__ import annotations

import argparse
import json
from copy import deepcopy
from math import isfinite
from pathlib import Path
from statistics import fmean

from cbot import momentum
from cbot.account import Account, Reject
from cbot.util import D, load_toml

from .ensemble import cached, ms

PAIRS = ("btc_jpy", "eth_jpy")
END = ms("2026-12-17")


def bearish(completed):
    """確定終値だけで判定。等値では建てない。"""
    if len(completed) < 200:
        raise ValueError("終値が200日分必要")
    return completed[-1] < completed[-29] and completed[-1] < fmean(completed[-200:])


def load_prices(root, pair):
    rows = []
    for y in range(2020, 2027):
        url = f"https://public.bitbank.cc/{pair}/candlestick/1day/{y}"
        raw = json.loads(cached(root / "cache" / f"{pair}-{y}.json", url))
        candles = (
            raw if isinstance(raw, list) else raw["data"]["candlestick"][0]["ohlcv"]
        )
        for o, h, l, c, v, t in candles:
            if int(t) < END:
                rows.append([float(o), float(h), float(l), float(c), float(v), int(t)])
    if not rows or rows[-1][5] != END - D:
        raise ValueError("終端の日足がない")
    for i, (o, h, l, c, v, t) in enumerate(rows):
        if (
            t % D
            or (i and t != rows[i - 1][5] + D)
            or not all(isfinite(x) and x > 0 for x in (o, h, l, c, v))
            or not l <= min(o, c) <= max(o, c) <= h
        ):
            raise ValueError(f"{pair} {t}: 日足の欠損または異常")
    return rows


def quote(px, turn, cfg):
    thin = turn < cfg["costs"]["thin_turnover_jpy"]
    half = cfg["backtest"]["spread_bps_thin" if thin else "spread_bps"] / 20000
    return {"bid": px * (1 - half), "ask": px * (1 + half), "last": px}


def simulate(cfg, series, start, end, delay=1):
    if delay not in (1, 2) or end - start < 2 * D:
        raise ValueError("約定ラグまたは期間が不正")
    a = Account.fresh(cfg, start)
    last = {p: {r[5]: i for i, r in enumerate(bars)} for p, bars in series.items()}
    path = []
    interest = 0.0
    rejects = 0
    daily_rate = cfg["costs"]["short_interest_daily_bps"] / 10000

    def accrued(now):
        return sum(
            pos["entry"] * pos["qty"] * daily_rate * ((now - pos["opened_ms"]) / D)
            for pos in a.positions.values()
        )

    def close(p, price, now, why):
        nonlocal interest
        pos = a.positions[p]
        interest += (
            pos["qty"] * pos["entry"] * daily_rate * ((now - pos["opened_ms"]) / D)
        )
        a.close(p, price * (1 + a.slip(p, turn[p])), now, why)

    for t in range(start, end, D):
        active, turn, bar, tickers = {}, {}, {}, {}
        for p, rows in series.items():
            i = last[p][t]
            j = i - delay + 1
            if j < 200:
                raise ValueError("履歴不足")
            active[p] = bearish([b[3] for b in rows[j - 200 : j]])
            turn[p] = rows[i - 1][3] * rows[i - 1][4]
            bar[p] = rows[i]
            tickers[p] = quote(rows[i][0], turn[p], cfg)

        # 窓開けは始値の売り気配（買い戻す際の ask）で処理。同じ始値で再度建てない。
        existing = set(a.positions)
        for p in list(a.positions):
            hit = tickers[p]["ask"] >= a.positions[p]["stop"]
            if hit or not active[p]:
                close(p, tickers[p]["ask"], t, "窓開け損切り" if hit else "条件解除")

        def guard(quotes, now):
            eq = a.equity(quotes) - accrued(now)
            if a.drawdown_pct(eq) >= cfg["limits"]["halt_drawdown_pct"]:
                for p in list(a.positions):
                    close(p, quotes[p]["ask"], now, "口座停止")
                a.s["halted"] = True

        guard(tickers, t)
        for p in series:
            if a.halted or p in existing or not active[p]:
                continue
            equity = a.equity(tickers) - accrued(t)
            stop = tickers[p]["bid"] * (1 - a.slip(p, turn[p])) * 1.05
            try:
                plan = a.plan_open(
                    p,
                    "short",
                    stop,
                    0.5,
                    tickers[p],
                    turn[p],
                    equity,
                    tickers,
                    notional_cap=0.1 * equity,
                )
            except Reject:
                rejects += 1
                continue
            a.open(p, "short", plan, stop, None, t, {"decision": "downtrend"})

        # 全銘柄の新規判定後に当日高値を確認。日中の損切りも保守的に1日分課金。
        marks = {p: quote(b[3], turn[p], cfg) for p, b in bar.items()}
        for p in list(a.positions):
            stop = a.positions[p]["stop"]
            if quote(bar[p][1], turn[p], cfg)["ask"] >= stop:
                close(p, stop, t + D, "損切り")
            elif t + D == end:
                close(p, marks[p]["ask"], end, "期間末")
        guard(marks, t + D)
        path.append(a.equity(marks) - accrued(t + D))

    trades = a.s["trades"]
    return path, {
        **momentum.metrics(path, cfg["account"]["initial_cash"]),
        "pnl_yen": round(path[-1] - a.s["start_equity"]),
        "trades": len(trades),
        "stops": sum("損切り" in tr["why"] for tr in trades),
        "worst_trade_yen": min((tr["pnl"] for tr in trades), default=None),
        "interest_yen": round(interest),
        "fees_yen": round(a.s["fees_paid"]),
        "rejected": rejects,
        "halted": a.halted,
    }


def split_portfolio(cfg, selected, costs, start, end):
    """当初50%は3期間均等。残り50%を現金または独立したショート口座へ。"""
    half = deepcopy(cfg)
    half["account"]["initial_cash"] /= 2
    amount = half["account"]["initial_cash"]
    short, _ = simulate(half, selected, start, end)
    legs = []
    for pair, rows in selected.items():
        weights = momentum.ensemble_weights([r[3] for r in rows])
        first = next(i for i, r in enumerate(rows) if r[5] == start)
        legs.append(momentum.simulate(rows, weights, costs[pair], first)["equity"])
    long = [fmean(t) for t in zip(*legs, strict=True)]
    return {
        "blend_cash": momentum.metrics([(x + 1) / 2 for x in long]),
        "blend_short": momentum.metrics(
            [(x + y / amount) / 2 for x, y in zip(long, short, strict=True)]
        ),
    }


def study(root):
    cfg = load_toml("config.toml")
    data = {p: load_prices(root, p) for p in PAIRS}
    stress = deepcopy(cfg)
    for k in (
        "taker_fee_bps",
        "slippage_bps",
        "slippage_bps_thin",
        "short_interest_daily_bps",
    ):
        stress["costs"][k] *= 2
    for p in stress["costs"]["taker_fee_bps_override"]:
        stress["costs"]["taker_fee_bps_override"][p] *= 2
    for k in stress["backtest"]:
        if k.startswith("spread_bps"):
            stress["backtest"][k] *= 2
    out = {}
    for label, start, end in [
        ("all", ms("2025-01-01"), END),
        ("2025", ms("2025-01-01"), ms("2026-01-01")),
        ("2026", ms("2026-01-01"), END),
        ("prior_hypothetical", ms("2022-01-01"), ms("2025-01-01")),
    ]:
        selected = {
            p: [r for r in rows if start - 459 * D <= r[5] < end]
            for p, rows in data.items()
        }
        acc = Account.fresh(cfg, start)
        costs = {p: acc.fee(p) + acc.slip(p, None) for p in PAIRS}
        refs = momentum.portfolio_window(selected, costs, start, end)
        if not refs:
            raise ValueError("比較口座の履歴不足")
        out[label] = {
            **refs,
            **split_portfolio(cfg, selected, costs, start, end),
            "BTC": momentum.portfolio_window(
                {"btc_jpy": selected["btc_jpy"]}, costs, start, end
            )["持ち続ける"],
            "short": simulate(cfg, selected, start, end)[1],
            "double": simulate(stress, selected, start, end)[1],
            "delay": simulate(cfg, selected, start, end, 2)[1],
        }
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("hist/ensemble"))
    print(json.dumps(study(parser.parse_args().cache), ensure_ascii=False, indent=2))
