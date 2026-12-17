"""BTC・ETH円のショート売り増し。005の資産曲線と照合する独立した日足研究。"""

import argparse
import json
from dataclasses import dataclass, field
from math import exp, isclose, log
from pathlib import Path
from random import Random

from cbot import momentum
from cbot.account import Account
from cbot.util import D, load_toml

from .allocation import replay, signals
from .downtrend import END, PAIRS, load_prices, ms, quote

FIRST = 460
# 初回の資産比率、追加の有無、段階的なストップ引下げの有無
RULES = {
    "base": (0.10, False, False),
    "stop": (0.10, False, True),
    "add": (0.10, True, False),
    "both": (0.10, True, True),
    "small": (0.05, True, True),
    "upfront": (0.15, False, False),
    "upfront_stop": (0.15, False, True),
}


@dataclass
class Leg:
    entry: float
    notional: float
    costs: float

    def mark(self, px):
        return self.notional * (1 - px / self.entry)


@dataclass
class Short:
    anchor: float
    stop: float
    legs: list[Leg] = field(default_factory=list)
    stage: int = 0
    opened: int = 0

    def gross(self, px):
        return sum(leg.notional * px / leg.entry for leg in self.legs)

    def mark(self, px):
        return sum(leg.mark(px) for leg in self.legs)

    def net(self, px, fee):
        return (
            self.mark(px) - sum(leg.costs for leg in self.legs) - self.gross(px) * fee
        )

    def advance(self, close, step, tighten):
        # 各水準は一度のみ。急落しても1日1段。売り増しの可否とは独立。
        if self.stage >= 2 or close > self.anchor * (1 - (self.stage + 1) * step):
            return False
        self.stage += 1
        if tighten:
            self.stop = min(self.stop, self.anchor * (1 - (self.stage - 1) * step))
        return True


def size(cfg, pos, px, fee, rate, turn, equity, brake, weight, room):
    # 独立した2銘柄に売り上限を半分ずつ配る。ストップ時の建玉全体の想定損失も制限。
    lim = cfg["limits"]
    dist = pos.stop / px - 1
    if not lim["min_stop_distance_pct"] <= 100 * dist <= lim["max_stop_distance_pct"]:
        return 0
    cap = min(lim["max_position_pct"], lim["max_short_total_pct"] / 2, 15) / 100
    risk = equity * lim["risk_pct_short"] / 100 * (0.5 if brake else 1)
    remaining = risk + min(
        0, pos.net(pos.stop, fee) - rate * sum(x.notional for x in pos.legs)
    )
    cost_at_stop = dist + fee * (2 + dist) + rate
    limit = min(
        weight * equity,
        turn * lim["max_turnover_share_pct"] / 100,
        cap * equity - pos.gross(px),
        room,
        remaining / cost_at_stop,
    )
    return limit if limit >= lim["min_notional_jpy"] else 0


