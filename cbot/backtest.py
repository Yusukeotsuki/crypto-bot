"""過去データでの再現（バックテスト）。

本番と同じ関数（指標、シグナル判定、比較口座、損切りの執行）を、時刻を1時間ずつ進めながら呼ぶ。
- 先読みをしない：時刻 T の判定に使うのは、T より前に完成した足だけ。売買は T に始まる足の始値で約定する。
- コストを外さない：手数料、約定のずれ、空売りの金利は本番と同じ設定。過去の売値・買値の差は記録がないので、
  config.toml の [backtest] の想定値を使う。
- 再現できないもの：板、ニュース、Claude の判断。ここで出るのは「シグナルに機械的に従う口座」の成績。
"""

from __future__ import annotations

import copy
from bisect import bisect_left, bisect_right
from collections import defaultdict
from itertools import accumulate
from statistics import fmean, median

from . import baseline
from .account import Account
from .bitbank import select_universe
from .market import build
from .momentum_account import RiskMomentum, PAIRS
from .signals import MOM_BARS, evaluate
from .util import D, H, iso_jst


class Replay:
    """ある時刻 T に「そのとき見えていたはずのデータ」だけを切り出す。"""

    def __init__(self, hist: dict, cfg: dict, end_ms: int | None = None):
        self.cfg = cfg
        bt = cfg.get("backtest", {})
        self.spread = bt.get("spread_bps", 2) / 10_000
        self.spread_thin = bt.get("spread_bps_thin", 20) / 10_000
        self.h, self.h_ts, self.cum, self.d, self.d_ts = {}, {}, {}, {}, {}
        for pair, bars in hist["hourly"].items():
            bars = sorted(bars, key=lambda b: b[5])
            if end_ms is not None:
                # 個別シグナルの採点も期間内に完成した足だけを参照する。
                bars = [b for b in bars if b[5] + H <= end_ms]
            self.h[pair], self.h_ts[pair] = bars, [b[5] for b in bars]
            self.cum[pair] = [0.0, *accumulate(b[4] for b in bars)]
        for pair, bars in hist["daily"].items():
            bars = sorted(bars, key=lambda b: b[5])
            self.d[pair], self.d_ts[pair] = bars, [b[5] for b in bars]

    def half_spread(self, thin: bool) -> float:
        return (self.spread_thin if thin else self.spread) / 2

    def ticker(self, pair: str, T: int):
        """T 時点の価格。T に始まる足の始値（なければ直前の終値）。出来高は直前24時間の合計。"""
        ts = self.h_ts[pair]
        i = bisect_left(ts, T)                              # ts[:i] が T より前に始まった（＝完成した）足
        if i == 0 or T - (ts[i - 1] + H) > 48 * H:
            return None, i
        bars = self.h[pair]
        last = bars[i][0] if i < len(ts) and ts[i] == T else bars[i - 1][3]
        vol = self.cum[pair][i] - self.cum[pair][bisect_left(ts, T - 24 * H)]
        half = self.half_spread(last * vol < self.cfg["costs"]["thin_turnover_jpy"])
        return {"bid": last * (1 - half), "ask": last * (1 + half), "last": last, "vol": vol, "ts": T}, i

    def momentum_daily(self, pair: str, day: int):
        j = bisect_right(self.d_ts.get(pair, []), day - D)
        return self.d.get(pair, [])[max(0, j - MOM_BARS):j]

    def frame(self, T: int, held=()):
        tickers, idx = {}, {}
        for pair in self.h:
            t, i = self.ticker(pair, T)
            if t and t["last"] > 0:
                tickers[pair], idx[pair] = t, i
        pairs = select_universe(tickers, self.cfg)
        pairs += [p for p in held if p in tickers and p not in pairs]
        raw = {}
        for p in pairs:
            i, dts = idx[p], self.d_ts.get(p, [])
            j = bisect_right(dts, T - D)                    # 完成した日足だけ
            raw[p] = {"daily": self.d.get(p, [])[max(0, j - 130):j], "hourly": self.h[p][max(0, i - 220):i],
                      "depth": {}}
        return tickers, {"tickers": tickers, "pairs": pairs, "raw": raw}


