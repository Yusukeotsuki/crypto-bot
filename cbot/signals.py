"""シグナルの機械的な判定。条件は signals.toml に書く。ここにあるのは計算方法（type）だけ。

新しい type を足すときは、(定義, 銘柄, 市場データ, 口座) を受け取って
None か {"direction": "up"/"down"/None, "facts": {...}, "key_extra": ""} を返す関数を書き、TYPES に登録する。
"""

from __future__ import annotations

from math import isfinite
from statistics import fmean

from .util import D, H, iso_jst


MOM_LOOKBACK, MOM_WINDOW = 28, 365
MOM_BARS = MOM_LOOKBACK + MOM_WINDOW + 1


def momentum_rank(daily: list, day: int) -> dict | None:
    """日足が確定した UTC 0時に判定。5枠の比較専用で、Claude の起動条件には含めない。"""
    bars = daily[-MOM_BARS:]
    if len(bars) != MOM_BARS:
        return None
    if any(b[5] != day - (MOM_BARS - i) * D or not isfinite(b[3]) or b[3] <= 0
           for i, b in enumerate(bars)):
        return None
    returns = [b[3] / a[3] - 1 for a, b in zip(bars, bars[MOM_LOOKBACK:])]
    # 当日分を母集団に含めず、同率は「上回った」に数えない。
    below = sum(r < returns[-1] for r in returns[:-1])
    return {"long": 3 * below >= 2 * MOM_WINDOW, "below": below,
            "return_pct": round(100 * returns[-1], 4)}


def level_break(c, pair, m, account):
    n, side = int(c.get("lookback_days", 20)), c.get("side", "high")
    daily, hourly = m["daily"], m["hourly"]
    if len(daily) < n or len(hourly) < 2:
        return None
    last, prev = hourly[-1][3], hourly[-2][3]
    if side == "high":
        level = max(b[1] for b in daily[-n:])
        hit, direction = prev <= level < last, "up"
    else:
        level = min(b[2] for b in daily[-n:])
        hit, direction = prev >= level > last, "down"
    if not hit:
        return None
    return {"direction": direction,
            "facts": {"基準の日数": n, "基準の値": level, "1時間足の終値": last,
                      "超えた幅_pct": round((last / level - 1) * 100, 2)}}


def volume_surge(c, pair, m, account):
    hourly = m["hourly"]
    need = int(c.get("avg_days", 7)) * 24
    if len(hourly) < min(need, 48) + 2:
        return None
    window, last, prev = hourly[-need - 1:-1], hourly[-1], hourly[-2]
    vol_avg = fmean(b[4] for b in window)
    moves = [abs(b[3] / a[3] - 1) for a, b in zip(window[:-1], window[1:]) if a[3]]
    if not vol_avg or not moves or not prev[3]:
        return None
    ret, typical = last[3] / prev[3] - 1, fmean(moves)
    if last[4] < c.get("volume_multiple", 3.0) * vol_avg or abs(ret) < c.get("move_multiple", 1.5) * typical:
        return None
    return {"direction": "up" if ret > 0 else "down",
            "facts": {"出来高の倍率": round(last[4] / vol_avg, 1), "1時間の値動き_pct": round(ret * 100, 2),
                      "普段の1時間の値動き_pct": round(typical * 100, 3)}}


def sharp_move(c, pair, m, account):
    hours, hourly, atr_pct = int(c.get("hours", 4)), m["hourly"], m["ind"]["daily"].get("atr20_pct")
    if len(hourly) < hours + 1 or not atr_pct:
        return None
    ret = (hourly[-1][3] / hourly[-1 - hours][3] - 1) * 100
    if abs(ret) < c.get("atr_multiple", 1.0) * atr_pct:
        return None
    return {"direction": "up" if ret > 0 else "down",
            "facts": {"時間": hours, "値動き_pct": round(ret, 2), "普段の1日の値幅_pct": atr_pct}}


def ma_cross(c, pair, m, account):
    n, daily = int(c.get("ma_days", 50)), m["daily"]
    if len(daily) < n + 1:
        return None
    closes = [b[3] for b in daily]
    now_avg, prev_avg = fmean(closes[-n:]), fmean(closes[-n - 1:-1])
    up = closes[-2] <= prev_avg and closes[-1] > now_avg
    down = closes[-2] >= prev_avg and closes[-1] < now_avg
    if not (up or down):
        return None
    return {"direction": "up" if up else "down", "key_extra": iso_jst(daily[-1][5])[:10],
            "facts": {"平均の日数": n, "平均の値": round(now_avg, 6), "日足の終値": closes[-1]}}


def position_event(c, pair, m, account):
    pos = account.positions.get(pair) if account else None
    if not pos or not pos.get("risk_per_unit"):
        return None
    price = m["ind"]["bid"] if pos["side"] == "long" else m["ind"]["ask"]
    gain = (price - pos["entry"]) * (1 if pos["side"] == "long" else -1)
    multiple = gain / pos["risk_per_unit"]
    if multiple < c.get("r_multiple", 2.0):
        return None
    return {"direction": None, "key_extra": pos["opened_at"],
            "facts": {"保有": "買い" if pos["side"] == "long" else "空売り", "建値": pos["entry"], "現在値": price,
                      "含み益は損切り幅の何倍か": round(multiple, 2), "現在の損切り": pos["stop"]}}


TYPES = {"level_break": level_break, "volume_surge": volume_surge, "sharp_move": sharp_move,
         "ma_cross": ma_cross, "position_event": position_event}


def evaluate(defs: list[dict], market: dict, account, cooldowns: dict, cfg: dict, now_ms: int) -> list[dict]:
    """全銘柄×全シグナルを判定する。cooldowns は {キー: 最後に出た時刻} で、この関数が更新する。"""
    fired = []
    short_ok = set(cfg["universe"].get("short_allowed", []))
    for c in defs:
        if not c.get("enabled", True):
            continue
        fn = TYPES.get(c["type"])
        if fn is None:
            raise KeyError(f"signals.toml の type が未知です: {c['type']}（id={c['id']}）")
        for pair, m in market.items():
            hit = fn(c, pair, m, account)
            if not hit:
                continue
            key = f"{c['id']}:{pair}" + (f":{hit['key_extra']}" if hit.get("key_extra") else "")
            if now_ms - cooldowns.get(key, 0) < float(c.get("cooldown_hours", 24)) * H:
                continue
            cooldowns[key] = now_ms
            pos = account.positions.get(pair) if account else None
            fired.append({
                "key": f"{key}@{iso_jst(now_ms)[:13]}", "id": c["id"], "label": c.get("label", c["id"]),
                "type": c["type"], "pair": pair, "direction": hit.get("direction"),
                "time": iso_jst(now_ms), "facts": hit["facts"],
                "holding": pos["side"] if pos else None, "short_allowed": pair in short_ok,
            })
    for k in [k for k, t in cooldowns.items() if now_ms - t > 45 * 24 * H and "position_milestone" not in k]:
        del cooldowns[k]
    return fired
