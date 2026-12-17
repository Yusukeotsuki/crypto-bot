"""比較用の口座その2：「勢い」だけで機械的に売買する。

1日1回、日足が完成したあとに判定する。直近28日の騰落率が、過去1年の同じ騰落率の上位3分の1に入っていれば、
その日の枠（資金の5分の1）を買って5日間持つ。条件を満たさない分は現金で待つ。空売りはしない。
判断を挟まないので、過去データでの検証（reports/momentum.md）と同じルールをそのまま先へ延ばしたものになる。
"""

from __future__ import annotations

from . import momentum
from .util import iso_jst

LOOKBACK, WINDOW, TOP, HOLD, BAND = 28, 365, 1 / 3, 5, 0.05


def judge(bars: list) -> dict | None:
    """完成した日足から、きょうの判定を出す。日数が足りなければ None。"""
    closes = [b[3] for b in bars]
    on = momentum.momentum_on(closes, LOOKBACK, WINDOW, TOP)
    w = momentum.tranche_weights(on, HOLD)
    if not w or w[-1] is None:
        return None
    return {"weight": w[-1], "on": bool(on[-1]), "ret28_pct": round((closes[-1] / closes[-1 - LOOKBACK] - 1) * 100, 2),
            "day": iso_jst(bars[-1][5])[:10]}


def fresh(cfg: dict, pairs: list[str], tickers: dict, now_ms: int) -> dict:
    initial = float(cfg["account"]["initial_cash"])
    per = initial / len(pairs)
    return {"started_at": iso_jst(now_ms), "initial": initial, "last_bar": None, "signals": {}, "trades": [],
            "pairs": {p: {"cash": per, "units": 0.0, "start_cash": per, "start_price": tickers[p]["last"]} for p in pairs}}


def _costs(cfg: dict, pair: str) -> tuple[float, float]:
    c = cfg["costs"]
    return (c.get("taker_fee_bps_override", {}).get(pair, c["taker_fee_bps"]) / 10_000, c["slippage_bps"] / 10_000)


def step(state: dict, daily: dict, tickers: dict, cfg: dict, now_ms: int, last_bar: int,
         *, signals: dict | None = None) -> list[dict] | None:
    """日足が1本増えたら、判定して持ち高を合わせる。全銘柄の日足がそろっていなければ None を返して次回に回す。"""
    if any(not daily.get(p) or daily[p][-1][5] != last_bar or p not in tickers for p in state["pairs"]):
        return None
    events = []
    for pair, a in state["pairs"].items():
        sig = judge(daily[pair]) if signals is None else signals[pair]
        if sig is None:                                        # 日数不足の銘柄は現金のまま
            state["signals"][pair] = {"weight": None, "day": iso_jst(last_bar)[:10]}
            continue
        state["signals"][pair] = sig
        t, (fee, slip) = tickers[pair], _costs(cfg, pair)
        total = a["cash"] + a["units"] * t["last"]
        current = a["units"] * t["last"] / total if total > 0 else 0.0
        target = sig["weight"]
        if not (abs(target - current) > BAND or (target == 0 and a["units"] > 0)):
            continue
        diff = target * total - a["units"] * t["last"]
        if diff > 0:
            price = t["ask"] * (1 + slip)
            spend = min(diff, a["cash"] / (1 + fee))
            qty = spend / price
            a["units"] += qty
            a["cash"] -= spend * (1 + fee)
            side = "買い"
        else:
            price = t["bid"] * (1 - slip)
            qty = min(a["units"], -diff / t["last"])
            a["units"] -= qty
            a["cash"] += qty * price * (1 - fee)
            side = "売り"
        ev = {"time": iso_jst(now_ms), "pair": pair, "side": side, "qty": qty, "price": round(price, 6),
              "weight": target}
        events.append(ev)
        state["trades"].append(ev)
    state["trades"] = state["trades"][-200:]
    state["last_bar"] = last_bar
    return events


def view(state: dict, tickers: dict) -> dict:
    """資産と、銘柄ごとの「持ち続けた場合との差」。"""
    rows, equity = [], 0.0
    for pair, a in state["pairs"].items():
        t = tickers.get(pair)
        price = t["bid"] if t else a["start_price"]
        value = a["cash"] + a["units"] * price
        equity += value
        hold = a["start_cash"] * (t["last"] if t else a["start_price"]) / a["start_price"]
        sig = state["signals"].get(pair, {})
        rows.append({"pair": pair, "value": value, "holding_pct": a["units"] * price / value * 100 if value else 0.0,
                     "weight": sig.get("weight"), "ret28_pct": sig.get("ret28_pct"),
                     "vs_hold_pct": (value / hold - 1) * 100 if hold else None})
    return {"equity": equity, "return_pct": (equity / state["initial"] - 1) * 100, "rows": rows}