def signal_outcome(rp: Replay, sig: dict, T: int, market: dict, tickers: dict, cfg: dict) -> dict | None:
    """このシグナル1件だけを、決まった形（比較口座と同じ損切り・利益確定・保有期限）で売買したらどうなったか。

    口座の事情（同時保有の上限など）に左右されない、シグナルそのものの成績を見るためのもの。
    この関数は T より後の足を見るが、採点のためだけで、売買の判断には使わない。
    """
    if sig["type"] not in baseline.ENTRY_TYPES or not sig.get("direction"):
        return None
    b, c, lim, pair = cfg["baseline"], cfg["costs"], cfg["limits"], sig["pair"]
    side = "long" if sig["direction"] == "up" else "short"
    if side == "short" and not sig.get("short_allowed"):
        return {"status": "空売りの対象外"}
    atr = market[pair]["ind"]["daily"].get("atr20")
    if not atr:
        return {"status": "日数不足"}
    t = tickers[pair]
    thin = t["last"] * t["vol"] < c["thin_turnover_jpy"]
    fee = c.get("taker_fee_bps_override", {}).get(pair, c["taker_fee_bps"]) / 10_000
    slip = (c["slippage_bps_thin"] if thin else c["slippage_bps"]) / 10_000
    sign = 1 if side == "long" else -1
    ref = t["ask"] if side == "long" else t["bid"]
    stop, target = ref - sign * b["stop_atr"] * atr, ref + sign * b["target_atr"] * atr
    fill = ref * (1 + sign * slip)
    dist_pct = abs(fill - stop) / fill * 100
    if stop <= 0 or not (lim["min_stop_distance_pct"] <= dist_pct <= lim["max_stop_distance_pct"]):
        return {"status": "損切り幅が範囲外"}
    ts, bars = rp.h_ts[pair], rp.h[pair]
    i, deadline = bisect_left(ts, T), T + b["max_hold_days"] * D
    price = why = exit_ms = None
    while i < len(ts):
        o, h, l, cl, v, bt = bars[i]
        if bt >= deadline:
            price, why, exit_ms = o * (1 - sign * rp.half_spread(thin)) * (1 - sign * slip), "保有期限", bt
            break
        if side == "long":
            if l <= stop:
                price, why = min(stop, o) * (1 - slip), "損切り"
            elif h >= target:
                price, why = max(target, o) * (1 - slip), "利益確定"
        else:
            if h >= stop:
                price, why = max(stop, o) * (1 + slip), "損切り"
            elif l <= target:
                price, why = min(target, o) * (1 + slip), "利益確定"
        if why:
            exit_ms = bt + H
            break
        i += 1
    if why is None:
        return {"status": "未決済"}
    if side == "long":
        pnl = price * (1 - fee) - fill * (1 + fee)
    else:
        pnl = fill * (1 - fee) - price * (1 + fee) - fill * c["short_interest_daily_bps"] / 10_000 * (exit_ms - T) / D
    return {"status": "決済", "side": side, "r": round(pnl / abs(fill - stop), 3), "why": why,
            "hours": round((exit_ms - T) / H), "ret_pct": round(pnl / fill * 100, 3)}


