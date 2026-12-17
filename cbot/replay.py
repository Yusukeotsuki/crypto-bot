"""判断の再現テスト。過去のシグナルを、当時の時点のデータだけで判断させ、その後の値動きで採点する。

- ケースには日付を入れない（判断する側が結果を調べたり、覚えていたりできないようにする）。
- 当時のニュースと板は再現できないので、ケースには含まれない。
- 採点は2通り：
    決まった形（比較口座と同じ損切り・利益確定・保有期限）での結果 …… 選ぶ力を見る
    判断した側が自分で決めた損切り・利益確定での結果 …… 計画の立て方を含めて見る
"""

from __future__ import annotations

import copy
import random
from bisect import bisect_left
from math import floor, log10, sqrt
from statistics import fmean, pstdev

from . import backtest as bt
from .account import Account, Reject
from .market import build
from .util import D, H, parse_iso_ms


def _sig(x, digits: int = 6):
    """有効数字で丸める（ファイルを小さくするため）。"""
    if not isinstance(x, (int, float)) or x == 0:
        return x
    return round(x, digits - 1 - floor(log10(abs(x))))


def _bars(bars: list, prefix: str) -> list:
    n = len(bars)
    return [[f"{prefix}-{n - i}", *(_sig(v) for v in b[:5])] for i, b in enumerate(bars)]


def _ind(ind: dict) -> dict:
    out = copy.deepcopy(ind)
    out.get("hourly", {}).pop("last_bar_start", None)          # 日付が分かる情報は渡さない
    out.pop("book", None)
    for part in ("daily", "hourly"):
        out[part] = {k: _sig(v) for k, v in out.get(part, {}).items()}
    for k in ("price", "bid", "ask"):
        out[k] = _sig(out[k], 7)
    return out


def select(signals: list[dict], since_ms: int, until_ms: int, n: int, seed: int, exclude: set = frozenset()) -> list[dict]:
    """exclude は (時刻, 銘柄, シグナルの名前) の集合。前の回で使ったものを外すために使う。"""
    pool = [s for s in signals if since_ms <= s["t"] < until_ms and (s.get("outcome") or {}).get("status") == "決済"
            and (s["time"], s["pair"], s["label"]) not in exclude]
    pool.sort(key=lambda s: (s["t"], s["pair"], s["id"]))
    if len(pool) < n:
        raise ValueError(f"採点できるシグナルが{len(pool)}件しかありません（{n}件必要）")
    return random.Random(seed).sample(pool, n)


def make_case(rp: bt.Replay, cfg: dict, sig: dict, same_hour: list[dict], cid: str) -> dict:
    T, pair = sig["t"], sig["pair"]
    tickers, fetched = rp.frame(T, held=(pair,))             # 保有中だけ対象に残っていた銘柄のシグナルもある
    market = build(fetched, cfg, T)
    m = market[pair]
    case = {
        "id": cid,
        "signal": {"label": sig["label"], "id": sig["id"], "direction": sig["direction"], "facts": sig["facts"]},
        "pair": pair, "short_allowed": sig["short_allowed"],
        **_ind(m["ind"]),
        "daily_bars": _bars(m["daily"][-30:], "D"),
        "hourly_bars": _bars(m["hourly"][-48:], "H"),
        "other_signals_same_hour": [{"pair": s["pair"], "label": s["label"], "direction": s["direction"]}
                                    for s in same_hour if s is not sig],
    }
    if pair != "btc_jpy" and "btc_jpy" in market:
        b = market["btc_jpy"]
        case["btc"] = {**_ind(b["ind"]), "daily_bars": _bars(b["daily"][-14:], "D")}
    case["market"] = {p: {"ret_24h_pct": x["ind"]["hourly"].get("ret_24h_pct"),
                          "ret_7d_pct": x["ind"]["daily"].get("ret_7d_pct"), "trend": x["ind"]["daily"].get("trend")}
                      for p, x in market.items() if p not in (pair, "btc_jpy")}
    return case


