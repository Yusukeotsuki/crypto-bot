"""STATUS.md を作る。GitHub の画面でそのまま読める。数字は口座の状態と価格から計算したものだけを書く。"""

from __future__ import annotations

from pathlib import Path

from .account import Account
from .util import fmt_jst, parse_iso_ms

SIDE = {"long": "買い", "short": "空売り"}
DIR = {"up": "上", "down": "下", None: "–"}


def _yen(x) -> str:
    return f"{x:,.0f}円"


def _pct(x) -> str:
    return f"{x:+.2f}%"


def _px(x) -> str:
    return f"{x:,.0f}" if x >= 1000 else f"{x:,.3f}" if x >= 1 else f"{x:.5f}"


def _when(text) -> str:
    try:
        return fmt_jst(parse_iso_ms(text))
    except (TypeError, ValueError):
        return str(text)


def build(acct: Account, base: Account, tickers: dict, pending: list, log: list, decisions: list,
          now_ms: int) -> str:
    eq, beq = acct.equity(tickers), base.equity(tickers)
    start = acct.s["start_equity"]
    btc0, btc = acct.s.get("start_btc_price"), tickers.get("btc_jpy", {}).get("last")
    L = ["# 現在の状況", "",
         f"更新: {fmt_jst(now_ms)}（日本時間）。模擬売買であり、実際の発注はしていません。",
         f"開始: {_when(acct.s['started_at'])}、元手 {_yen(start)}", ""]
    if acct.halted:
        L += [f"**口座全体の損失上限に達したため、{_when(acct.s['halted_at'])} に停止しました。再開は持ち主の判断を待ちます。**", ""]
    L += ["## 資産", "", "| | 資産 | 開始からの損益 |", "|---|---|---|",
          f"| Claudeの判断 | {_yen(eq)} | {_pct((eq / start - 1) * 100)} |",
          f"| 比較：シグナルに機械的に従う | {_yen(beq)} | {_pct((beq / base.s['start_equity'] - 1) * 100)} |"]
    if btc0 and btc:
        L.append(f"| 比較：BTCを買って持つだけ | {_yen(start * btc / btc0)} | {_pct((btc / btc0 - 1) * 100)} |")
    L += ["", f"現金 {_yen(acct.s['cash'])}、最高値からの下落 {acct.drawdown_pct(eq):.1f}%、"
              f"これまでの手数料 {_yen(acct.s['fees_paid'])}", ""]

    L += ["## 保有中", ""]
    if acct.positions:
        L += ["| 銘柄 | 向き | 数量 | 建値 | 現在値 | 含み損益 | 損切り | 利益確定 | 建てた時刻 |", "|---|---|---|---|---|---|---|---|---|"]
        for pair, p in acct.positions.items():
            t = tickers.get(pair)
            now = (t["bid"] if p["side"] == "long" else t["ask"]) if t else p["entry"]
            pnl = p["qty"] * ((now - p["entry_net"]) if p["side"] == "long" else (p["entry_net"] - now))
            tp = _px(p["take_profit"]) if p.get("take_profit") else "–"
            L.append(f"| {pair} | {SIDE[p['side']]} | {p['qty']:g} | {_px(p['entry'])} | {_px(now)} | "
                     f"{_yen(pnl)} | {_px(p['stop'])} | {tp} | {_when(p['opened_at'])} |")
    else:
        L.append("保有はありません。")
    L.append("")

    L += ["## 判断待ちのシグナル", ""]
    L += [f"- {_when(s['time'])} {s['pair']} {s['label']}（向き: {DIR[s.get('direction')]}）" for s in pending] or ["ありません。"]
    L.append("")

    L += ["## 直近のシグナル", ""]
    if log:
        L += ["| 時刻 | 銘柄 | シグナル | 向き | 主な数字 |", "|---|---|---|---|---|"]
        for s in log[::-1][:10]:
            facts = "、".join(f"{k} {v}" for k, v in list(s["facts"].items())[:3])
            L.append(f"| {_when(s['time'])} | {s['pair']} | {s['label']} | {DIR[s.get('direction')]} | {facts} |")
    else:
        L.append("まだ出ていません。")
    L.append("")

    L += ["## 直近の判断", ""]
    if decisions:
        for d in decisions:
            L.append(f"- **{_when(d.get('decided_at'))}** {d.get('view') or ''}")
            for a, r in zip(d.get("actions", []), d.get("result", [])):
                what = {"open": "新規", "close": "手仕舞い", "set_stop": "損切りの変更", "skip": "見送り"}.get(a.get("action"), a.get("action"))
                side = f"（{SIDE.get(a.get('side'), '')}）" if a.get("side") else ""
                why = f"。理由: {a['reason']}" if a.get("reason") else ""
                not_done = f"。実行しなかった理由: {r['reason']}" if r.get("reason") else ""
                L.append(f"  - {a.get('pair') or ''} {what}{side} → {r.get('status', '')}{not_done}{why}")
    else:
        L.append("まだありません。")
    L.append("")

    L += ["## 決済した取引", ""]
    trades = acct.s["trades"][::-1][:10]
    if trades:
        L += ["| 決済時刻 | 銘柄 | 向き | 建値 | 決済値 | 損益 | 損切り幅の何倍か | 理由 |", "|---|---|---|---|---|---|---|---|"]
        for t in trades:
            r = "–" if t.get("r_multiple") is None else f"{t['r_multiple']:+.2f}"
            L.append(f"| {_when(t['closed_at'])} | {t['pair']} | {SIDE[t['side']]} | {_px(t['entry'])} | "
                     f"{_px(t['exit'])} | {_yen(t['pnl'])} | {r} | {t['why']} |")
    else:
        L.append("まだありません。")
    return "\n".join(L) + "\n"


def write(path: str | Path, text: str) -> None:
    Path(path).write_text(text, encoding="utf-8")
