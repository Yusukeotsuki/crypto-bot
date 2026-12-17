"""日足の比較口座。28・56・90日の判断を均等に使い、注文は既存の模擬約定に任せる。"""

from __future__ import annotations

from math import isfinite

from . import momentum, momo
from .util import D, iso_jst

PERIODS = (28, 56, 90)
REQUIRED = max(PERIODS) + momo.WINDOW + momo.HOLD - 1


def judge(bars: list) -> dict | None:
    """完成した連続459本で判定。欠損を短い期間の判断で埋めない。"""
    recent = bars[-REQUIRED:]
    if len(recent) < REQUIRED:
        return None
    if any(b[5] != recent[0][5] + i * D or not isfinite(b[3]) or b[3] <= 0
           for i, b in enumerate(recent)):
        return None
    closes = [b[3] for b in recent]
    votes = {}
    for n in PERIODS:
        flags = momentum.momentum_on(closes, n, momo.WINDOW, momo.TOP)
        votes[str(n)] = sum(flags[-momo.HOLD:])
    return {"weight": sum(votes.values()) / (len(PERIODS) * momo.HOLD),
            "votes": votes, "day": iso_jst(recent[-1][5])[:10]}


def priced(pairs, tickers):
    for p in pairs:
        for key in ("last", "bid", "ask"):
            value = tickers.get(p, {}).get(key)
            if value is None or not isfinite(value) or value <= 0:
                return False
    return True


def advance(state, pairs, daily, tickers, cfg, now_ms, last_bar):
    """全銘柄が揃った日にだけ開始する。欠損時は状態を変えずに次の tick で再試行。"""
    if state is not None:
        pairs = list(state["pairs"])
        if state["last_bar"] >= last_bar:
            return state, []
    if not pairs or last_bar + D > now_ms or not priced(pairs, tickers):
        return state, []
    signals = {}
    for p in pairs:
        bars = daily.get(p)
        if not bars or bars[-1][5] != last_bar:
            return state, []
        sig = judge(bars)
        if sig is None:
            return state, []
        signals[p] = sig
    if state is None:
        state = momo.fresh(cfg, pairs, tickers, now_ms)
    events = momo.step(state, daily, tickers, cfg, now_ms, last_bar, signals=signals)
    return state, events
