"""時系列モメンタムの独立した模擬口座。毎時処理とバックテストで共用する。"""

from __future__ import annotations

from math import isfinite

from .account import Account, Reject
from .signals import momentum_rank
from .util import D, iso_jst

PAIRS = ("btc_jpy", "eth_jpy")
HOLD = 5


class RiskMomentum:
    def __init__(self, cfg: dict, now_ms: int, state: dict | None = None):
        self.cfg = cfg
        initial = cfg["account"]["initial_cash"]
        if state is None:
            part = {**cfg, "account": {"initial_cash": initial / HOLD}}
            state = {"accounts": [Account.fresh(part, now_ms).s for _ in range(HOLD)],
                     "started_at": iso_jst(now_ms), "initial": initial, "peak": initial,
                     "max_dd_pct": 0.0, "halted_at": None, "last_day": None, "latest": {},
                     "checks": 0, "missing": 0}
        self.s = state
        self.accounts = [Account(s, cfg) for s in state["accounts"]]

    def equity(self, tickers):
        return sum(a.equity(tickers) for a in self.accounts)

    def _unpriced(self, tickers):
        return any(p not in tickers for a in self.accounts for p in a.positions)

    def _guard(self, tickers, turnover, now_ms):
        """枠別の停止に加え、合算の最高値でも損失を制限する。"""
        # 欠値のときに建値で最高値や損失上限を更新しない。新規も保留する。
        if self._unpriced(tickers):
            return None
        for a in self.accounts:
            a.enforce_halt(tickers, turnover, now_ms)
        eq = self.equity(tickers)
        self.s["peak"] = max(self.s["peak"], eq)
        dd = (1 - eq / self.s["peak"]) * 100
        if dd >= self.cfg["limits"]["halt_drawdown_pct"] and not self.s["halted_at"]:
            self.s["halted_at"] = iso_jst(now_ms)
        if self.s["halted_at"]:
            for a in self.accounts:
                for p in list(a.positions):
                    a.market_close(p, tickers[p], turnover[p], now_ms, "口座全体の損失上限")
        self.s["max_dd_pct"] = max(self.s["max_dd_pct"], 100 * (1 - self.equity(tickers) / self.s["peak"]))
        return dd

    def _buy(self, account, pair, tickers, turnover, atr, now_ms, dd):
        if dd is None:
            raise Reject("保有銘柄の価格なし")
        if not atr or not isfinite(atr) or atr <= 0:
            raise Reject("値幅を計算できません")
        lim, b = self.cfg["limits"], self.cfg["baseline"]
        eq = self.equity(tickers)
        held = {p for a in self.accounts for p in a.positions}
        if pair not in held and len(held) >= lim["max_positions"]:
            raise Reject("全枠で同時保有の上限")
        used = sum(a.positions[pair]["qty"] * tickers[pair]["bid"]
                   for a in self.accounts if pair in a.positions)
        gross = sum(a.exposure(tickers)["long"] for a in self.accounts)
        cap = min(eq * lim["max_position_pct"] / 100 - used, eq * lim["max_gross_pct"] / 100 - gross)
        risk = b["risk_pct"]
        if dd >= lim["brake_drawdown_pct"]:
            risk = min(risk, lim["risk_pct_long"] / 2)
        stop = tickers[pair]["ask"] - b["stop_atr"] * atr
        plan = account.plan_open(pair, "long", stop, risk, tickers[pair], turnover[pair],
                                 account.equity(tickers), tickers, notional_cap=cap)
        account.open(pair, "long", plan, stop, None, now_ms, {"decision": "momentum:28/5"})

    def step(self, tickers, market, now_ms, daily_for):
        """日足の取得は1日1回。途中の損切りと停止は毎時。欠けた日の売買を後から作らない。"""
        day = now_ms // D * D
        tickers = {p: t for p, t in tickers.items() if p in PAIRS and
                   all(isfinite(t[k]) and t[k] > 0 for k in ("last", "bid", "ask"))}
        turnover = {p: t["last"] * t["vol"] for p, t in tickers.items()}
        for a in self.accounts:
            for p in list(a.positions):
                if p in tickers:
                    bars = market[p]["hourly_all"] if p in market else []
                    a.check_exits(p, bars, tickers[p], turnover[p], now_ms)
        dd = self._guard(tickers, turnover, now_ms)
        if self.s["halted_at"]:
            return

        # 期限を過ぎてから価格が戻った場合、その時点で手仕舞う。
        for a in self.accounts:
            for p, pos in list(a.positions.items()):
                if p in tickers and (pos["due"] < day or
                                     (pos["due"] == day and self.s["last_day"] == day)):
                    a.market_close(p, tickers[p], turnover[p], now_ms, "保有期限（遅延）")
        if self.s["last_day"] is not None and day <= self.s["last_day"]:
            return
        self.s["last_day"], self.s["latest"] = day, {}
        a = self.accounts[day // D % HOLD]
        for p in PAIRS:
            rank = momentum_rank(daily_for(p, day), day) if p in market and p in tickers else None
            row = self.s["latest"][p] = rank or {}
            self.s["missing" if rank is None else "checks"] += 1
            if p not in tickers:
                row["action"] = "価格なし"
                continue
            if not rank or not rank["long"]:
                if p in a.positions:
                    a.market_close(p, tickers[p], turnover[p], now_ms, "保有期限")
                    row["action"] = "決済"
                else:
                    row["action"] = "現金" if rank else "日足不足"
                continue
            if p in a.positions:
                row["action"] = "継続"
            else:
                try:
                    atr = market[p]["ind"]["daily"].get("atr20")
                    self._buy(a, p, tickers, turnover, atr, now_ms, dd)
                except Reject as exc:
                    row["action"] = str(exc)
                    continue
                row["action"] = "買い"
            a.positions[p]["due"] = day + HOLD * D
        self._guard(tickers, turnover, now_ms)

    def checkpoint(self):
        """日替わり、決済、停止、リスク管理に必要な最高値と最大下落を保存する。"""
        return (self.s["last_day"], self.s["peak"], self.s["max_dd_pct"], self.s["halted_at"],
                tuple((len(a.s["trades"]), a.s["peak"], a.halted) for a in self.accounts))

    def summary(self, tickers):
        eq = self.equity(tickers)
        return {"started_at": self.s["started_at"], "final": round(eq),
                "return_pct": round((eq / self.s["initial"] - 1) * 100, 2),
                "max_dd_pct": round(self.s["max_dd_pct"], 2),
                "trades": sum(len(a.s["trades"]) for a in self.accounts),
                "fees": round(sum(a.s["fees_paid"] for a in self.accounts)),
                "open_positions": sum(len(a.positions) for a in self.accounts),
                "halted_at": self.s["halted_at"], "checks": self.s["checks"], "missing": self.s["missing"]}
