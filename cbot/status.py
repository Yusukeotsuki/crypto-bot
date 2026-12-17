"""STATUS.md を作る。GitHub の画面でそのまま読める。数字は口座の状態と価格から計算したものだけを書く。"""

from __future__ import annotations

from pathlib import Path

from . import ensemble, momo
from . import outlook as outlook_mod
from .account import Account
from .util import fmt_jst, iso_jst, parse_iso_ms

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
          now_ms: int, momo_state: dict | None = None, risk_momentum: dict | None = None,
          blend: dict | None = None, *, forward: dict | None = None, outlook: tuple | None = None) -> str:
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
    mv = momo.view(momo_state, tickers) if momo_state else None
    if mv:
        L.append(f"| 比較：「勢い」だけで機械的に売買 | {_yen(mv['equity'])} | {_pct(mv['return_pct'])} |")
    bv = momo.view(blend, tickers) if blend and ensemble.priced(blend["pairs"], tickers) else None
    if bv:
        L.append(f"| 比較：3期間均等 | {_yen(bv['equity'])} | {_pct(bv['return_pct'])} |")
    elif blend:
        L.append("| 比較：3期間均等 | 価格待ち | – |")
    if btc0 and btc:
        L.append(f"| 比較：BTCを買って持つだけ | {_yen(start * btc / btc0)} | {_pct((btc / btc0 - 1) * 100)} |")
    L += ["", f"現金 {_yen(acct.s['cash'])}、最高値からの下落 {acct.drawdown_pct(eq):.1f}%、"
              f"これまでの手数料 {_yen(acct.s['fees_paid'])}", ""]

    if outlook is not None:
        try:
            L += outlook_mod.section(*outlook)
        except Exception as e:                                 # 相場観の表示で、状況の書き出し全体を止めない
            L += ["## 相場観（毎朝、Claude が書く）", "", f"表示できない（{type(e).__name__}）。", ""]
    if mv:
        L += ["## 「勢い」の判定（1日1回）", "",
              f"開始: {_when(momo_state['started_at'])}。直近28日の騰落率が過去1年の上位3分の1に入った日だけ、資金の5分の1を買って5日間持つ。",
              "", "| 銘柄 | 持つ割合の判定 | 直近28日の騰落率 | 実際の持ち高 | 持ち続けた場合との差（枚数換算） |", "|---|---|---|---|---|"]
        for r in mv["rows"]:
            w = "判定待ち" if r["weight"] is None else f"{r['weight'] * 100:.0f}%"
            ret = "–" if r["ret28_pct"] is None else _pct(r["ret28_pct"])
            vs = "–" if r["vs_hold_pct"] is None else _pct(r["vs_hold_pct"])
            L.append(f"| {r['pair']} | {w} | {ret} | {r['holding_pct']:.0f}% | {vs} |")
        L.append("")
    if risk_momentum:
        m = risk_momentum
        L += ["## 上限付き28日モメンタム（BTC・ETH、5枠）", "",
              f"開始 {_when(m['started_at'])}。決済 {m['trades']}回、保有 {m['open_positions']}件。"
              f"判定 {m['checks']}件、データ不足 {m['missing']}件。"]
        if m["checks"]:
            L.append(f"資産 {_yen(m['final'])}（{_pct(m['return_pct'])}）、最大下落 {m['max_dd_pct']:.2f}%。")
        else:
            L.append("判定に必要な日足を確認できていません。")
        if m["halted_at"]:
            L.append(f"全枠の損失上限で {_when(m['halted_at'])} に停止しました。")
        L.append("")
    if blend:
        L += ["## 3期間均等（比較専用）", "",
              f"開始 {_when(blend['started_at'])}。最終判定の日足 {iso_jst(blend['last_bar'])[:10]}。"
              "各期間の直近5回の買い判定を合計し、15で割った比率を目標にする。", ""]
        if bv:
            L += ["| 銘柄 | 28日 | 56日 | 90日 | 目標 | 実際の持ち高 | 買い持ちとの差 |", "|---|---|---|---|---|---|---|"]
            for r in bv["rows"]:
                v = blend["signals"][r["pair"]]["votes"]
                L.append(f"| {r['pair']} | {v['28']}/5 | {v['56']}/5 | {v['90']}/5 | "
                         f"{r['weight']:.1%} | {r['holding_pct']:.1f}% | {_pct(r['vs_hold_pct'])} |")
            L.append("")
    try:
        L += forward_section(forward, start)
    except Exception as e:                                     # 比較の表示で、状況の書き出し全体を止めない
        L += ["## 前向きの比較（BTC・ETH、機械的なルール）", "", f"表示できない（{type(e).__name__}）。", ""]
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


