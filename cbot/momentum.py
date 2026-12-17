"""日足だけを使う「勢い」（時系列モメンタム）の検証。

- 判定に使うのは、その日までに完成した日足だけ。売買は翌日の始値で行う（先読みなし）。
- 現物の買いだけ。空売りもレバレッジも使わない。持たない分は現金。
- コストは config.toml の手数料と約定のずれ。
- 比べるもの：持ち続ける／200日平均より上のときだけ持つ／勢いが強いときだけ持つ／その量を値動きの荒さで調整する。
"""

from __future__ import annotations

from math import log, sqrt
from statistics import fmean, pstdev

from .util import iso_jst

YEAR = 365


def momentum_on(closes: list[float], lookback: int = 28, window: int = 365, top: float = 1 / 3) -> list:
    """各日について、直近 lookback 日の騰落率が、過去 window 日ぶんの同じ騰落率の上位 top に入っているか。"""
    n = len(closes)
    r = [None] * n
    for t in range(lookback, n):
        r[t] = closes[t] / closes[t - lookback] - 1
    on = [None] * n
    for t in range(lookback + window - 1, n):
        hist = sorted(r[t - window + 1:t + 1])              # きょうを含む直近 window 個
        on[t] = r[t] >= hist[int(len(hist) * (1 - top))]
    return on


def sma_on(closes: list[float], days: int = 200) -> list:
    return [None if t < days - 1 else closes[t] > fmean(closes[t - days + 1:t + 1]) for t in range(len(closes))]


def tranche_weights(on: list, hold: int = 5) -> list:
    """資金を hold 個に分け、毎日1つずつ判定して hold 日間持つ。持ち高は「直近 hold 日のうち条件を満たした日の割合」。"""
    out = [None] * len(on)
    for t in range(hold - 1, len(on)):
        last = on[t - hold + 1:t + 1]
        if None not in last:
            out[t] = sum(last) / hold
    return out


def realized_vol(closes: list[float], days: int = 30) -> list:
    """直近 days 日の日次の値動きの荒さ（年率）。"""
    out = [None] * len(closes)
    for t in range(days, len(closes)):
        rets = [log(closes[i] / closes[i - 1]) for i in range(t - days + 1, t + 1)]
        out[t] = pstdev(rets) * sqrt(YEAR)
    return out


def vol_scaled(weights: list, vol: list, target: float = 0.40) -> list:
    return [None if w is None or v is None else w * min(1.0, target / v) if v > 0 else w
            for w, v in zip(weights, vol)]


def simulate(bars: list, weights: list, cost: float, start: int, band: float = 0.05) -> dict:
    """weights[t] は t 日の終値で決めた持ち高の割合。翌日（t+1）の始値でその割合に合わせる。

    小さなずれ（band 以内）では売買しない。戻り値の equity は各日の終値での資産（開始時を1とする）。
    """
    cash, units = 1.0, 0.0
    equity, trades, paid, exposure, log_ = [], 0, 0.0, [], []
    for t in range(start, len(bars)):
        o, c = bars[t][0], bars[t][3]
        target = weights[t - 1]
        if target is not None:
            total = cash + units * o
            current = units * o / total if total > 0 else 0.0
            if abs(target - current) > band or (target == 0 and units > 0):
                want = target * total                          # 持ちたい金額
                diff = want - units * o
                if diff > 0:                                   # 買い：コスト込みで現金の範囲に収める
                    buy = min(diff, cash / (1 + cost))
                    units += buy / o
                    cash -= buy * (1 + cost)
                    paid += buy * cost
                else:
                    sell = -diff
                    units -= sell / o
                    cash += sell * (1 - cost)
                    paid += sell * cost
                trades += 1
                log_.append((t, target, o, round(cash + units * o, 6)))
        value = cash + units * c
        equity.append(value)
        exposure.append(units * c / value if value > 0 else 0.0)
    return {"equity": equity, "trades": trades, "cost_paid": paid, "exposure": fmean(exposure) if exposure else 0.0,
            "log": log_}


def metrics(equity: list[float], base: float = 1.0) -> dict:
    if len(equity) < 2:
        return {}
    rets = [b / a - 1 for a, b in zip([base] + equity[:-1], equity)]
    peak, dd = base, 0.0
    for v in equity:
        peak = max(peak, v)
        dd = max(dd, 1 - v / peak)
    sd = pstdev(rets)
    years = len(equity) / YEAR
    total = equity[-1] / base
    return {"return_pct": round((total - 1) * 100, 1),
            "cagr_pct": round((total ** (1 / years) - 1) * 100, 1) if total > 0 and years > 0 else None,
            "max_dd_pct": round(dd * 100, 1),
            "sharpe": round(fmean(rets) / sd * sqrt(YEAR), 2) if sd > 0 else None}