def bundle(key: list[dict], gap_ms: int, max_size: int, seed: int) -> list[list[str]]:
    """ケースを束に分ける。同じ束のケース同士は gap_ms 以上離す。

    あとの時点のケースに入っている過去のデータ（最長55日）が、前のケースの採点期間（10日）と重ならないようにするため。
    束の中の並びと束の順番は、時刻の順が分からないように混ぜる。
    """
    groups: list[list[dict]] = []
    for k in sorted(key, key=lambda k: k["t"]):
        for g in groups:
            if len(g) < max_size and k["t"] - g[-1]["t"] >= gap_ms:
                g.append(k)
                break
        else:
            groups.append([k])
    rnd = random.Random(seed)
    out = [[k["id"] for k in rnd.sample(g, len(g))] for g in groups]
    rnd.shuffle(out)
    return out


def build_cases(hist: dict, cfg: dict, defs: list[dict], start_ms: int, end_ms: int, since_ms: int,
                until_ms: int, n: int, seed: int, exclude: set = frozenset()) -> tuple[list[dict], list[dict], bt.Replay]:
    """戻り値: (判断する側に渡すケース, 採点用の対応表, 再現器)。対応表は判断する側に見せない。"""
    res = bt.run(hist, cfg, defs, start_ms, end_ms)
    picked = select(res["signals"], since_ms, until_ms, n, seed, exclude)
    by_hour: dict[int, list] = {}
    for s in res["signals"]:
        by_hour.setdefault(s["t"], []).append(s)
    rp = bt.Replay(hist, cfg)
    cases, key = [], []
    for i, s in enumerate(picked, 1):
        cid = f"c{i:03d}"
        cases.append(make_case(rp, cfg, s, by_hour[s["t"]], cid))
        key.append({"id": cid, "t": s["t"], "time": s["time"], "pair": s["pair"], "signal": s["id"],
                    "label": s["label"], "direction": s["direction"], "short_allowed": s["short_allowed"],
                    "std": s["outcome"]})
    return cases, key, rp


# ---------- 採点 ----------
def own_outcome(rp: bt.Replay, cfg: dict, T: int, pair: str, d: dict) -> dict:
    """判断した側が決めた損切り・利益確定で売買したらどうなったか。上限の確認と約定は本番と同じ模擬口座で行う。"""
    tickers, _ = rp.frame(T)
    t = tickers[pair]
    turnover = t["last"] * t["vol"]
    a = Account.fresh(cfg, T)
    side, stop, tp = d.get("side"), d.get("stop"), d.get("take_profit")
    try:
        plan = a.plan_open(pair, side, stop, d.get("risk_pct"), t, turnover, a.equity(tickers), tickers, tp)
    except Reject as e:
        return {"status": "実行せず", "reason": str(e)}
    except TypeError:
        return {"status": "実行せず", "reason": "損切りや利益確定の値が数字ではありません"}
    a.open(pair, side, plan, stop, tp, T, {})
    ts, bars = rp.h_ts[pair], rp.h[pair]
    i, deadline = bisect_left(ts, T), T + cfg["baseline"]["max_hold_days"] * D
    never = {"bid": float("inf"), "ask": float("-inf")}        # 現在値での判定は使わず、足だけで判定する
    trade = None
    while i < len(ts) and trade is None:
        if ts[i] >= deadline:
            tk, _ = rp.ticker(pair, ts[i])
            trade = a.market_close(pair, tk, tk["last"] * tk["vol"], ts[i], "保有期限")
            break
        ev = a.check_exits(pair, [bars[i]], never, turnover, ts[i] + H)
        trade = ev[0] if ev else None
        i += 1
    if trade is None:
        return {"status": "未決済"}
    return {"status": "決済", "side": side, "r": trade["r_multiple"], "why": trade["why"], "pnl": trade["pnl"],
            "pnl_pct": round(trade["pnl"] / a.s["start_equity"] * 100, 3), "risk_pct": plan["risk_pct"],
            "clamps": plan["clamps"], "hours": round((parse_iso_ms(trade["closed_at"]) - T) / H)}


