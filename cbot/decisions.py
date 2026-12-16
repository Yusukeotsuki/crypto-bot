"""Claude の判断（decisions/pending/*.json）を検証して模擬口座に適用する。

判断の書式は PLAYBOOK.md にある。上限の確認は account.py が行い、ここでは鮮度と対象の確認、
結果の記録を行う。実行できなかった判断も、理由つきで decisions/applied/ に残す。
"""

from __future__ import annotations

import json
from pathlib import Path

from .account import Account, Reject
from .bitbank import select_universe
from .util import iso_jst, parse_iso_ms, write_json


def apply_decision(account: Account, d: dict, name: str, tickers: dict, cfg: dict, now_ms: int) -> list[dict]:
    lim = cfg["limits"]
    universe = select_universe(tickers, cfg)
    try:
        age_min = (now_ms - parse_iso_ms(d["decided_at"])) / 60_000
    except (KeyError, ValueError, TypeError):
        age_min = None
    outcomes = []
    for a in d.get("actions", []):
        act, pair = a.get("action"), a.get("pair")
        out = {"action": act, "pair": pair}
        try:
            if act == "skip":
                out["status"] = "見送り（判断）"
            elif act == "open":
                if age_min is None:
                    raise Reject("decided_at がないか、読めません")
                if age_min > lim["decision_ttl_minutes"]:
                    raise Reject(f"判断から{age_min:.0f}分が過ぎています")
                if pair not in universe and pair not in account.positions:
                    raise Reject("対象外の銘柄です")
                t = tickers[pair]
                turnover = t["last"] * t["vol"]
                side = a.get("side")
                ref = t["ask"] if side == "long" else t["bid"]
                seen = a.get("price_seen")
                if seen and abs(ref / seen - 1) * 100 > lim["max_price_drift_pct"]:
                    raise Reject(f"判断時の価格（{seen}）から離れすぎています（現在 {ref}）")
                plan = account.plan_open(pair, side, a.get("stop"), a.get("risk_pct"), t, turnover,
                                         account.equity(tickers), tickers, a.get("take_profit"))
                fill = account.open(pair, side, plan, a["stop"], a.get("take_profit"), now_ms,
                                    {"decision": name, "reason": str(a.get("reason", ""))[:300]})
                out.update(status="実行", **fill, risk_pct=plan["risk_pct"], adjustments=plan["clamps"])
            elif act == "close":
                if pair not in account.positions:
                    raise Reject("この銘柄は保有していません")
                t = tickers[pair]
                trade = account.market_close(pair, t, t["last"] * t["vol"], now_ms, "判断による手仕舞い",
                                             float(a.get("fraction", 1.0)))
                out.update(status="実行", **{k: trade[k] for k in ("side", "qty", "exit", "pnl", "r_multiple")})
            elif act == "set_stop":
                account.set_stop(pair, a.get("stop"), tickers[pair])
                out.update(status="実行", stop=a.get("stop"))
            else:
                raise Reject(f"action が不正です: {act}")
        except Reject as e:
            out.update(status="実行せず", reason=str(e))
        except (KeyError, TypeError, ValueError) as e:
            out.update(status="実行せず", reason=f"判断の書式に問題があります（{type(e).__name__}: {e}）")
        outcomes.append(out)
    return outcomes


def apply_pending(account: Account, tickers: dict, cfg: dict, now_ms: int, root: Path = Path(".")) -> list[dict]:
    pending, applied = root / "decisions" / "pending", root / "decisions" / "applied"
    results = []
    for path in sorted(pending.glob("*.json")):
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(d, dict):
                raise ValueError("最上位がオブジェクトではありません")
            outcomes = apply_decision(account, d, path.name, tickers, cfg, now_ms)
        except (json.JSONDecodeError, ValueError) as e:
            d = {"raw": path.read_text(encoding="utf-8")[:2000]}
            outcomes = [{"status": "実行せず", "reason": f"判断ファイルを読めません（{e}）"}]
        d["applied_at"], d["result"] = iso_jst(now_ms), outcomes
        write_json(applied / path.name, d)
        path.unlink()
        results.append({"file": path.name, "decided_at": d.get("decided_at"), "view": d.get("view"),
                        "signals": d.get("signals", []), "outcomes": outcomes})
    return results


def recent(root: Path = Path("."), n: int = 5) -> list[dict]:
    out = []
    for path in sorted((root / "decisions" / "applied").glob("*.json"), reverse=True)[:n]:
        d = json.loads(path.read_text(encoding="utf-8"))
        out.append({"file": path.name, "decided_at": d.get("decided_at"), "view": d.get("view"),
                    "actions": [{k: a.get(k) for k in ("action", "pair", "side", "reason") if a.get(k) is not None}
                                for a in d.get("actions", [])],
                    "result": d.get("result", [])})
    return out