def ensemble_weights(closes: list[float], lookbacks=(28, 56, 90), window: int = 365, top: float = 1 / 3,
                     hold: int = 5) -> list:
    """複数の日数で別々に判定し、持ち高の割合を平均する（3期間均等）。"""
    ws = [tranche_weights(momentum_on(closes, n, window, top), hold) for n in lookbacks]
    return [None if any(w[i] is None for w in ws) else sum(w[i] for w in ws) / len(ws) for i in range(len(closes))]


def portfolio_window(bars_by_pair: dict, costs: dict, start_ms: int, end_ms: int) -> dict | None:
    """複数の銘柄に当初同額を配り、期間 [start, end) だけを運用した場合の成績。銘柄間の資金移動はしない。

    戻り値: {条件: 成績}。期間の初日に全銘柄の判定がそろっていなければ None。
    """
    names = {"持ち続ける": lambda c: [1.0] * len(c),
             "28日": lambda c: tranche_weights(momentum_on(c)),
             "3期間均等": ensemble_weights}
    curves: dict[str, list] = {n: [] for n in names}
    for pair, bars in bars_by_pair.items():
        bars = sorted((b for b in bars if b[5] < end_ms), key=lambda b: b[5])
        idx = next((i for i, b in enumerate(bars) if b[5] == start_ms), None)
        closes = [b[3] for b in bars]
        if idx is None or idx == 0:
            return None
        for name, fn in names.items():
            w = fn(closes)
            if w[idx - 1] is None:
                return None
            curves[name].append(simulate(bars, w, costs[pair], idx)["equity"])
    out = {}
    for name, eqs in curves.items():
        if len({len(e) for e in eqs}) != 1:
            return None                                       # 日足の本数がそろっていない
        out[name] = metrics([fmean(x) for x in zip(*eqs)])
    return out


STRATEGIES = ("持ち続ける", "200日平均より上で持つ", "勢いが強いときだけ持つ", "勢い＋荒さで量を調整")


def run_asset(bars: list, cost: float, lookback: int = 28, window: int = 365, top: float = 1 / 3, hold: int = 5,
              vol_target: float = 0.40) -> dict | None:
    bars = sorted(bars, key=lambda b: b[5])
    closes = [b[3] for b in bars]
    mom = tranche_weights(momentum_on(closes, lookback, window, top), hold)
    weights = {
        "持ち続ける": [1.0] * len(bars),
        "200日平均より上で持つ": [None if x is None else float(x) for x in sma_on(closes)],
        "勢いが強いときだけ持つ": mom,
        "勢い＋荒さで量を調整": vol_scaled(mom, realized_vol(closes), vol_target),
    }
    first = [next((i for i, w in enumerate(ws) if w is not None), None) for ws in weights.values()]
    if None in first or max(first) + 2 >= len(bars):
        return None
    start = max(first) + 1                                    # 全部の戦略が判定できるようになった翌日から
    out = {"start": iso_jst(bars[start][5])[:10], "end": iso_jst(bars[-1][5])[:10], "days": len(bars) - start,
           "dates": [iso_jst(b[5])[:10] for b in bars[start:]], "strategies": {}}
    for name, ws in weights.items():
        sim = simulate(bars, ws, cost, start)
        out["strategies"][name] = {**metrics(sim["equity"]), "trades": sim["trades"],
                                   "exposure_pct": round(sim["exposure"] * 100), "equity": sim["equity"]}
    hold_final = out["strategies"]["持ち続ける"]["equity"][-1]
    for name, s in out["strategies"].items():
        s["vs_hold_pct"] = round((s["equity"][-1] / hold_final - 1) * 100, 1)   # 枚数換算で、持ち続けた場合より何%多いか
    return out


def window_return(res: dict, name: str, since: str, until: str) -> float | None:
    """期間 [since, until) の損益（%）。期間の初日の前日終値を基準にする。"""
    idx = [i for i, d in enumerate(res["dates"]) if since <= d < until]
    if len(idx) < 30:
        return None
    eq = res["strategies"][name]["equity"]
    base = eq[idx[0] - 1] if idx[0] > 0 else 1.0
    return round((eq[idx[-1]] / base - 1) * 100, 1)


def grid(bars: list, cost: float) -> list[dict]:
    """条件を少しずつ変えても成り立つかを見る（1つの条件だけの偶然でないかの確認）。"""
    rows = []
    for lookback in (14, 28, 56, 90):
        for top in (1 / 3, 1 / 2):
            for hold in (5, 10):
                r = run_asset(bars, cost, lookback=lookback, top=top, hold=hold)
                if r is None:
                    continue
                s, h = r["strategies"]["勢いが強いときだけ持つ"], r["strategies"]["持ち続ける"]
                rows.append({"lookback": lookback, "top_pct": round(top * 100), "hold": hold, "start": r["start"],
                             "return_pct": s["return_pct"], "sharpe": s["sharpe"], "max_dd_pct": s["max_dd_pct"],
                             "hold_return_pct": h["return_pct"], "hold_sharpe": h["sharpe"]})
    return rows