def _stats(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0, "avg": None, "se": None, "win_pct": None}
    return {"n": len(xs), "avg": round(fmean(xs), 3),
            "se": round(pstdev(xs) / sqrt(len(xs)), 3) if len(xs) > 1 else None,
            "win_pct": round(sum(x > 0 for x in xs) / len(xs) * 100, 1)}


def _ranks(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks, i = [0.0] * len(xs), 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = fmean(rx), fmean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return round(num / den, 3) if den else None


def leaks(key: list[dict], batch_size: int = 1, groups: list[list[str]] | None = None) -> dict[str, str | None]:
    """同じ束で渡した別のケースに、このケースの「その後」が写っていたかどうか。

    あとの時点のケースには、それ以前の日足（その銘柄は30日、BTCは14日）が入っている。
    このケースの採点期間（10日）と重なっていれば、判断する側に結果の一部が見えていたことになる。
    束は groups（番号の一覧の一覧）で渡すか、番号順に batch_size 件ずつとみなす。
    """
    by_id = {k["id"]: k for k in key}
    member = {}
    if groups is not None:
        for g in groups:
            for cid in g:
                member[cid] = [by_id[x] for x in g if x in by_id]
    out = {}
    for i, k in enumerate(key):
        if groups is not None:
            group = member.get(k["id"], [])
        else:
            group = key[i // batch_size * batch_size:(i // batch_size + 1) * batch_size] if batch_size > 1 else []
        kind = None
        for j in group:
            gap = j["t"] - k["t"]
            if gap <= 0:
                continue
            if j["pair"] == k["pair"] and gap < 40 * D:
                kind = "同じ銘柄"
                break
            if gap < (40 if j["pair"] == "btc_jpy" else 24) * D:
                kind = "BTC"
        out[k["id"]] = kind
    return out


def score(rp: bt.Replay, cfg: dict, key: list[dict], decisions: list[dict], batch_size: int = 1,
          groups: list[list[str]] | None = None) -> dict:
    by_id = {d.get("id"): d for d in decisions if isinstance(d, dict)}
    leak = leaks(key, batch_size, groups)
    rows = []
    for k in key:
        d = by_id.get(k["id"])
        row = {"id": k["id"], "time": k["time"], "pair": k["pair"], "signal": k["label"],
               "direction": k["direction"], "std_r": k["std"]["r"], "std_why": k["std"]["why"],
               "action": None, "side": None, "score": None, "reason": None, "own": None, "taken_std_r": None,
               "leak": leak[k["id"]]}
        if d is None:
            row["action"] = "判断なし"
        else:
            row["score"] = d.get("score") if isinstance(d.get("score"), (int, float)) else None
            row["reason"] = d.get("reason")
            if d.get("action") == "open" and d.get("side") in ("long", "short"):
                row["action"], row["side"] = "open", d["side"]
                row["own"] = own_outcome(rp, cfg, k["t"], k["pair"], d)
                same = (d["side"] == "long") == (k["direction"] == "up")
                if same:
                    row["taken_std_r"] = k["std"]["r"]
                else:                                           # シグナルと逆向きに建てた場合は、その向きで採点し直す
                    tickers, fetched = rp.frame(k["t"], held=(k["pair"],))
                    o = bt.signal_outcome(rp, {"type": "level_break", "pair": k["pair"], "short_allowed": k["short_allowed"],
                                               "direction": "up" if d["side"] == "long" else "down"},
                                          k["t"], build(fetched, cfg, k["t"]), tickers, cfg)
                    row["taken_std_r"] = o.get("r") if o else None
            else:
                row["action"] = "skip"
        rows.append(row)

    opened = [r for r in rows if r["action"] == "open"]
    executed = [r for r in opened if (r["own"] or {}).get("status") == "決済"]
    skipped = [r for r in rows if r["action"] == "skip"]
    scored = [r for r in rows if r["score"] is not None]
    thirds = {}
    if len(scored) >= 9:
        s = sorted(scored, key=lambda r: r["score"])
        a, b = len(s) // 3, len(s) * 2 // 3
        thirds = {"低い3分の1": _stats([r["std_r"] for r in s[:a]]), "中間": _stats([r["std_r"] for r in s[a:b]]),
                  "高い3分の1": _stats([r["std_r"] for r in s[b:]])}
    summary = {
        "cases": len(rows),
        "counts": {"買い": sum(r["side"] == "long" for r in opened), "空売り": sum(r["side"] == "short" for r in opened),
                   "見送り": len(skipped), "判断なし": sum(r["action"] == "判断なし" for r in rows),
                   "上限などで実行されず": len(opened) - len(executed)},
        "std_all": _stats([r["std_r"] for r in rows]),
        "std_taken": _stats([r["taken_std_r"] for r in opened if r["taken_std_r"] is not None]),
        "std_skipped": _stats([r["std_r"] for r in skipped]),
        "own_r": _stats([r["own"]["r"] for r in executed if r["own"]["r"] is not None]),
        "own_pnl_pct": _stats([r["own"]["pnl_pct"] for r in executed]),
        "own_exit": {w: sum(r["own"]["why"] == w for r in executed) for w in ("損切り", "利益確定", "保有期限")},
        "score_spearman": spearman([r["score"] for r in scored], [r["std_r"] for r in scored]),
        "score_thirds": thirds,
        "by_signal": {},
        "leak": {},
    }
    for name, f in (("重なりなし", lambda r: r["leak"] is None), ("重なりあり", lambda r: r["leak"] is not None)):
        sub = [r for r in rows if f(r)]
        sc = [r for r in sub if r["score"] is not None]
        summary["leak"][name] = {
            "件数": len(sub),
            "全部": _stats([r["std_r"] for r in sub]),
            "建てた": _stats([r["taken_std_r"] for r in sub if r["action"] == "open" and r["taken_std_r"] is not None]),
            "見送った": _stats([r["std_r"] for r in sub if r["action"] == "skip"]),
            "点数との順位相関": spearman([r["score"] for r in sc], [r["std_r"] for r in sc]),
        }
    for label in sorted({r["signal"] for r in rows}):
        sub = [r for r in rows if r["signal"] == label]
        summary["by_signal"][label] = {"件数": len(sub), "建てた": sum(r["action"] == "open" for r in sub),
                                       "全部の平均R": _stats([r["std_r"] for r in sub])["avg"],
                                       "建てた分の平均R": _stats([r["taken_std_r"] for r in sub if r["taken_std_r"] is not None])["avg"]}
    return {"summary": summary, "rows": rows}


def to_markdown(res: dict, meta: dict) -> str:
    s, rows = res["summary"], res["rows"]
    f = lambda st: "—" if not st["n"] else f"{st['avg']:+.3f}R（{st['n']}件、勝率{st['win_pct']}%、誤差の目安 ±{st['se']}）"
    c = s["counts"]
    L = ["# 判断の再現テスト", "",
         f"対象: {meta['since']} 〜 {meta['until']} に出たシグナルから無作為に選んだ {s['cases']}件。",
         "当時の時点のデータだけ（日付は伏せる）を、結果を知らない別の Claude に渡して判断させ、その後の値動きで採点した。", "",
         "**当時のニュースと板は再現できないので、本番の判断とは条件が違う。件数も少なく、大きな差しか見分けられない。**", "",
         "## 判断の内訳", "",
         f"買い {c['買い']}件、空売り {c['空売り']}件、見送り {c['見送り']}件"
         + (f"、判断なし {c['判断なし']}件" if c["判断なし"] else "")
         + (f"（うち上限などで実行されなかったもの {c['上限などで実行されず']}件）" if c["上限などで実行されず"] else "") + "。", "",
         "## 選ぶ力（決まった形での結果）", "",
         "シグナルの向きに、決まった形（損切り＝日足の値幅の2倍、利益確定＝4倍、最長10日）で売買した場合の結果。"
         "R は「損切りに当たったときの損」を1とした単位。コスト込み。", "",
         "| | 平均 |", "|---|---|",
         f"| 全部を機械的に売買 | {f(s['std_all'])} |",
         f"| Claude が建てたもの | {f(s['std_taken'])} |",
         f"| Claude が見送ったもの | {f(s['std_skipped'])} |", "",
         "## Claude 自身の計画での結果", "",
         "Claude が自分で決めた損切り・利益確定・量で売買した場合（最長10日で手仕舞い）。", "",
         f"- 1回あたり: {f(s['own_r'])}",
         f"- 資産に対する損益（1回あたり）: " + ("—" if not s["own_pnl_pct"]["n"] else f"{s['own_pnl_pct']['avg']:+.3f}%（誤差の目安 ±{s['own_pnl_pct']['se']}）"),
         "- 決済の理由: " + "、".join(f"{k} {v}件" for k, v in s["own_exit"].items()), "",
         "## 確信度と結果の関係", "",
         f"Claude が付けた点数（0〜100）と、決まった形での結果の順位相関: {s['score_spearman']}"
         "（+1 に近いほど、点数が高いものほど結果が良い。0 なら無関係）", ""]
    if s["score_thirds"]:
        L += ["| 点数 | 平均 |", "|---|---|"] + [f"| {k} | {f(v)} |" for k, v in s["score_thirds"].items()] + [""]
    lk = s.get("leak", {})
    if lk and lk["重なりあり"]["件数"]:
        L += ["## ケース同士の重なり（結果の一部が見えていた可能性）", "",
              "ケースは数件ずつ束にして渡した。同じ束の中に、あとの時点のケースがあると、その日足に"
              "「このケースのその後の値動き」が写ってしまう。該当するものを分けて集計した。", "",
              "| | 件数 | 全部を機械的に | Claude が建てた | Claude が見送った | 点数との順位相関 |", "|---|---|---|---|---|---|"]
        for name, v in lk.items():
            L.append(f"| {name} | {v['件数']} | {f(v['全部'])} | {f(v['建てた'])} | {f(v['見送った'])} | {v['点数との順位相関']} |")
        L.append("")
    L += ["## シグナルの種類ごと", "", "| シグナル | 件数 | 建てた | 全部の平均R | 建てた分の平均R |", "|---|---|---|---|---|"]
    for k, v in s["by_signal"].items():
        L.append(f"| {k} | {v['件数']} | {v['建てた']} | {v['全部の平均R']} | {v['建てた分の平均R']} |")
    L += ["", "## 1件ごと", "", "| 番号 | 時刻 | 銘柄 | シグナル | 向き | 判断 | 点数 | 決まった形 | 自分の計画 | 重なり |", "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        act = {"open": "買い" if r["side"] == "long" else "空売り", "skip": "見送り"}.get(r["action"], r["action"])
        own = r["own"]
        own_s = "" if not own else (f"{own['r']:+.2f}R {own['why']}" if own["status"] == "決済" else own["status"])
        L.append(f"| {r['id']} | {r['time'][:16].replace('T', ' ')} | {r['pair']} | {r['signal']} | "
                 f"{'上' if r['direction'] == 'up' else '下'} | {act} | {r['score'] if r['score'] is not None else ''} | "
                 f"{r['std_r']:+.2f}R {r['std_why']} | {own_s} | {r['leak'] or ''} |")
    L += ["", "## 前提と限界", ""] + [f"- {n}" for n in meta["notes"]]
    return "\n".join(L) + "\n"
