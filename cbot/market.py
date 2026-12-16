"""取得した値動きから、判断に使う指標をまとめる。"""

from __future__ import annotations

from statistics import fmean

from .util import D, H, iso_jst


def completed(bars: list, span: int, now_ms: int) -> list:
    """作りかけの足を除く。"""
    return [b for b in bars if b[5] + span <= now_ms]


def atr(daily: list, n: int = 20) -> float | None:
    if len(daily) < n + 1:
        return None
    trs = []
    for prev, bar in zip(daily[-n - 1:-1], daily[-n:]):
        trs.append(max(bar[1] - bar[2], abs(bar[1] - prev[3]), abs(bar[2] - prev[3])))
    return fmean(trs)


def indicators(ticker: dict, daily: list, hourly: list, depth: dict, cfg: dict) -> dict:
    """daily と hourly は完成した足だけを渡す。"""
    price = ticker["last"]
    out: dict = {
        "price": price, "bid": ticker["bid"], "ask": ticker["ask"],
        "spread_pct": round((ticker["ask"] - ticker["bid"]) / price * 100, 4) if price else None,
        "turnover_24h_jpy": round(price * ticker["vol"]),
    }
    d: dict = {}
    closes = [b[3] for b in daily]
    if len(daily) >= 21:
        d["atr20"] = atr(daily, 20)
        d["atr20_pct"] = round(d["atr20"] / closes[-1] * 100, 2)
        d["high20"] = max(b[1] for b in daily[-20:])
        d["low20"] = min(b[2] for b in daily[-20:])
        d["sma20"] = fmean(closes[-20:])
        d["close_prev"] = closes[-1]
        if len(daily) >= 8:
            d["ret_7d_pct"] = round((closes[-1] / closes[-8] - 1) * 100, 2)
        if len(daily) >= 31:
            d["ret_30d_pct"] = round((closes[-1] / closes[-31] - 1) * 100, 2)
    if len(daily) >= 55:
        d["high55"] = max(b[1] for b in daily[-55:])
        d["low55"] = min(b[2] for b in daily[-55:])
    if len(daily) >= 50:
        d["sma50"] = fmean(closes[-50:])
        up = closes[-1] > d["sma50"] and d.get("sma20", 0) > d["sma50"]
        down = closes[-1] < d["sma50"] and d.get("sma20", 0) < d["sma50"]
        d["trend"] = "上向き" if up else "下向き" if down else "はっきりしない"
    out["daily"] = d

    h: dict = {}
    if len(hourly) >= 30:
        last, prev = hourly[-1], hourly[-2]
        window = hourly[-169:-1]
        h["last_close"] = last[3]
        h["last_bar_start"] = iso_jst(last[5])
        h["vol_last"] = last[4]
        h["vol_avg"] = fmean(b[4] for b in window)
        h["vol_ratio"] = round(last[4] / h["vol_avg"], 2) if h["vol_avg"] else None
        moves = [abs(b[3] / a[3] - 1) for a, b in zip(window[:-1], window[1:]) if a[3]]
        h["typical_move_pct"] = round(fmean(moves) * 100, 3) if moves else None
        h["ret_1h_pct"] = round((last[3] / prev[3] - 1) * 100, 3)
        if len(hourly) >= 5:
            h["ret_4h_pct"] = round((last[3] / hourly[-5][3] - 1) * 100, 2)
        if len(hourly) >= 25:
            h["ret_24h_pct"] = round((last[3] / hourly[-25][3] - 1) * 100, 2)
            h["high_24h"] = max(b[1] for b in hourly[-24:])
            h["low_24h"] = min(b[2] for b in hourly[-24:])
            r = h["ret_24h_pct"]
            h["trend"] = "上向き" if r > 1.5 else "下向き" if r < -1.5 else "横ばい"
    out["hourly"] = h

    bids, asks = depth.get("bids", []), depth.get("asks", [])
    if bids and asks:
        mid = (bids[0][0] + asks[0][0]) / 2
        bq, aq = sum(q for _, q in bids[:20]), sum(q for _, q in asks[:20])
        out["book"] = {
            "bid_qty_top20": round(bq, 6), "ask_qty_top20": round(aq, 6),
            "bid_ask_ratio": round(bq / aq, 2) if aq else None,
            "bid_depth_1pct_jpy": round(sum(p * q for p, q in bids if p >= mid * 0.99)),
            "ask_depth_1pct_jpy": round(sum(p * q for p, q in asks if p <= mid * 1.01)),
        }
    thin = out["turnover_24h_jpy"] < cfg["costs"]["thin_turnover_jpy"]
    out["thin"] = thin
    return out


def build(fetched: dict, cfg: dict, now_ms: int) -> dict:
    """戻り値: {pair: {"ind": 指標, "daily": 完成した日足, "hourly": 完成した1時間足, "hourly_all": 作りかけを含む}}"""
    market = {}
    for pair in fetched["pairs"]:
        raw = fetched["raw"][pair]
        dc, hc = completed(raw["daily"], D, now_ms), completed(raw["hourly"], H, now_ms)
        market[pair] = {"ind": indicators(fetched["tickers"][pair], dc, hc, raw["depth"], cfg),
                        "daily": dc, "hourly": hc, "hourly_all": raw["hourly"]}
    return market