def simulate(
    cfg,
    data,
    plan,
    name,
    *,
    first=FIRST,
    delay=1,
    step=0.05,
    factor=1,
    record=None,
    entry_scales=None,
):
    weight, add, tighten = RULES[name]
    if factor < 1 or step <= 0 or delay not in (1, 2) or first < delay:
        raise ValueError("費用・追加幅・判定ラグが不正")
    lim = cfg["limits"]
    acc = Account.fresh(cfg, data[PAIRS[0]][first][5])
    base = peak = cash = cfg["account"]["initial_cash"]
    rate = cfg["costs"]["short_interest_daily_bps"] * factor / 10000
    longs = dict.fromkeys(PAIRS, 0.0)
    shorts = {}
    path = []
    closed = []
    costs = 0.0
    halted = False
    trades = stops = skips = 0
    max_sell = 0.0
    clipped = 0

    def nav(prices):
        return (
            cash
            + sum(longs[p] * prices[p] for p in PAIRS)
            + sum(x.mark(prices[p]) for p, x in shorts.items())
        )

    def cover(p, price):
        nonlocal trades, cash, costs
        x = shorts.pop(p)
        fee = x.gross(price) * fees[p]
        cash += x.mark(price) - fee
        costs += fee
        trades += 1
        closed.append(
            [
                leg.mark(price) - leg.costs - leg.notional * price / leg.entry * fees[p]
                for leg in x.legs
            ]
        )

    for i in range(first, len(data[PAIRS[0]])):
        opens = {p: data[p][i][0] for p in PAIRS}
        closes = {p: data[p][i][3] for p in PAIRS}
        turns = {p: data[p][i - 1][3] * data[p][i - 1][4] for p in PAIRS}
        fees = {
            p: factor * (acc.fee(p) + acc.slip(p, v) + (quote(1, v, cfg)["ask"] - 1))
            for p, v in turns.items()
        }
        equity = nav(opens)
        halted |= equity <= peak * (1 - lim["halt_drawdown_pct"] / 100)
        brake = equity <= peak * (1 - lim["brake_drawdown_pct"] / 100)
        old = set(shorts)
        triggers = set()
        for p in PAIRS:
            state, w = plan[p][i - first]
            px = opens[p]
            if p in old:
                x = shorts[p]
                if i - delay >= x.opened and x.advance(
                    data[p][i - delay][3], step, tighten
                ):
                    triggers.add(p)
                gap = px >= x.stop
                if halted or state != -1 or gap:
                    cover(p, px)
                    stops += int(gap)
            target = 0.30 * w * equity if state == 1 and not halted else 0
            diff = target - longs[p] * px
            if abs(diff) > 0.015 * equity or (not target and longs[p]):
                fee = abs(diff) * fees[p]
                cash -= diff + fee
                costs += fee
                longs[p] = target / px
                trades += 1

        for p in PAIRS:
            state, _ = plan[p][i - first]
            if halted or state != -1 or p not in cfg["universe"]["short_allowed"]:
                continue
            px = opens[p]
            if p in old:
                if not add or p not in triggers or p not in shorts:
                    continue
                pos = shorts[p]
                if (
                    px > pos.anchor * (1 - step * pos.stage)
                    or px >= pos.legs[-1].entry
                    or pos.net(px, fees[p]) <= 0
                ):
                    skips += 1
                    continue
            else:
                pos = Short(px, px * 1.05, opened=i)
            gross = sum(longs[k] * opens[k] for k in PAIRS)
            sold = sum(x.gross(opens[k]) for k, x in shorts.items())
            room = min(
                equity * lim["max_gross_pct"] / 100 - gross - sold,
                equity * lim["max_short_total_pct"] / 100 - sold,
            )
            amount = size(
                cfg,
                pos,
                px,
                fees[p],
                rate,
                turns[p],
                equity,
                brake,
                0.025 if p in old else weight,
                room,
            )
            if p not in old and amount < weight * equity - 1e-6:
                clipped += 1
                if entry_scales is not None:
                    entry_scales[p][i - first] = amount / (weight * equity)
            if amount:
                fee = amount * fees[p]
                pos.legs.append(Leg(px, amount, fee))
                shorts[p] = pos
                cash -= fee
                costs += fee
                trades += 1
                max_sell = max(max_sell, (sold + amount) / equity)
            elif p in old:
                skips += 1
        if cash < 0:
            raise ValueError("現金不足")
        for p, pos in list(shorts.items()):
            for leg in pos.legs:
                charge = leg.notional * rate
                leg.costs += charge
                costs += charge
                cash -= charge
            if data[p][i][1] >= pos.stop:
                cover(p, pos.stop)
                stops += 1
        value = nav(closes)
        peak = max(value, peak)
        halted |= value <= peak * (1 - lim["halt_drawdown_pct"] / 100)
        if halted or i == len(data[PAIRS[0]]) - 1:
            for p in list(shorts):
                cover(p, closes[p])
            for p in PAIRS:
                if longs[p]:
                    fee = longs[p] * closes[p] * fees[p]
                    costs += fee
                    cash += longs[p] * closes[p] - fee
                    longs[p] = 0
                    trades += 1
        path.append(nav(closes))
    if record is not None:
        record.extend(x / base for x in path)
    legs = [v for trade in closed for v in trade[1:]]
    results = momentum.metrics(path, base)
    results.update(
        trades=trades,
        stops=stops,
        halted=halted,
        costs_yen=round(costs),
        shorts=len(closed),
        adds=len(legs),
        add_wins=sum(x > 0 for x in legs),
        skips=skips,
        clipped=clipped,
        max_sell_at_order_pct=round(100 * max_sell, 3),
        add_net_yen=round(sum(legs)),
        best_campaign_add_yen=round(max((sum(t[1:]) for t in closed), default=0)),
        short_net_yen=round(sum(map(sum, closed))),
    )
    return results


