"""前向きの比較（BTC・ETH）。決めた日から先の確定した日足だけで、いくつかのルールを同じ条件で並べる。

- 状態を持たない。毎回、開始日からの確定日足を再生して成績を出す。
- 判定は前日の終値まで、売買は当日の始値。売買のコストと空売りの金利を引く。実際の発注はしない。
- ルールは開始日に固定する。機械学習のモデルも開始日に1回だけ学習して保存し、以後は変えない。
- 口座や Claude の判断には使わない。

ルールの出どころは research/proposals/005（買い・空売り・現金の切り替え）、008（出来高）、009（機械学習）。
ここにあるのは、それを別に書き起こして固定したもの。研究用のスクリプトが変わっても、この比較のルールは変わらない。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from statistics import fmean, pstdev

from . import momentum
from .util import D

START = "2026-12-18"                    # この日（UTC の日足）の始値から
PAIRS = ("btc_jpy", "eth_jpy")
REVIEW_DAYS = (30, 60, 90)              # 途中の見直しの目安。90日だけで採用は決めない
NEED = 460                              # 判定に必要な、開始日より前の日足の本数（90 + 365 + 4 に余裕）
STOP, BAND, HALT = 0.05, 0.05, 0.30     # 空売りの損切り、買いの調整幅（買い枠に対する割合）、口座の停止

# 名前: (買い枠, 売り枠, 上向きのときだけ買うか, 追加の条件)。枠は1銘柄あたり、資産に対する割合
RULES = {
    "dynamic": (0.30, 0.10, True, None),
    "size": (0.30, 0.10, False, None),
    "volume": (0.30, 0.10, True, "volume"),
    "meta": (0.30, 0.10, True, "meta"),
}
LABELS = {
    "dynamic": "基準：上向きなら買い、下向きなら空売り",
    "size": "上向きの条件なしで買う",
    "volume": "基準＋出来高（値上がり中に出来高が減っていたら買いを半分）",
    "meta": "基準＋機械学習（利益の確率が50%未満の日は現金）",
}
# 機械学習の設定（提案 009 と同じ。開始後は変えない）
MODEL = {"rounds": 40, "num_leaves": 7, "min_data_in_leaf": 40, "learning_rate": 0.05, "threshold": 0.5,
         "days": 730, "horizon": 5, "seed": 42}


def day_ms(text: str) -> int:
    return int(datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


def day_text(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d")


def friction(cfg: dict) -> dict:
    """{銘柄: (通常の片道コスト, 売買が薄い日の片道コスト)}。手数料 + 約定のずれ + 売値と買値の差の半分。"""
    c, bt = cfg["costs"], cfg.get("backtest", {})
    out = {}
    for p in PAIRS:
        fee = c.get("taker_fee_bps_override", {}).get(p, c["taker_fee_bps"])
        out[p] = ((fee + c["slippage_bps"] + bt.get("spread_bps", 0) / 2) / 10_000,
                  (fee + c["slippage_bps_thin"] + bt.get("spread_bps_thin", 0) / 2) / 10_000)
    return out


# ---- 判定の材料 ----

def features(bars: list, i: int) -> tuple:
    """i 日の終値までで計算する。7日・28日の騰落率、30日の値動きの荒さ、出来高（7日平均÷30日平均−1）。"""
    if i < 30:
        raise ValueError("履歴不足")
    c = bars[i][3]
    return (c / bars[i - 7][3] - 1,
            c / bars[i - 28][3] - 1,
            pstdev(bars[k][3] / bars[k - 1][3] - 1 for k in range(i - 29, i + 1)),
            fmean(b[4] for b in bars[i - 6:i + 1]) / fmean(b[4] for b in bars[i - 29:i + 1]) - 1)


def vector(bars: list, i: int, side: int, weight: float) -> tuple:
    """機械学習に渡す7つの値。features の4つ、向き、3期間均等の割合、200日平均からの離れ。"""
    return (*features(bars, i), side, weight, bars[i][3] / fmean(b[3] for b in bars[i - 199:i + 1]) - 1)


def outcome(bars: list, j: int, side: int, fee: float, rate: float) -> float:
    """j 日の終値で判定し、翌日の始値で建てて5日目の終値で手仕舞った場合の損益（コスト込み）。空売りは5%上で損切り。"""
    entry, exit_px, days = bars[j + 1][0], bars[j + 5][3], 5
    if side == -1:
        for k in range(1, 6):
            o, h = bars[j + k][0], bars[j + k][1]
            if h >= entry * (1 + STOP):
                exit_px = max(o, entry * (1 + STOP))
                days = k - 1 if o >= entry * (1 + STOP) else k
                break
    ratio = exit_px / entry
    return side * (ratio - 1) - fee * (1 + ratio) - (rate * days if side == -1 else 0)


def base_signals(bars: list) -> tuple[list, list]:
    """各日の終値時点での (向き, 3期間均等の割合)。"""
    closes = [b[3] for b in bars]
    return momentum.regime_on(closes), momentum.ensemble_weights(closes)


def training_set(bars_by_pair: dict, cutoff_ms: int, fric: dict, rate: float) -> tuple[list, list]:
    """cutoff より前に結果が確定した売買候補だけを集める。銘柄ごとに直近 MODEL['days'] 日ぶん。"""
    xs, ys = [], []
    span, hz = MODEL["days"], MODEL["horizon"]
    for p in PAIRS:
        hist = [b for b in bars_by_pair[p] if b[5] < cutoff_ms]
        if len(hist) < NEED + span + hz or hist[-1][5] != cutoff_ms - D:
            raise ValueError(f"{p}: 学習に必要な日足が足りない（{len(hist)}本）")
        reg, w = base_signals(hist)
        for j in range(len(hist) - span - hz, len(hist) - hz):
            side = reg[j]
            if side == -1 or (side == 1 and w[j] > 0):
                xs.append(vector(hist, j, side, w[j]))
                ys.append(outcome(hist, j, side, fric[p][0], rate))
    return xs, ys


def train(xs: list, ys: list):
    """「5日後に利益が出るか」の分類。設定は固定。"""
    import lightgbm as lgb
    import numpy as np

    y = np.asarray(ys)
    return lgb.train(
        {"objective": "binary", "num_threads": 1, "learning_rate": MODEL["learning_rate"],
         "num_leaves": MODEL["num_leaves"], "min_data_in_leaf": MODEL["min_data_in_leaf"], "seed": MODEL["seed"],
         "verbosity": -1, "deterministic": True, "force_col_wise": True},
        lgb.Dataset(np.asarray(xs), label=(y > 0).astype(int)), num_boost_round=MODEL["rounds"])


def model_text(model) -> str:
    return model.model_to_string()


def load_model(text: str):
    import lightgbm as lgb

    return lgb.Booster(model_str=text)


def predict(model, vectors: list) -> list[float]:
    import numpy as np

    if not vectors:
        return []
    return [float(v) for v in model.predict(np.asarray(vectors), num_threads=1)]


def decide(bars: list, js: list[int], extra: str | None, models: list | None = None) -> list[tuple]:
    """js の各日の終値で決める (向き, 割合)。翌日の始値で使う。

    models は [(その日以降に使い始める時刻, モデル)]。翌日の始値の時刻で、いちばん新しいものを選ぶ。
    """
    reg, w = base_signals(bars)
    out = [(reg[j], w[j]) for j in js]
    if any(s is None or x is None for s, x in out):
        raise ValueError("判定に必要な日足が足りない")
    if extra == "volume":
        feats = [features(bars, j) for j in js]
        out = [(s, x / 2 if f[0] > 0 and f[3] < 0 else x) for (s, x), f in zip(out, feats)]
    elif extra == "meta":
        if not models:
            raise ValueError("機械学習のモデルがない")
        vecs = [vector(bars, j, s, x) for j, (s, x) in zip(js, out)]
        prob = [None] * len(js)
        for n, (since, model) in enumerate(models):
            until = models[n + 1][0] if n + 1 < len(models) else None
            idx = [k for k, j in enumerate(js) if bars[j][5] + D >= since and (until is None or bars[j][5] + D < until)]
            for k, pr in zip(idx, predict(model, [vecs[k] for k in idx])):
                prob[k] = pr
        if any(pr is None for pr in prob):
            raise ValueError("モデルを使い始める前の日が含まれている")
        out = [(s, x) if pr >= MODEL["threshold"] else (0, 0) for (s, x), pr in zip(out, prob)]
    return out


# ---- 売買の再生 ----

def engine(bars: dict, first: int, decisions: dict, fric: dict, buy: float, sell: float, gate: bool, *,
           interest: float = 0.0004, thin_turnover: float = 1e8, finalize: bool = True, cost_mult: float = 1.0) -> dict:
    """decisions[銘柄][k] = first + k 日目の始値で使う (向き, 割合)。元手は銘柄で共有し、1.0 から始める。

    finalize=False なら最終日に手仕舞わず、持ったまま終値で評価する（運用中の途中経過用）。
    """
    pairs = list(bars)
    n = len(bars[pairs[0]])
    if any(len(bars[p]) != n for p in pairs) or any(len(decisions[p]) != n - first for p in pairs):
        raise ValueError("日足と判定の数がそろっていない")
    cash, peak = 1.0, 1.0
    units, shorts = {p: 0.0 for p in pairs}, {}               # shorts: {銘柄: (数量, 建値)}
    path, trades, stops, paid, halted = [], 0, 0, 0.0, False

    def value(px: dict) -> float:
        return cash + sum(units[p] * px[p] for p in pairs) + sum(q * (e - px[p]) for p, (q, e) in shorts.items())

    def cover(p: str, price: float) -> None:
        nonlocal cash, trades, paid
        q, e = shorts.pop(p)
        cost = q * price * f[p]
        cash += q * (e - price) - cost
        paid += cost
        trades += 1

    for k, i in enumerate(range(first, n)):
        o = {p: bars[p][i][0] for p in pairs}
        c = {p: bars[p][i][3] for p in pairs}
        f = {}
        for p in pairs:
            prev = bars[p][i - 1]
            normal, thin = fric[p]
            f[p] = (thin if prev[3] * prev[4] < thin_turnover else normal) * cost_mult
        equity = value(o)                                     # きょうの売買量は、始値での資産を基準に決める
        halted |= equity <= peak * (1 - HALT)
        held = set(shorts)
        for p in pairs:
            state, weight = decisions[p][k]
            if p in shorts:
                gap = o[p] >= shorts[p][1] * (1 + STOP)
                if gap or state != -1 or halted:
                    cover(p, o[p])
                    stops += int(gap)
            target = 0.0 if halted or (gate and state != 1) else buy * weight * equity
            diff = target - units[p] * o[p]
            if abs(diff) > BAND * buy * equity or (not target and units[p]):
                cost = abs(diff) * f[p]
                cash -= diff + cost
                paid += cost
                units[p] = target / o[p]
                trades += 1
            if sell and not halted and state == -1 and p not in held:
                shorts[p] = (sell * equity / o[p], o[p])
                cost = sell * equity * f[p]
                cash -= cost
                paid += cost
                trades += 1
        for p, (q, e) in list(shorts.items()):                # 日中：金利と損切り
            fee = q * e * interest * cost_mult
            cash -= fee
            paid += fee
            if bars[p][i][1] >= e * (1 + STOP):
                cover(p, e * (1 + STOP))
                stops += 1
        nav = value(c)
        peak = max(peak, nav)
        halted |= nav <= peak * (1 - HALT)
        if halted or (finalize and i == n - 1):
            for p in list(shorts):
                cover(p, c[p])
            for p in pairs:
                if units[p]:
                    cost = units[p] * c[p] * f[p]
                    cash += units[p] * c[p] - cost
                    paid += cost
                    units[p] = 0.0
                    trades += 1
        path.append(value(c))
    last = {p: bars[p][-1][3] for p in pairs}
    total = path[-1] if path else 1.0
    return {"path": path, "trades": trades, "stops": stops, "halted": halted, "cost_pct": paid * 100,
            "positions": {p: {"long_pct": units[p] * last[p] / total * 100,
                              "short_pct": shorts[p][0] * last[p] / total * 100 if p in shorts else 0.0,
                              "short_entry": shorts[p][1] if p in shorts else None} for p in pairs}}


def aligned(bars_by_pair: dict, since_ms: int) -> dict | None:
    """since 以降の日足を取り出す。日付が連続し、銘柄間でそろっていなければ None。"""
    out = {}
    for p in PAIRS:
        rows = [b for b in bars_by_pair.get(p, []) if b[5] >= since_ms]
        if not rows or rows[0][5] != since_ms or any(b[5] != since_ms + i * D for i, b in enumerate(rows)):
            return None
        if any(not (x > 0) for b in rows for x in b[:5]):
            return None
        out[p] = rows
    if len({len(v) for v in out.values()}) != 1:
        return None
    return out


def run_rules(data: dict, first: int, cfg: dict, models: list | None, *, finalize: bool, names=None) -> dict:
    """data（そろった日足）で、first 日目からルールを再生する。"""
    fric = friction(cfg)
    c = cfg["costs"]
    n = len(data[PAIRS[0]])
    js = list(range(first - 1, n - 1))                         # 判定に使う日（前日の終値）
    out = {}
    for name in names or RULES:
        buy, sell, gate, extra = RULES[name]
        if extra == "meta" and not models:
            out[name] = {"error": "機械学習のモデルがまだない"}
            continue
        try:
            dec = {p: decide(data[p], js, extra, models) for p in PAIRS}
            r = engine(data, first, dec, fric, buy, sell, gate, finalize=finalize,
                       interest=c["short_interest_daily_bps"] / 10_000, thin_turnover=c["thin_turnover_jpy"])
        except Exception as e:                                 # 1つのルールの失敗で、ほかを止めない
            out[name] = {"error": f"{type(e).__name__}: {e}"}
            continue
        out[name] = {**summarize(r["path"]), "final": r["path"][-1], "trades": r["trades"], "stops": r["stops"],
                     "halted": r["halted"], "cost_pct": round(r["cost_pct"], 3), "positions": r["positions"],
                     "path": r["path"]}
    return out


def summarize(path: list[float]) -> dict:
    """損益と最大下落。日数が少なくても出す（始めたばかりの口座でも表にできるように）。"""
    peak, dd = 1.0, 0.0
    for v in path:
        peak = max(peak, v)
        dd = max(dd, 1 - v / peak)
    m = momentum.metrics(path) if len(path) >= 2 else {}
    return {"return_pct": round((path[-1] - 1) * 100, 2) if path else 0.0, "max_dd_pct": round(dd * 100, 2),
            "sharpe": m.get("sharpe")}


def next_targets(data: dict, models: list | None) -> dict:
    """いちばん新しい確定日足で決まる、次の始値での予定。{ルール: {銘柄: (買いの割合%, 空売りするか)}}"""
    n = len(data[PAIRS[0]])
    out = {}
    for name, (buy, sell, gate, extra) in RULES.items():
        if extra == "meta" and not models:
            continue
        try:
            row = {}
            for p in PAIRS:
                state, weight = decide(data[p], [n - 1], extra, models)[0]
                long_pct = 0.0 if (gate and state != 1) else buy * weight * 100
                row[p] = {"long_pct": round(long_pct, 1), "short": bool(sell and state == -1)}
            out[name] = row
        except Exception as e:
            out[name] = {"error": f"{type(e).__name__}: {e}"}
    return out


def years_needed(now_ms: int, have_model: bool, start: str = START) -> list[str]:
    """取りにいく日足の年。モデルがまだないときは、学習に使うぶんまでさかのぼる。"""
    back = NEED + 5 + (0 if have_model else MODEL["days"] + MODEL["horizon"] + 5)
    first = datetime.fromtimestamp((day_ms(start) - back * D) / 1000, timezone.utc).year
    return [str(y) for y in range(first, datetime.fromtimestamp(now_ms / 1000, timezone.utc).year + 1)]


def evaluate(bars_by_pair: dict, cfg: dict, model_str: str | None, start: str = START) -> dict:
    """確定した日足から、開始日以降の成績と、次の始値での予定を出す。

    戻り値の "model_text" は、今回あらたに学習したときだけ入る（呼び出し側が保存して、次からそれを渡す）。
    """
    start_ms = day_ms(start)
    last = min(bars_by_pair[p][-1][5] for p in PAIRS if bars_by_pair.get(p)) if all(bars_by_pair.get(p) for p in PAIRS) else None
    out = {"start": start, "pairs": list(PAIRS), "labels": LABELS, "review_days": list(REVIEW_DAYS)}
    if last is None:
        return {**out, "status": "日足が取れていない"}
    out["last_bar"] = day_text(last)
    if last < start_ms - D:
        return {**out, "status": "開始待ち"}

    # 機械学習のモデル。開始日の前日までの日足で1回だけ学習し、以後は保存したものを使う
    models, info = None, {}
    try:
        if model_str:
            models = [(start_ms, load_model(model_str))]
        else:
            fric, rate = friction(cfg), cfg["costs"]["short_interest_daily_bps"] / 10_000
            xs, ys = training_set(bars_by_pair, start_ms, fric, rate)
            model = train(xs, ys)
            out["model_text"] = model_text(model)
            models = [(start_ms, model)]
            info = {"samples": len(ys), "profitable_share": round(sum(y > 0 for y in ys) / len(ys), 4),
                    "trained_through": day_text(start_ms - D)}
    except Exception as e:
        info = {"error": f"{type(e).__name__}: {e}"}
    out["model"] = info

    # 新しい方の端を、全銘柄がそろっている日までに切ってから、連続しているかを確かめる
    data = aligned({p: [b for b in bars_by_pair[p] if b[5] <= last] for p in PAIRS}, start_ms - NEED * D)
    if data is None:
        return {**out, "status": "日足が欠けている"}
    n = len(data[PAIRS[0]])
    out["bars_sha256"] = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]
    out["next"] = next_targets(data, models)
    out["next_day"] = day_text(last + D)
    if last < start_ms:
        return {**out, "status": "開始（最初の成績は、開始日の日足が確定してから）", "days": 0}
    first = NEED
    rules = run_rules(data, first, cfg, models, finalize=False)
    series = {"days": [day_text(b[5]) for b in data[PAIRS[0]][first:]]}
    for name, r in rules.items():
        if "path" in r:
            series[name] = [round(x, 6) for x in r.pop("path")]
    costs = {p: friction(cfg)[p][0] - cfg.get("backtest", {}).get("spread_bps", 0) / 2 / 10_000 for p in PAIRS}
    refs = momentum.portfolio_window({p: bars_by_pair[p] for p in PAIRS}, costs, start_ms, last + D)
    return {**out, "status": "稼働中", "days": n - first, "rules": rules, "series": series,
            "refs": {k: {x: v[x] for x in ("return_pct", "max_dd_pct")} for k, v in (refs or {}).items()
                     if "return_pct" in v}}                     # 参考の行は、2日ぶんたまってから出る


def backcheck(bars_by_pair: dict, cfg: dict, start: str = "2024-05-01", end: str = "2026-12-01",
              folds=("2024-05-01", "2025-01-01", "2026-01-01")) -> dict:
    """研究と同じ期間・同じ区切りで再生して、数字が研究の表と合うかを見る（固定した計算の確かめ用）。"""
    start_ms, end_ms = day_ms(start), day_ms(end)
    cut = {p: [b for b in bars_by_pair[p] if b[5] < end_ms] for p in PAIRS}
    data = aligned(cut, start_ms - NEED * D)
    if data is None:
        return {"error": "日足が欠けている"}
    fric, rate = friction(cfg), cfg["costs"]["short_interest_daily_bps"] / 10_000
    models, training = [], []
    try:
        for f in folds:
            xs, ys = training_set(cut, day_ms(f), fric, rate)
            models.append((day_ms(f), train(xs, ys)))
            training.append({"from": f, "samples": len(ys), "profitable_share": round(sum(y > 0 for y in ys) / len(ys), 4)})
    except Exception as e:
        models, training = None, [{"error": f"{type(e).__name__}: {e}"}]
    rules = run_rules(data, NEED, cfg, models, finalize=True)
    for r in rules.values():
        if "path" in r:                                        # 研究の表と同じ丸め方（小数第1位）で比べる
            m = momentum.metrics(r.pop("path"))
            r.update({k: m[k] for k in ("return_pct", "max_dd_pct", "sharpe")})
        r.pop("positions", None)
    return {"start": start, "end": day_text(end_ms - D), "training": training, "rules": rules}