def run(hist: dict, cfg: dict, defs: list[dict], start_ms: int, end_ms: int, halt: bool = True,
        outcomes: bool = True) -> dict:
    cfg = copy.deepcopy(cfg)
    if not halt:
        cfg["limits"]["halt_drawdown_pct"] = 1e9
    rp = Replay(hist, cfg, end_ms)
    T = -(-start_ms // H) * H
    base, btc0, cooldowns = None, None, {}
    signals, curve, in_universe = [], [], defaultdict(int)
    mom, mom_curve = None, []
    peak_eq = peak_btc = 0.0
    dd_eq = dd_btc = 0.0
    steps = 0
    while T < end_ms:
        current, fetched = rp.frame(T, tuple(base.positions) if base else ())
        btc = current.get("btc_jpy")
        if not btc:
            T += H
            continue
        if base is None:
            base, btc0 = Account.fresh(cfg, T, btc["last"]), btc["last"]
            if halt:  # 既存口座の「停止なし」の参考集計は対象外
                mom = RiskMomentum(cfg, T)
        last_t, tickers = T, current
        market = build(fetched, cfg, T)
        turnover = {p: m["ind"]["turnover_24h_jpy"] for p, m in market.items()}
        for pair in list(base.positions):
            if pair in market:
                base.check_exits(pair, market[pair]["hourly_all"], tickers[pair], turnover[pair], T)
        base.enforce_halt(tickers, turnover, T)
        fired = evaluate(defs, market, None, cooldowns, cfg, T)
        baseline.step(base, fired, market, tickers, cfg, T)
        if mom:
            # 欠測時の直前終値では新規・決済しない。T の始値がある銘柄だけを渡す。
            quotes = {}
            for p in PAIRS:
                if p in tickers:
                    ts = rp.h_ts[p]
                    i = bisect_left(ts, T)
                    if i < len(ts) and ts[i] == T:
                        quotes[p] = tickers[p]
            mom.step(quotes, market, T, rp.momentum_daily)
            if T % D == 0:
                mom_curve.append([iso_jst(T), round(mom.equity(tickers))])
        for f in fired:
            row = {"time": f["time"], "t": T, "id": f["id"], "label": f["label"], "type": f["type"],
                   "pair": f["pair"], "direction": f["direction"], "facts": f["facts"],
                   "short_allowed": f["short_allowed"], "thin": market[f["pair"]]["ind"]["thin"]}
            if outcomes:
                row["outcome"] = signal_outcome(rp, f, T, market, tickers, cfg)
            signals.append(row)
        eq = base.equity(tickers)
        peak_eq, peak_btc = max(peak_eq, eq), max(peak_btc, btc["last"])
        dd_eq, dd_btc = max(dd_eq, 1 - eq / peak_eq), max(dd_btc, 1 - btc["last"] / peak_btc)
        if T % D == 0:
            curve.append([iso_jst(T)[:10], round(eq), round(base.s["start_equity"] * btc["last"] / btc0)])
        for p in fetched["pairs"]:
            in_universe[p] += 1
        steps += 1
        T += H
    if base is None:
        raise ValueError("期間内にBTCのデータがありません")
    momentum = {}
    if mom:
        if not mom_curve or last_t % D:
            mom_curve.append([iso_jst(last_t), round(mom.equity(tickers))])
        momentum = {"momentum_risk": mom.summary(tickers), "momentum_risk_curve": mom_curve,
                    "momentum_risk_trades": sorted(
                        (dict(trade, slot=i) for i, a in enumerate(mom.accounts) for trade in a.s["trades"]),
                        key=lambda t: t["closed_at"])}
    eq = base.equity(tickers)
    curve.append([iso_jst(last_t)[:10], round(eq), round(base.s["start_equity"] * tickers["btc_jpy"]["last"] / btc0)])
    return {**momentum, "start": base.s["started_at"], "end": iso_jst(last_t), "steps": steps,
            "initial": base.s["start_equity"], "final": round(eq), "max_dd_pct": round(dd_eq * 100, 1),
            "btc_final": curve[-1][2], "btc_max_dd_pct": round(dd_btc * 100, 1),
            "halted_at": base.s["halted_at"], "fees": round(base.s["fees_paid"]),
            "open_positions": len(base.positions), "trades": base.s["trades"], "signals": signals,
            "curve": curve, "universe_hours": dict(sorted(in_universe.items(), key=lambda kv: -kv[1]))}


# ---------- 集計 ----------
def _group(rows: list[dict]) -> dict:
    rs = [r["outcome"]["r"] for r in rows]
    wins = [r for r in rs if r > 0]
    return {"n": len(rs), "win_pct": round(len(wins) / len(rs) * 100, 1) if rs else None,
            "avg_r": round(fmean(rs), 3) if rs else None, "total_r": round(sum(rs), 1),
            "median_hours": median(r["outcome"]["hours"] for r in rows) if rows else None}


def summarize(res: dict) -> dict:
    init, trades = res["initial"], res["trades"]
    wins = [t for t in trades if t["pnl"] > 0]
    rs = [t["r_multiple"] for t in trades if t["r_multiple"] is not None]
    out = {
        "period": {"start": res["start"], "end": res["end"], "hours": res["steps"]},
        "baseline": {"final": res["final"], "return_pct": round((res["final"] / init - 1) * 100, 1),
                     "max_dd_pct": res["max_dd_pct"], "trades": len(trades),
                     "win_pct": round(len(wins) / len(trades) * 100, 1) if trades else None,
                     "avg_r": round(fmean(rs), 3) if rs else None, "fees": res["fees"],
                     "halted_at": res["halted_at"], "open_positions": res["open_positions"]},
        "btc_hold": {"final": res["btc_final"], "return_pct": round((res["btc_final"] / init - 1) * 100, 1),
                     "max_dd_pct": res["btc_max_dd_pct"]},
    }
    if "momentum_risk" in res:
        out["momentum_risk"] = res["momentum_risk"]
    by_exit = defaultdict(lambda: {"n": 0, "pnl": 0})
    for t in trades:
        by_exit[t["why"]]["n"] += 1
        by_exit[t["why"]]["pnl"] += t["pnl"]
    out["baseline"]["by_exit"] = dict(by_exit)

    done = [s for s in res["signals"] if (s.get("outcome") or {}).get("status") == "決済"]
    skipped = defaultdict(int)
    for s in res["signals"]:
        o = s.get("outcome")
        if o and o["status"] != "決済":
            skipped[o["status"]] += 1
    by_sig = defaultdict(list)
    for s in done:
        by_sig[(s["label"], "買い" if s["outcome"]["side"] == "long" else "空売り")].append(s)
    out["signals"] = {"total": len(res["signals"]), "scored": len(done), "not_scored": dict(skipped),
                      "all": _group(done),
                      "by_signal": [{"signal": k[0], "side": k[1], **_group(v)} for k, v in sorted(by_sig.items())]}
    counts = defaultdict(int)
    for s in res["signals"]:
        counts[s["label"]] += 1
    out["signals"]["count_by_signal"] = dict(counts)

    # 半年ごと（特定の期間だけの成績になっていないかを見る）
    halves, curve = [], res["curve"]
    def half(d): return f"{d[:4]}年{'前半' if int(d[5:7]) <= 6 else '後半'}"
    i = 0
    while i < len(curve):
        j = i
        while j + 1 < len(curve) and half(curve[j + 1][0]) == half(curve[i][0]):
            j += 1
        a = curve[i - 1] if i else [None, init, init]
        halves.append({"period": half(curve[i][0]),
                       "baseline_pct": round((curve[j][1] / a[1] - 1) * 100, 1),
                       "btc_pct": round((curve[j][2] / a[2] - 1) * 100, 1),
                       "signals_scored": sum(1 for s in done if half(s["time"][:10]) == half(curve[i][0])),
                       "avg_r": (lambda rs: round(fmean(rs), 3) if rs else None)(
                           [s["outcome"]["r"] for s in done if half(s["time"][:10]) == half(curve[i][0])])})
        i = j + 1
    out["by_half_year"] = halves
    out["universe_days"] = {p: round(h / 24) for p, h in res["universe_hours"].items()}
    return out


def data_check(hist: dict) -> list[dict]:
    rows = []
    for pair, bars in sorted(hist["hourly"].items()):
        if not bars:
            continue
        ts = [b[5] for b in bars]
        expected = (ts[-1] - ts[0]) // H + 1
        wild = sum(1 for b in bars if b[2] > 0 and b[1] / b[2] - 1 > 0.25)
        rows.append({"pair": pair, "bars": len(bars), "from": iso_jst(ts[0])[:10], "to": iso_jst(ts[-1])[:10],
                     "missing_hours": int(expected - len(bars)), "bars_over_25pct_range": wild})
    return rows


def to_markdown(summary: dict, check: list[dict], notes: list[str], nohalt: dict | None, cfg: dict) -> str:
    b, btc, sg, p = summary["baseline"], summary["btc_hold"], summary["signals"], summary["period"]
    yen = lambda v: f"{v:,.0f}円"
    L = ["# 過去データでの再現（バックテスト）", "",
         f"期間: {p['start'][:10]} 〜 {p['end'][:10]}（{p['hours']:,}時間ぶん）。元手 {yen(cfg['account']['initial_cash'])}。",
         "", "**機械的な売買と買い持ちを比較します。Claude の判断の成績ではありません。**",
         "板、ニュース、Claude の判断は過去にさかのぼって再現できないため、含まれていません。", "",
         "## 成績", "",
         "| | 最終資産 | 損益 | 最大下落 |", "|---|---|---|---|",
         f"| シグナルに機械的に従う | {yen(b['final'])} | {b['return_pct']:+.1f}% | -{b['max_dd_pct']:.1f}% |",
         f"| BTCを買って持つだけ | {yen(btc['final'])} | {btc['return_pct']:+.1f}% | -{btc['max_dd_pct']:.1f}% |"]
    m = summary.get("momentum_risk")
    if m and m["checks"]:
        L.append(f"| 上限付き28日モメンタム（5枠） | {yen(m['final'])} | {m['return_pct']:+.2f}% | -{m['max_dd_pct']:.2f}% |")
    if nohalt:
        n = nohalt["baseline"]
        L.append(f"| 参考：停止ルールなしで機械的に従う | {yen(n['final'])} | {n['return_pct']:+.1f}% | -{n['max_dd_pct']:.1f}% |")
    stats = f"勝率 {b['win_pct']}%、1回あたりの平均 {b['avg_r']}R、" if b['trades'] else ""
    L += ["", f"既存の機械的売買は決済 {b['trades']}回、{stats}手数料の合計 {yen(b['fees'])}。"
          "（R は「損切りに当たったときの損」を1とした単位）"]
    if b["halted_at"]:
        L.append(f"**口座全体の損失上限（最高値から{cfg['limits']['halt_drawdown_pct']:.0f}%減）に {b['halted_at'][:10]} に達し、"
                 "そこで全部手仕舞いして停止しました。** 以降は現金のままです。")
    L += ["", "決済の理由: " + "、".join(f"{k} {v['n']}回（{v['pnl']:+,.0f}円）" for k, v in b["by_exit"].items()),
          "", "## 半年ごと", "", "| 期間 | 機械的に従う | BTC保有 | 採点したシグナル | 平均R |", "|---|---|---|---|---|"]
    for h in summary["by_half_year"]:
        avg = h["avg_r"] if h["avg_r"] is not None else "—"
        L.append(f"| {h['period']} | {h['baseline_pct']:+.1f}% | {h['btc_pct']:+.1f}% | {h['signals_scored']} | {avg} |")
    if m:
        L += ["", "## 上限付き28日モメンタム（BTC・ETHの独立した模擬口座）", "",
              f"判定 {m['checks']}件、データ不足 {m['missing']}件。"
              f"決済 {m['trades']}回、期末保有 {m['open_positions']}件、手数料 {yen(m['fees'])}。",
              "5枠を毎日1枠ずつ更新。日足の28日騰落率が過去365件の上位1/3なら買い・継続。"
              "既存の損切りと資産上限を適用し、期末の保有は時価評価。BTC保有の列はコスト控除前。"]
        if not m["checks"]:
            L.append("データ不足のため成績を表示できません。")
        if m["halted_at"]:
            L.append(f"全枠の損失上限で {m['halted_at']} に停止しました。")
    L += ["", "## シグナルの種類ごと", "",
          "シグナル1件ごとに、決まった形（損切り＝日足の値幅の"
          f"{cfg['baseline']['stop_atr']:g}倍、利益確定＝{cfg['baseline']['target_atr']:g}倍、最長{cfg['baseline']['max_hold_days']}日）で"
          "売買したと仮定した結果です。口座の事情（同時に持てる数など）に左右されません。コスト込み。", "",
          "| シグナル | 向き | 件数 | 勝率 | 平均R | 合計R | 保有時間の中央値 |", "|---|---|---|---|---|---|---|"]
    for r in sg["by_signal"]:
        L.append(f"| {r['signal']} | {r['side']} | {r['n']} | {r['win_pct']}% | {r['avg_r']} | {r['total_r']} | {r['median_hours']:.0f}時間 |")
    a = sg["all"]
    if a["n"]:
        L.append(f"| **全体** | | {a['n']} | {a['win_pct']}% | {a['avg_r']} | {a['total_r']} | {a['median_hours']:.0f}時間 |")
    else:
        L.append("| **全体** | | 0 | — | — | — | — |")
    L += ["", f"出たシグナルは全部で {sg['total']}件（" + "、".join(f"{k} {v}" for k, v in sg["count_by_signal"].items()) + "）。",
          "採点していないもの: " + ("、".join(f"{k} {v}件" for k, v in sg["not_scored"].items()) or "なし")
          + "。急騰・急落は「判断のきっかけ」専用で、機械的な売買には使っていません。",
          "", "## 対象になった銘柄（日数）", "",
          "、".join(f"{k} {v}日" for k, v in summary["universe_days"].items()),
          "", "## データの確認", "", "| 銘柄 | 1時間足の本数 | 期間 | 欠けている時間 | 1時間で25%超動いた足 |", "|---|---|---|---|---|"]
    for c in check:
        L.append(f"| {c['pair']} | {c['bars']:,} | {c['from']}〜{c['to']} | {c['missing_hours']:,} | {c['bars_over_25pct_range']} |")
    L += ["", "## 前提と限界", ""] + [f"- {n}" for n in notes]
    return "\n".join(L) + "\n"