def paired(a, b, block=63, draws=5000):
    """同じ連続日を両条件から復元抽出。経路を再売買せず、資産比のばらつきを調べる。"""
    if not 0 < block <= len(a) or len(a) != len(b):
        raise ValueError("比較期間不正")
    log_ratio = [0.0] + [log(x / y) for x, y in zip(a, b, strict=True)]
    changes = [log_ratio[i + 1] - log_ratio[i] for i in range(len(a))]
    n = len(a)
    chunks = [sum(changes[i : i + block]) for i in range(n - block + 1)]
    # 期間の両端も等確率で引けるように循環させる。
    ring = changes + changes[:block]
    full, rest = divmod(n, block)
    blocks = [sum(ring[i : i + block]) for i in range(n)]
    tails = [sum(ring[i : i + rest]) for i in range(n)]
    rng = Random(20261218)
    samples = sorted(
        sum(rng.choices(blocks, k=full)) + rng.choice(tails) for _ in range(draws)
    )

    def pct(x):
        return round(100 * (exp(x) - 1), 2)

    return {
        "relative_pct": pct(log_ratio[-1]),
        "without_best_block_pct": pct(log_ratio[-1] - max(chunks)),
        "bootstrap_95_pct": [pct(samples[int(q * draws)]) for q in (0.025, 0.975)],
    }


def window(cfg, rows, start, end, mode):
    data = {p: [r for r in rows[p] if start - FIRST * D <= r[5] < end] for p in PAIRS}
    if any(v[FIRST][5] != start or v[-1][5] != end - D for v in data.values()):
        raise ValueError("日足の範囲不一致")
    delay = 2 if mode == "late" else 1
    factor = 2 if mode == "double" else 1
    step = {"early": 0.03, "wide": 0.07}.get(mode, 0.05)
    plan = {p: signals(data[p], FIRST, delay) for p in PAIRS}
    scales = {p: [1.0] * len(plan[p]) for p in PAIRS}
    acc = Account.fresh(cfg, start)
    costs = {p: acc.fee(p) + acc.slip(p, None) for p in PAIRS}
    out = momentum.portfolio_window(data, costs, start, end) if mode == "normal" else {}
    paths = {}
    for name in RULES:
        path = []
        out[name] = simulate(
            cfg,
            data,
            plan,
            name,
            delay=delay,
            step=step,
            factor=factor,
            record=path,
            entry_scales=scales if name == "base" else None,
        )
        paths[name] = path
        if name == "base":
            # 005は15%下落時の縮小を自動適用しない。新規売りの実際の比率を揃える。
            reference = []
            replay(
                cfg,
                data,
                FIRST,
                plan,
                "dynamic",
                factor,
                scales=scales,
                record=reference,
            )
            if not all(
                isclose(x, y, abs_tol=1e-9, rel_tol=0)
                for x, y in zip(path, reference, strict=True)
            ):
                raise ValueError("005と日次資産が不一致")
    if mode == "normal" and start == ms("2022-01-01") and end == END:
        out["paired"] = {
            key: paired(paths["both"], paths[key])
            for key in ("base", "stop", "upfront_stop")
        }
    return out


def study(cache):
    rows = {p: load_prices(cache, p) for p in PAIRS}
    cfg = load_toml("config.toml")
    out = {
        mode: window(cfg, rows, ms("2022-01-01"), END, mode)
        for mode in ("normal", "late", "double", "early", "wide")
    }
    out["before_2026"] = window(cfg, rows, ms("2022-01-01"), ms("2026-01-01"), "normal")
    out["2023-25"] = window(cfg, rows, ms("2023-01-01"), ms("2026-01-01"), "normal")
    for year in range(2022, 2027):
        out[str(year)] = window(
            cfg, rows, ms(f"{year}-01-01"), min(END, ms(f"{year + 1}-01-01")), "normal"
        )
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("hist/ensemble"))
    print(json.dumps(study(parser.parse_args().cache), ensure_ascii=False, indent=2))
