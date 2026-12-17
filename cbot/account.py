"""模擬口座。買いと空売り、損切りと利益確定の自動執行、コード側の上限を扱う。

上限（config.toml の [limits]）は、判断する側が何を書いてきてもここで止める。
"""

from __future__ import annotations

import math

from .util import D, H, iso_jst, read_json, write_json


class Reject(Exception):
    """判断を実行しない理由。"""


class Account:
    def __init__(self, state: dict, cfg: dict):
        self.s, self.cfg = state, cfg

    @classmethod
    def fresh(cls, cfg: dict, now_ms: int, btc_price: float | None = None) -> "Account":
        cash = float(cfg["account"]["initial_cash"])
        return cls({"cash": cash, "positions": {}, "peak": cash, "halted": False, "halted_at": None,
                    "started_at": iso_jst(now_ms), "start_equity": cash, "start_btc_price": btc_price,
                    "fees_paid": 0.0, "trades": []}, cfg)

    @classmethod
    def load(cls, path, cfg: dict, now_ms: int, btc_price: float | None = None) -> "Account":
        state = read_json(path)
        return cls.fresh(cfg, now_ms, btc_price) if state is None else cls(state, cfg)

    def save(self, path) -> None:
        write_json(path, self.s)

    @property
    def positions(self) -> dict:
        return self.s["positions"]

    @property
    def halted(self) -> bool:
        return self.s["halted"]

    # ---- コスト ----
    def fee(self, pair: str) -> float:
        c = self.cfg["costs"]
        return c.get("taker_fee_bps_override", {}).get(pair, c["taker_fee_bps"]) / 10_000

    def slip(self, pair: str, turnover: float | None) -> float:
        c = self.cfg["costs"]
        thin = turnover is not None and turnover < c["thin_turnover_jpy"]
        return (c["slippage_bps_thin"] if thin else c["slippage_bps"]) / 10_000

    # ---- 評価 ----
    def equity(self, tickers: dict) -> float:
        total = self.s["cash"]
        for pair, p in self.positions.items():
            t = tickers.get(pair)
            if p["side"] == "long":
                total += p["qty"] * (t["bid"] if t else p["entry"])
            else:
                total += p["qty"] * (p["entry_net"] - (t["ask"] if t else p["entry"]))
        return total

    def exposure(self, tickers: dict) -> dict:
        longs = sum(p["qty"] * tickers[k]["bid"] for k, p in self.positions.items()
                    if p["side"] == "long" and k in tickers)
        shorts = sum(p["qty"] * tickers[k]["ask"] for k, p in self.positions.items()
                     if p["side"] == "short" and k in tickers)
        return {"long": longs, "short": shorts}

    def drawdown_pct(self, equity: float) -> float:
        self.s["peak"] = max(self.s["peak"], equity)
        return (1 - equity / self.s["peak"]) * 100 if self.s["peak"] else 0.0

    # ---- 新規 ----
    def plan_open(self, pair: str, side: str, stop: float, risk_pct: float, ticker: dict, turnover: float,
                  equity: float, tickers: dict, take_profit: float | None = None, *,
                  notional_cap: float | None = None) -> dict:
        """上限をすべて確認し、実行できる数量を返す。できないときは Reject。"""
        lim = self.cfg["limits"]
        if self.halted:
            raise Reject("口座全体の損失上限に達して停止中です")
        if side not in ("long", "short"):
            raise Reject(f"side が不正です: {side}")
        if side == "short" and pair not in self.cfg["universe"].get("short_allowed", []):
            raise Reject("この銘柄は空売りの対象外です")
        if pair in self.positions:
            raise Reject("すでにこの銘柄を保有しています（先に手仕舞いしてください）")
        if len(self.positions) >= lim["max_positions"]:
            raise Reject(f"同時に持てるのは{lim['max_positions']}銘柄までです")
        if stop is None or not isinstance(stop, (int, float)) or stop <= 0:
            raise Reject("損切り価格がありません")
        slip, fee = self.slip(pair, turnover), self.fee(pair)
        fill = ticker["ask"] * (1 + slip) if side == "long" else ticker["bid"] * (1 - slip)
        dist = (fill - stop) if side == "long" else (stop - fill)
        if dist <= 0:
            raise Reject("損切り価格が現在値の反対側にあります")
        dist_pct = dist / fill * 100
        if dist_pct < lim["min_stop_distance_pct"]:
            raise Reject(f"損切りが近すぎます（{dist_pct:.2f}%）")
        if dist_pct > lim["max_stop_distance_pct"]:
            raise Reject(f"損切りが遠すぎます（{dist_pct:.1f}%）")
        if take_profit is not None and ((side == "long" and take_profit <= fill) or
                                        (side == "short" and take_profit >= fill)):
            raise Reject("利益確定の価格が現在値の反対側にあります")

        clamps = []
        cap = lim["risk_pct_long"] if side == "long" else lim["risk_pct_short"]
        if self.drawdown_pct(equity) >= lim["brake_drawdown_pct"]:
            cap /= 2
            clamps.append("資産が最高値から大きく減っているため、損失上限を半分にした")
        if risk_pct is None or risk_pct <= 0:
            raise Reject("risk_pct がありません")
        if risk_pct > cap:
            clamps.append(f"1回の損失上限に合わせた（{risk_pct}% → {cap}%）")
            risk_pct = cap
        loss_per_unit = dist + fill * fee + stop * fee          # 損切りまでの値幅 + 往復の手数料
        qty = equity * risk_pct / 100 / loss_per_unit

        def clamp(max_notional: float, why: str):
            nonlocal qty
            if qty * fill > max_notional:
                qty = max(max_notional, 0) / fill
                clamps.append(why)

        if notional_cap is not None:
            clamp(notional_cap, "複数枠を合算した保有上限に合わせた")
        clamp(equity * lim["max_position_pct"] / 100, f"1銘柄は資産の{lim['max_position_pct']:.0f}%まで")
        clamp(turnover * lim["max_turnover_share_pct"] / 100, "売買の薄い銘柄のため、量を抑えた")
        exp = self.exposure(tickers)
        clamp(equity * lim["max_gross_pct"] / 100 - exp["long"] - exp["short"], "保有の合計が資産の範囲を超えないようにした")
        if side == "long":
            clamp(self.s["cash"] / (1 + fee), "現金の範囲に収めた")
        else:
            clamp(equity * lim["max_short_total_pct"] / 100 - exp["short"],
                  f"空売りの合計は資産の{lim['max_short_total_pct']:.0f}%まで")
        digits = 4 if fill >= 100 else 2 if fill >= 1 else 0
        qty = math.floor(qty * 10 ** digits) / 10 ** digits
        if qty * fill < lim["min_notional_jpy"]:
            raise Reject("上限を当てはめると量が小さすぎるため見送りました")
        return {"qty": qty, "fill": fill, "risk_pct": round(qty * loss_per_unit / equity * 100, 3),
                "clamps": clamps}

    def open(self, pair: str, side: str, plan: dict, stop: float, take_profit, now_ms: int, meta: dict) -> dict:
        qty, fill, fee = plan["qty"], plan["fill"], self.fee(pair)
        if side == "long":
            self.s["cash"] -= qty * fill * (1 + fee)
        self.s["fees_paid"] += qty * fill * fee
        self.positions[pair] = {
            "side": side, "qty": qty, "entry": fill,
            "entry_net": fill * (1 + fee) if side == "long" else fill * (1 - fee),
            "stop": float(stop), "initial_stop": float(stop), "take_profit": take_profit,
            "risk_per_unit": abs(fill - stop), "opened_at": iso_jst(now_ms), "opened_ms": now_ms,
            "last_check_ms": now_ms, **meta,
        }
        return {"pair": pair, "side": side, "qty": qty, "price": round(fill, 6), "notional": round(qty * fill)}

    # ---- 手仕舞い ----
    def close(self, pair: str, price: float, now_ms: int, why: str, fraction: float = 1.0) -> dict:
        """price は約定のずれを織り込み済みの値。"""
        p = self.positions[pair]
        qty = p["qty"] * min(max(fraction, 0.0), 1.0)
        fee = self.fee(pair)
        if p["side"] == "long":
            proceeds = qty * price * (1 - fee)
            pnl = proceeds - qty * p["entry_net"]
            self.s["cash"] += proceeds
        else:
            days = max(now_ms - p["opened_ms"], 0) / D
            interest = qty * p["entry"] * self.cfg["costs"]["short_interest_daily_bps"] / 10_000 * days
            pnl = qty * p["entry_net"] - qty * price * (1 + fee) - interest
            self.s["cash"] += pnl
        self.s["fees_paid"] += qty * price * fee
        risk = p["risk_per_unit"] * qty
        trade = {"pair": pair, "side": p["side"], "qty": qty, "entry": round(p["entry"], 6),
                 "exit": round(price, 6), "pnl": round(pnl), "r_multiple": round(pnl / risk, 2) if risk else None,
                 "opened_at": p["opened_at"], "closed_at": iso_jst(now_ms), "why": why,
                 "decision": p.get("decision")}
        self.s["trades"].append(trade)
        if fraction >= 1.0 or p["qty"] - qty <= 0:
            del self.positions[pair]
        else:
            p["qty"] -= qty
        return trade

    def market_close(self, pair: str, ticker: dict, turnover: float, now_ms: int, why: str,
                     fraction: float = 1.0) -> dict:
        slip = self.slip(pair, turnover)
        side = self.positions[pair]["side"]
        price = ticker["bid"] * (1 - slip) if side == "long" else ticker["ask"] * (1 + slip)
        return self.close(pair, price, now_ms, why, fraction)

    def set_stop(self, pair: str, stop: float, ticker: dict) -> None:
        p = self.positions.get(pair)
        if not p:
            raise Reject("この銘柄は保有していません")
        if (p["side"] == "long" and stop >= ticker["bid"]) or (p["side"] == "short" and stop <= ticker["ask"]):
            raise Reject("損切り価格が現在値の反対側にあります")
        p["stop"] = float(stop)

    # ---- 損切り・利益確定の自動執行 ----
    def check_exits(self, pair: str, hourly_all: list, ticker: dict, turnover: float, now_ms: int) -> list[dict]:
        """保有後に始まった1時間足の高値・安値と、現在値で判定する。同じ足で両方に届いたら損切りを先とみなす。"""
        p = self.positions.get(pair)
        if not p:
            return []
        slip, long = self.slip(pair, turnover), p["side"] == "long"
        start = max(p["opened_ms"], p.get("last_check_ms", 0) - H)
        for o, h, l, c, v, ts in hourly_all:
            if ts < start or ts < p["opened_ms"]:
                continue
            p["last_check_ms"] = max(p.get("last_check_ms", 0), ts)
            stop, tp = p["stop"], p.get("take_profit")
            if long and l <= stop:
                return [self.close(pair, min(stop, o) * (1 - slip), now_ms, "損切り")]
            if not long and h >= stop:
                return [self.close(pair, max(stop, o) * (1 + slip), now_ms, "損切り")]
            if tp and long and h >= tp:
                return [self.close(pair, max(tp, o) * (1 - slip), now_ms, "利益確定")]
            if tp and not long and l <= tp:
                return [self.close(pair, min(tp, o) * (1 + slip), now_ms, "利益確定")]
        if long and ticker["bid"] <= p["stop"]:
            return [self.close(pair, ticker["bid"] * (1 - slip), now_ms, "損切り")]
        if not long and ticker["ask"] >= p["stop"]:
            return [self.close(pair, ticker["ask"] * (1 + slip), now_ms, "損切り")]
        return []

    def enforce_halt(self, tickers: dict, turnovers: dict, now_ms: int) -> list[dict]:
        """口座全体の損失上限。届いたら全部手仕舞いして停止する。"""
        eq = self.equity(tickers)
        if self.halted or self.drawdown_pct(eq) < self.cfg["limits"]["halt_drawdown_pct"]:
            return []
        out = [self.market_close(k, tickers[k], turnovers.get(k), now_ms, "口座全体の損失上限")
               for k in list(self.positions) if k in tickers]
        self.s["halted"], self.s["halted_at"] = True, iso_jst(now_ms)
        return out
