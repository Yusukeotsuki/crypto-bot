"""Claude による PR #8（提案 009）の確かめ。検証用のブランチだけで使い、main には入れない。

Codex の関数（学習データの作り方、売買の再生）を部品として使い、次を計算する。
1. 表の再現（meta.study をそのまま実行）
2. モデルの設定や閾値を変えたときに、結果が保たれるか
3. 同じ頻度・同じ長さのかたまりで「でたらめに」選別した場合との比較
4. 5日の窓が重ならない標本での、採用・見送りの黒字率
"""

from __future__ import annotations

import json
import random
import traceback
from pathlib import Path

from cbot import momentum
from cbot.account import Account
from cbot.util import D, load_toml

from . import meta
from .allocation import replay, signals
from .downtrend import PAIRS, load_prices, quote
from .filters import END, START
from .rolling import FIRST

CUTS = [(t - START) // D for t in meta.FOLDS]
GROUPS = {"btc_eth": PAIRS, "xrp_doge": meta.ALT}


def train_profit(cfg, history, cutoff, rounds=40, leaves=7, min_leaf=40):
    """Codex と同じ学習データで、「利益が出る確率」のモデルだけを設定を変えて学習する。"""
    import lightgbm as lgb
    import numpy as np

    a = Account.fresh(cfg, cutoff)
    rate = cfg["costs"]["short_interest_daily_bps"] / 10000
    samples = []
    for p in PAIRS:
        fee = a.fee(p) + a.slip(p, None) + quote(1, 1e15, cfg)["ask"] - 1
        samples.extend(meta.examples(history[p], cutoff, fee, rate))
    x, y = map(np.asarray, zip(*samples, strict=True))
    model = lgb.train(
        {"objective": "binary", "num_threads": 1, "learning_rate": 0.05, "num_leaves": leaves,
         "min_data_in_leaf": min_leaf, "seed": 42, "verbosity": -1, "deterministic": True, "force_col_wise": True},
        lgb.Dataset(x, label=(y > 0).astype(int)), num_boost_round=rounds)
    return (lambda values: [float(v) for v in model.predict(np.asarray(values), num_threads=1)]), float((y > 0).mean()), len(y)


def prepare(rows):
    base = signals(rows, FIRST, 1)
    return base, [meta.vector(rows, i - 1, s, w) for i, (s, w) in enumerate(base, FIRST)]


def probabilities(x, models):
    out = []
    for a, b, (predict, _, _) in zip(CUTS[:-1], CUTS[1:], models, strict=True):
        out.extend(predict(x[a:b]))
    return out


def run(cfg, data, actions, scales=None):
    path = []
    st = replay(cfg, data, FIRST, actions, "dynamic", 1, scales=scales, record=path)
    folds = [momentum.metrics(path[a:b], path[a - 1] if a else 1.0)["return_pct"] for a, b in zip(CUTS[:-1], CUTS[1:])]
    return {"return_pct": st["return_pct"], "max_dd_pct": st["max_dd_pct"], "sharpe": st["sharpe"],
            "halted": st["halted"], "trades": st["trades"], "folds": folds}


def filtered(base, mask):
    return [(s, w) if keep else (0, 0) for (s, w), keep in zip(base, mask)]


def hit_rates(cfg, data, prep, masks):
    """候補（買い目標が正、または売り方向）の5日後の損益。全部と、5日ごとに間引いた重ならない標本。"""
    acc = Account.fresh(cfg, START)
    rate = cfg["costs"]["short_interest_daily_bps"] / 10000
    rows_out = []
    for p, rows in data.items():
        fee = acc.fee(p) + acc.slip(p, None) + (quote(1, 1e15, cfg)["ask"] - 1)
        base = prep[p][0]
        for k in range(len(rows) - FIRST - 4):
            s, w = base[k]
            if s == 0 or (s == 1 and not w):
                continue
            rows_out.append((k, bool(masks[p][k]), meta.outcome(rows, FIRST + k - 1, s, fee, rate)))

    def count(items):
        acc_, rej = [r for _, m, r in items if m], [r for _, m, r in items if not m]
        return {"accepted_n": len(acc_), "accepted_win": sum(r > 0 for r in acc_),
                "rejected_n": len(rej), "rejected_win": sum(r > 0 for r in rej)}

    return {"all": count(rows_out), "every5": [count([x for x in rows_out if x[0] % 5 == r]) for r in range(5)]}


def runs_mean(mask):
    lengths, n = [], 0
    for m in mask:
        if m:
            n += 1
        elif n:
            lengths.append(n)
            n = 0
    if n:
        lengths.append(n)
    return sum(lengths) / len(lengths) if lengths else 0.0


def block_mask(n, rate, block, rnd):
    out = []
    while len(out) < n:
        out.extend([rnd.random() < rate] * block)
    return out[:n]


def robustness(root):
    cfg = load_toml("config.toml")
    history = {p: load_prices(root, p) for p in PAIRS}
    data = {g: {p: meta.market(root, p, False) for p in pairs} for g, pairs in GROUPS.items()}
    prep = {g: {p: prepare(rows) for p, rows in d.items()} for g, d in data.items()}
    out = {"training": [], "base": {}, "grid": [], "thresholds": [], "random": {}}

    def evaluate(models, thr):
        res = {}
        for g, d in data.items():
            prob = {p: probabilities(prep[g][p][1], models) for p in d}
            masks = {p: [x >= thr for x in prob[p]] for p in d}
            res[g] = {"meta": run(cfg, d, {p: filtered(prep[g][p][0], masks[p]) for p in d}),
                      "hits": hit_rates(cfg, d, prep[g], masks),
                      "accept_share": {p: sum(masks[p]) / len(masks[p]) for p in d},
                      "run_length": {p: runs_mean(masks[p]) for p in d}}
        return res, masks

    base_models = [train_profit(cfg, history, t) for t in meta.FOLDS[:-1]]
    out["training"] = [(n, r) for _, r, n in base_models]
    for thr in (0.40, 0.45, 0.50, 0.55, 0.60):
        res, _ = evaluate(base_models, thr)
        out["thresholds"].append({"threshold": thr, **res})
        if thr == 0.50:
            out["base"] = res
    for g, d in data.items():
        out["base"][g]["dynamic"] = run(cfg, d, {p: prep[g][p][0] for p in d})
        share = out["base"][g]["accept_share"]
        n = len(next(iter(prep[g].values()))[0])
        out["base"][g]["dynamic_scaled_to_share"] = run(cfg, d, {p: prep[g][p][0] for p in d},
                                                        scales={p: [share[p]] * n for p in d})
        block = max(3, min(30, round(sum(out["base"][g]["run_length"].values()) / len(d))))
        draws = []
        for seed in range(300):
            rnd = random.Random(seed)
            masks = {p: block_mask(n, share[p], block, rnd) for p in d}
            r = run(cfg, d, {p: filtered(prep[g][p][0], masks[p]) for p in d})
            draws.append((r["return_pct"], r["max_dd_pct"], r["sharpe"]))
        out["random"][g] = {"block": block, "draws": draws}
    for rounds in (20, 40, 80):
        for leaves in (3, 7, 15):
            for min_leaf in (20, 40, 80):
                models = [train_profit(cfg, history, t, rounds, leaves, min_leaf) for t in meta.FOLDS[:-1]]
                res, _ = evaluate(models, 0.50)
                out["grid"].append({"rounds": rounds, "leaves": leaves, "min_leaf": min_leaf,
                                    **{g: {"meta": res[g]["meta"], "hits": res[g]["hits"]["all"],
                                           "accept_share": res[g]["accept_share"]} for g in res}})
    return out


def study_bitbank(root):
    """meta.study と同じ手順を、bitbank の2組だけで実行する（Bitstamp に届かない環境のための控え）。"""
    cfg = load_toml("config.toml")
    history = {p: load_prices(root, p) for p in PAIRS}
    results = {}
    for delay in (1, 2):
        models = [meta.train(cfg, history, t - (delay - 1) * D) for t in meta.FOLDS[:-1]]
        results[f"training_{delay}"] = [(n, r) for _, r, n in models]
        for pairs in (PAIRS, meta.ALT):
            key = "bitbank_" + pairs[0][:3]
            data = {p: meta.market(root, p, False) for p in pairs}
            inputs = {p: meta.plans(data[p], delay, models) for p in pairs}
            if delay == 1:
                acc = Account.fresh(cfg, START)
                costs = {p: acc.fee(p) + acc.slip(p, None) for p in pairs}
                results[key] = {"refs": momentum.portfolio_window(data, costs, START, END),
                                "diagnostics": meta.diagnostics(cfg, data, inputs)}
            for factor in [1, 2] if delay == 1 else [1]:
                label = "delay" if delay == 2 else "double" if factor == 2 else "normal"
                stats = {}
                for name in meta.NAMES:
                    path = []
                    stats[name] = replay(cfg, data, FIRST, {p: inputs[p][0][name] for p in pairs}, "dynamic", factor,
                                         scales={p: inputs[p][1][name] for p in pairs}, record=path)
                    i = (meta.FOLDS[-2] - START) // D
                    stats[name]["late"] = momentum.metrics(path[i:], path[i - 1])
                results[key][label] = stats
    return results


def main(root: Path, target: Path) -> None:
    result = {}
    from . import filters, rolling, trend_mix                  # 006・007・008 の再実行（数字の再現だけ）

    for name, fn in (("rolling", rolling.study), ("trend_mix", trend_mix.study), ("filters", filters.study)):
        try:
            result[name] = fn(root)
        except Exception:                                      # 途中で止まっても、分かったところまでを残す
            result[name] = {"error": traceback.format_exc()}
    target.write_text(json.dumps(result, ensure_ascii=False, default=lambda o: o.item() if hasattr(o, "item") else str(o)),
                      encoding="utf-8")