def to_markdown(results: dict, grids: dict, periods: list, cost_note: str, windows: list | None = None) -> str:
    L = ["# 「勢い」に乗る方法の検証（日足）", "",
         "直近28日の騰落率が、過去1年の同じ騰落率の上位3分の1に入っているときだけ買って持つ方法を、bitbank の円建ての日足で検証した。",
         "資金を5つに分けて毎日1つずつ判定し、5日間持つ。条件を満たさない分は現金で待つ。", "",
         "**過去の成績であり、将来を保証しない。条件は論文の紹介に合わせたもので、この結果を見て選び直してはいない。**", "",
         f"判定はその日までの日足だけを使い、売買は翌日の始値（先読みなし）。コストは{cost_note}。空売りとレバレッジは使わない。", ""]
    for pair, r in results.items():
        L += [f"## {pair}（{r['start']} 〜 {r['end']}、{r['days']:,}日）", "",
              "| 方法 | 損益 | 年率 | 最大下落 | シャープ | 持ち続けた場合との差（枚数換算） | 売買回数 | 平均の持ち高 |", "|---|---|---|---|---|---|---|---|"]
        for name in STRATEGIES:
            s = r["strategies"][name]
            L.append(f"| {name} | {s['return_pct']:+.1f}% | {s['cagr_pct']:+.1f}% | -{s['max_dd_pct']:.1f}% | {s['sharpe']} | "
                     f"{s['vs_hold_pct']:+.1f}% | {s['trades']} | {s['exposure_pct']}% |")
        L += ["", "期間ごとの損益:", "", "| 期間 | " + " | ".join(STRATEGIES) + " |", "|---|" + "---|" * len(STRATEGIES)]
        for label, a, b in periods:
            vals = [window_return(r, n, a, b) for n in STRATEGIES]
            if all(v is None for v in vals):
                continue
            L.append(f"| {label} | " + " | ".join("—" if v is None else f"{v:+.1f}%" for v in vals) + " |")
        L.append("")
    L += ["## 条件を変えても成り立つか", "",
          "騰落率を見る日数（14・28・56・90日）、上位の割合（33%・50%）、持つ日数（5・10日）を変えた16通り。", ""]
    for pair, rows in grids.items():
        if not rows:
            continue
        beat_ret = sum(1 for x in rows if x["return_pct"] > x["hold_return_pct"])
        beat_sh = sum(1 for x in rows if (x["sharpe"] or -9) > (x["hold_sharpe"] or -9))
        L += [f"### {pair}", "",
              f"16通りのうち、持ち続けた場合を損益で上回ったのは {beat_ret}通り、シャープで上回ったのは {beat_sh}通り。", "",
              "| 日数 | 上位 | 持つ日数 | 損益 | シャープ | 最大下落 | 持ち続けた場合の損益 |", "|---|---|---|---|---|---|---|"]
        for x in rows:
            L.append(f"| {x['lookback']} | {x['top_pct']}% | {x['hold']} | {x['return_pct']:+.1f}% | {x['sharpe']} | -{x['max_dd_pct']:.1f}% | {x['hold_return_pct']:+.1f}% |")
        L.append("")
    if windows:
        L += ["## 複数の銘柄をまとめた場合（3期間均等との比較）", "",
              "銘柄に当初同額を配り、その期間だけ運用した場合。3期間均等は、28・56・90日で別々に判定して持ち高を平均する。", "",
              "| 期間 | 銘柄 | 条件 | 損益 | 最大下落 | シャープ |", "|---|---|---|---|---|---|"]
        for w in windows:
            if not w["result"]:
                L.append(f"| {w['label']} | {w['pairs']} | 判定に必要な日数が足りない | | | |")
                continue
            for name, m in w["result"].items():
                L.append(f"| {w['label']} | {w['pairs']} | {name} | {m['return_pct']:+.1f}% | -{m['max_dd_pct']:.1f}% | {m['sharpe']} |")
        L.append("")
    L += ["## 読み方", "",
          "- シャープは、損益を値動きの荒さで割った数字。大きいほど、同じ荒さに対して成績が良い。",
          "- 「枚数換算」は、その通貨を持ち続けた人と比べて、通貨の枚数が何%多くなったか。通貨の枚数を増やすのが目的なら、ここがプラスかどうかを見る。",
          "- 現金で待つ時間が長いので、下落が小さくなるのは当然の面がある。上昇相場では持ち続けた場合に負けやすい。",
          "- 税金は入っていない。売買のたびに利益が確定するので、持ち続ける場合より税金の面で不利になる。"]
    return "\n".join(L) + "\n"