def _holding(pos: dict | None) -> str:
    if not pos:
        return "–"
    parts = []
    if pos.get("long_pct", 0) >= 0.05:
        parts.append(f"買い {pos['long_pct']:.1f}%")
    if pos.get("short_pct", 0) >= 0.05:
        parts.append(f"空売り {pos['short_pct']:.1f}%")
    return "、".join(parts) or "現金"


def _plan(row: dict | None) -> str:
    if not row:
        return "–"
    parts = []
    if row.get("long_pct", 0) >= 0.05:
        parts.append(f"買い {row['long_pct']:.1f}%")
    if row.get("short"):
        parts.append("空売り")
    return "、".join(parts) or "現金"


def forward_section(fw: dict | None, initial: float) -> list[str]:
    """前向きの比較（BTC・ETH の機械的なルール）。1日1回の計算結果をそのまま表にする。"""
    if not fw:
        return []
    labels, pairs = fw.get("labels", {}), fw.get("pairs", [])
    L = ["## 前向きの比較（BTC・ETH、機械的なルール）", "",
         f"{fw['start']}（UTC の日足。日本時間では朝9時）の始値から、同じ条件で並べる。1日1回、確定した日足で計算する。"
         f"元手は各 {_yen(initial)} の模擬で、Claude の判断には使わない。", "",
         f"状態: {fw.get('status', '–')}。最後に確定した日足 {fw.get('last_bar', '–')}。", ""]
    rules = fw.get("rules")
    if rules:
        L += [f"{fw.get('days', 0)}日目までの成績（持ち高は資産に対する割合）：", "",
              "| ルール | 資産 | 損益 | 最大下落 | 売買 | " + " | ".join(p.split("_")[0].upper() for p in pairs) + " |",
              "|---|---|---|---|---|" + "---|" * len(pairs)]
        for name, r in rules.items():
            if "error" in r:
                L.append(f"| {labels.get(name, name)} | 計算できない（{r['error']}） | | | |" + " |" * len(pairs))
                continue
            stop = "（損失上限で停止）" if r.get("halted") else ""
            L.append(f"| {labels.get(name, name)}{stop} | {_yen(r['final'] * initial)} | {_pct(r['return_pct'])} | "
                     f"-{r['max_dd_pct']:.2f}% | {r['trades']}回 | "
                     + " | ".join(_holding(r["positions"].get(p)) for p in pairs) + " |")
        for name, r in (fw.get("refs") or {}).items():
            L.append(f"| 参考：{name}（同じ2銘柄） | | {_pct(r['return_pct'])} | "
                     f"-{r['max_dd_pct']:.1f}% | | " + " | ".join("" for _ in pairs) + " |")
        L.append("")
    nxt = fw.get("next")
    if nxt:
        L += [f"次の始値（{fw.get('next_day', '–')}）での予定：", "",
              "| ルール | " + " | ".join(p.split("_")[0].upper() for p in pairs) + " |", "|---|" + "---|" * len(pairs)]
        for name, row in nxt.items():
            cells = [f"計算できない（{row['error']}）"] + [""] * (len(pairs) - 1) if "error" in row else [_plan(row.get(p)) for p in pairs]
            L.append(f"| {labels.get(name, name)} | " + " | ".join(cells) + " |")
        L.append("")
    m = fw.get("model") or {}
    if m.get("error"):
        L += [f"機械学習のモデル: まだ使えない（{m['error']}）", ""]
    elif m.get("samples"):
        L += [f"機械学習のモデル: {m['trained_through']} までの {m['samples']}件で1回だけ学習し、固定している。", ""]
    return L


def write(path: str | Path, text: str) -> None:
    Path(path).write_text(text, encoding="utf-8")
