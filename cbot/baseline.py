"""比較用の口座。判断を挟まず、シグナルに機械的に従う。

Claude の判断が「シグナル通りに売買するだけ」より良いのか悪いのかを測るために置く。
"""

from __future__ import annotations

from .account import Account, Reject
from .util import D

ENTRY_TYPES = {"level_break", "volume_surge", "ma_cross"}


def step(account: Account, fired: list[dict], market: dict, tickers: dict, cfg: dict, now_ms: int) -> list[dict]:
    b, events = cfg["baseline"], []
    turnover = lambda p: tickers[p]["last"] * tickers[p]["vol"]
    for pair in list(account.positions):
        if pair in tickers and now_ms - account.positions[pair]["opened_ms"] >= b["max_hold_days"] * D:
            events.append(account.market_close(pair, tickers[pair], turnover(pair), now_ms, "保有期限"))
    for f in fired:
        if f["type"] not in ENTRY_TYPES or not f.get("direction"):
            continue
        pair, side = f["pair"], "long" if f["direction"] == "up" else "short"
        pos = account.positions.get(pair)
        if pos and pos["side"] != side:
            events.append(account.market_close(pair, tickers[pair], turnover(pair), now_ms, "逆向きのシグナル"))
            pos = None
        atr = market[pair]["ind"]["daily"].get("atr20")
        if pos or not atr or (side == "short" and not f.get("short_allowed")):
            continue
        t = tickers[pair]
        sign = 1 if side == "long" else -1
        ref = t["ask"] if side == "long" else t["bid"]
        stop, target = ref - sign * b["stop_atr"] * atr, ref + sign * b["target_atr"] * atr
        try:
            plan = account.plan_open(pair, side, stop, b["risk_pct"], t, turnover(pair),
                                     account.equity(tickers), tickers, target)
        except Reject:
            continue
        events.append(account.open(pair, side, plan, stop, target, now_ms, {"decision": "baseline:" + f["id"]}))
    return events
