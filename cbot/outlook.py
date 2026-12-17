"""毎朝の相場観。Claude が書いた outlook/YYYY-MM-DD.json を読み、形を確かめ、後から答え合わせをする。

書くのは Claude（手順は OUTLOOK.md）。ここは「読む・確かめる・採点する・表示する」だけで、相場観そのものは作らない。
答え合わせは、相場観に必ず添える4つの予想（BTC・ETH の1日後と7日後の向き）を、確定した日足でコードが機械的に採点する。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .util import D, H, parse_iso_ms

REGIMES = ("上昇", "下落", "もみ合い")
STANCES = ("買い中心", "空売りも可", "現金で待つ", "両にらみ")
DIRECTIONS = ("上", "下", "横ばい")
CALLS = (("btc_jpy", 1), ("btc_jpy", 7), ("eth_jpy", 1), ("eth_jpy", 7))    # 毎回、この4つを必ず書く
FLAT_PCT = {1: 1.0, 7: 3.0}             # この幅（%）以内の動きは「横ばい」
LATE_HOURS = 6                          # 日足の確定からこれ以上たって書かれた予想は採点しない（値動きを見てから書けるため）
STALE_HOURS = 36                        # これより古い相場観は「古い」と表示する
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _day_ms(text: str) -> int:
    return int(datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


def validate(o) -> list[str]:
    """形の確認。問題があれば、その一覧を返す（空なら問題なし）。"""
    if not isinstance(o, dict):
        return ["全体が辞書ではない"]
    e = []
    for key in ("date", "ref_bar"):
        if not isinstance(o.get(key), str) or not DATE.match(o[key]):
            e.append(f"{key} が YYYY-MM-DD ではない")
    try:
        parse_iso_ms(o["written_at"])
    except Exception:
        e.append("written_at が読めない")
    if o.get("regime") not in REGIMES:
        e.append(f"regime は {REGIMES} のどれか")
    if o.get("stance") not in STANCES:
        e.append(f"stance は {STANCES} のどれか")
    c = o.get("confidence")
    if not isinstance(c, (int, float)) or isinstance(c, bool) or not 0 <= c <= 1:
        e.append("confidence は0〜1の数")
    if not isinstance(o.get("summary"), str) or not o["summary"].strip():
        e.append("summary がない")
    hyps = o.get("hypotheses")
    if not isinstance(hyps, list) or not hyps:
        e.append("hypotheses が1つもない")
    else:
        for n, h in enumerate(hyps):
            if not isinstance(h, dict) or any(not isinstance(h.get(k), str) or not h[k].strip()
                                              for k in ("id", "claim", "basis", "invalidated_if")):
                e.append(f"hypotheses[{n}] に id・claim・basis・invalidated_if がそろっていない")
    calls = o.get("calls")
    if not isinstance(calls, list):
        e.append("calls がない")
    else:
        got = {}
        for n, x in enumerate(calls):
            if not isinstance(x, dict) or x.get("direction") not in DIRECTIONS:
                e.append(f"calls[{n}] の direction は {DIRECTIONS} のどれか")
                continue
            got[(x.get("pair"), x.get("horizon_days"))] = x["direction"]
        if set(got) != set(CALLS) or len(calls) != len(CALLS):
            e.append("calls は BTC・ETH の1日後と7日後の4つを、ちょうど1つずつ")
    return e


def load_all(root: Path = Path("outlook")) -> list[dict]:
    """[{"file", "data", "errors"}] を日付順で。読めないファイルも、理由つきで残す。"""
    out = []
    for path in sorted(Path(root).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            errors = validate(data)
            if not errors and data["date"] != path.stem:
                errors = ["ファイル名と date が合っていない"]
        except Exception as ex:
            data, errors = None, [f"読めない（{type(ex).__name__}）"]
        out.append({"file": path.name, "data": data, "errors": errors})
    return out


def latest(items: list[dict], now_ms: int) -> dict | None:
    """いちばん新しい、形の正しい相場観。{"data", "age_hours", "stale"}"""
    good = [x["data"] for x in items if not x["errors"]]
    if not good:
        return None
    o = max(good, key=lambda d: (d["date"], d["written_at"]))
    age = (now_ms - parse_iso_ms(o["written_at"])) / H
    return {"data": o, "age_hours": round(age, 1), "stale": age > STALE_HOURS}


def _direction(ret_pct: float, horizon: int) -> str:
    flat = FLAT_PCT[horizon]
    return "上" if ret_pct > flat else "下" if ret_pct < -flat else "横ばい"


def score(items: list[dict], daily: dict) -> dict:
    """予想の答え合わせ。daily は {銘柄: 確定した日足}。

    比べる相手は2つ：いつも「横ばい」と言う場合と、「直前の同じ日数と同じ向き」と言う場合。
    """
    closes = {p: {b[5]: b[3] for b in bars} for p, bars in daily.items()}
    tally = {h: {"n": 0, "hit": 0, "flat": 0, "same": 0} for h in FLAT_PCT}
    details, pending, late, unreadable = [], 0, 0, 0
    for x in items:
        if x["errors"]:
            unreadable += 1
            continue
        o = x["data"]
        ref = _day_ms(o["ref_bar"])
        if (parse_iso_ms(o["written_at"]) - (ref + D)) / H > LATE_HOURS:
            late += 1
            continue
        for c in o["calls"]:
            p, h = c["pair"], c["horizon_days"]
            px = closes.get(p, {})
            if ref not in px or ref + h * D not in px:
                pending += 1
                continue
            ret = (px[ref + h * D] / px[ref] - 1) * 100
            actual = _direction(ret, h)
            t = tally[h]
            t["n"] += 1
            t["hit"] += c["direction"] == actual
            t["flat"] += actual == "横ばい"
            if ref - h * D in px:
                t["same"] += _direction((px[ref] / px[ref - h * D] - 1) * 100, h) == actual
            details.append({"date": o["date"], "pair": p, "horizon_days": h, "call": c["direction"], "actual": actual,
                            "return_pct": round(ret, 2), "hit": c["direction"] == actual})
    return {"by_horizon": {str(h): t for h, t in tally.items()}, "scored": sum(t["n"] for t in tally.values()),
            "pending": pending, "excluded_late": late, "unreadable": unreadable, "recent": details[-12:]}


def brief(lt: dict | None) -> dict:
    """シグナルで判断するときに渡す要点（data/snapshot.json に入る）。"""
    if not lt:
        return {"note": "相場観はまだ書かれていない。PLAYBOOK の手順0は使わない。"}
    o = lt["data"]
    return {"note": "毎朝の相場観（OUTLOOK.md）。stale が true のときは参考にとどめる。",
            "date": o["date"], "written_at": o["written_at"], "age_hours": lt["age_hours"], "stale": lt["stale"],
            "regime": o["regime"], "confidence": o["confidence"], "stance": o["stance"], "summary": o["summary"],
            "plan": o.get("plan", {}),
            "hypotheses": [{k: h.get(k) for k in ("id", "claim", "invalidated_if", "check_by")} for h in o["hypotheses"]]}


def section(lt: dict | None, sc: dict | None) -> list[str]:
    """STATUS.md の節。"""
    L = ["## 相場観（毎朝、Claude が書く）", ""]
    if not lt:
        return L + ["まだ書かれていません。", ""]
    o = lt["data"]
    old = "　**36時間以上前のものです。**" if lt["stale"] else ""
    L += [f"{o['date']} の朝（{lt['age_hours']:.0f}時間前）。{old}",
          "", f"- 相場観：**{o['regime']}**（確信度 {o['confidence'] * 100:.0f}%）",
          f"- 方針：**{o['stance']}**", f"- 見立て：{o['summary']}"]
    plan = o.get("plan") or {}
    if plan.get("take"):
        L.append("- 取るもの：" + "、".join(map(str, plan["take"])))
    if plan.get("avoid"):
        L.append("- 避けるもの：" + "、".join(map(str, plan["avoid"])))
    L += ["", "| 仮説 | 根拠 | 崩れる条件 |", "|---|---|---|"]
    for h in o["hypotheses"]:
        cell = lambda k: str(h.get(k, "")).replace("|", "／").replace("\n", " ")
        L.append(f"| {cell('id')}：{cell('claim')} | {cell('basis')} | {cell('invalidated_if')} |")
    names = {"btc_jpy": "BTC", "eth_jpy": "ETH"}
    L += ["", "きょうの予想：" + "、".join(f"{names.get(c['pair'], c['pair'])} {c['horizon_days']}日後 {c['direction']}"
                                         for c in sorted(o["calls"], key=lambda c: (c["pair"], c["horizon_days"]))), ""]
    if sc:
        L += ["予想の答え合わせ（確定した日足で機械的に採点。横ばいは1日後 ±1%、7日後 ±3% 以内）：", "",
              "| | 件数 | 当たり | いつも「横ばい」と言った場合 | 「直前と同じ向き」と言った場合 |", "|---|---|---|---|---|"]
        for h, t in sc["by_horizon"].items():
            rate = lambda k: f"{t[k]}件（{t[k] / t['n'] * 100:.0f}%）" if t["n"] else "–"
            L.append(f"| {h}日後 | {t['n']} | {rate('hit')} | {rate('flat')} | {rate('same')} |")
        notes = [f"結果待ち {sc['pending']}件"]
        if sc["excluded_late"]:
            notes.append(f"書くのが遅くて採点しないもの {sc['excluded_late']}日ぶん")
        if sc["unreadable"]:
            notes.append(f"形が正しくないファイル {sc['unreadable']}個")
        L += ["", "、".join(notes) + "。件数が少ないうちは、良し悪しを断定しない。7日後の予想は期間が重なるので、件数ほどの情報はない。", ""]
    return L
