"""コマンド。

  python -m cbot tick     毎時の処理：データ取得 → 損切りの執行 → 判断の適用 → シグナル判定 → 記録
  python -m cbot apply    判断ファイルが届いたときの処理：判断の適用だけを行う
  python -m cbot backtest 過去データでの再現：シグナルに機械的に従う口座の成績を出す（本番の口座には触れない）
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

from . import baseline, ensemble, history, momo, outlook, status
from .account import Account
from .bitbank import Bitbank, BitbankError, _merge, fetch_market
from .decisions import apply_pending, recent
from .market import build, completed
from .momentum_account import RiskMomentum
from .signals import evaluate
from .util import D, H, fmt_jst, iso_jst, load_toml, parse_iso_ms, read_json, write_json

ACCOUNT, BASELINE, META = "state/account.json", "state/baseline.json", "state/meta.json"
MOMO = "state/momentum.json"
MOMENTUM_RISK = "state/momentum_risk.json"
BLEND = "state/momentum_ensemble.json"
FORWARD, FORWARD_MODEL = "state/forward.json", "state/forward_model.txt"
OUTLOOK_DIR, OUTLOOK_SCORE = "outlook", "state/outlook_score.json"
PENDING, LOG, SNAPSHOT = "signals/pending.json", "signals/log.jsonl", "data/snapshot.json"
SIGNAL_TTL_H = 3


def _load_log(n: int = 30) -> list[dict]:
    p = Path(LOG)
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()[-n:] if line.strip()]


def _outputs(**kv) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            for k, v in kv.items():
                f.write(f"{k}={'true' if v is True else 'false' if v is False else v}\n")


def _account_view(a: Account, tickers: dict) -> dict:
    eq = a.equity(tickers)
    exp = a.exposure(tickers)
    positions = []
    for pair, p in a.positions.items():
        t = tickers.get(pair)
        now = (t["bid"] if p["side"] == "long" else t["ask"]) if t else p["entry"]
        pnl = p["qty"] * ((now - p["entry_net"]) if p["side"] == "long" else (p["entry_net"] - now))
        gain = (now - p["entry"]) * (1 if p["side"] == "long" else -1)
        positions.append({"pair": pair, "side": p["side"], "qty": p["qty"], "entry": p["entry"], "now": now,
                          "unrealized_pnl": round(pnl), "stop": p["stop"], "take_profit": p.get("take_profit"),
                          "gain_in_r": round(gain / p["risk_per_unit"], 2) if p["risk_per_unit"] else None,
                          "opened_at": p["opened_at"], "reason": p.get("reason")})
    return {"equity": round(eq), "cash": round(a.s["cash"]), "start_equity": a.s["start_equity"],
            "return_pct": round((eq / a.s["start_equity"] - 1) * 100, 2),
            "drawdown_pct": round(a.drawdown_pct(eq), 2), "halted": a.halted,
            "long_exposure": round(exp["long"]), "short_exposure": round(exp["short"]),
            "positions": positions, "recent_trades": a.s["trades"][-10:]}


def _snapshot(market: dict, tickers: dict, acct: Account, base: Account, pending: list, cfg: dict,
              now_ms: int, momo_state: dict | None = None) -> dict:
    pairs = {}
    for pair, m in market.items():
        pairs[pair] = {
            **m["ind"],
            "short_allowed": pair in cfg["universe"].get("short_allowed", []),
            "daily_bars": [[iso_jst(b[5])[:10], b[0], b[1], b[2], b[3], round(b[4], 4)] for b in m["daily"][-60:]],
            "hourly_bars": [[iso_jst(b[5])[:16], b[0], b[1], b[2], b[3], round(b[4], 4)] for b in m["hourly"][-72:]],
        }
    btc0, btc = acct.s.get("start_btc_price"), tickers.get("btc_jpy", {}).get("last")
    return {
        "time": iso_jst(now_ms),
        "note": "足は [開始時刻, 始値, 高値, 安値, 終値, 出来高]。完成した足だけを含む。時刻は日本時間。",
        "pending_signals": pending,
        "account": _account_view(acct, tickers),
        "baseline_return_pct": round((base.equity(tickers) / base.s["start_equity"] - 1) * 100, 2),
        "btc_hold_return_pct": round((btc / btc0 - 1) * 100, 2) if btc0 and btc else None,
        "limits": cfg["limits"], "costs": cfg["costs"],
        "recent_decisions": recent(n=5),
        "momentum": {"note": "1日1回の「勢い」の判定。weight は0〜1で、直近28日の騰落率が過去1年の上位3分の1に入った日が、"
                             "直近5日のうちどれだけあったか。買いだけの判定で、空売りの材料ではない。",
                     "pairs": (momo_state or {}).get("signals", {})},
        "pairs": pairs,
    }


def _momentum_step(client, cfg: dict, tickers: dict, now_ms: int, daily_cache: dict | None = None):
    """日足で判定する2つの比較口座（28日だけ／28・56・90日の均等）。完成した日足だけを共有し、約定、残高、最終処理日は独立。

    戻り値: (28日の口座, 3期間均等の口座, 28日の約定, 3期間均等の約定, 判定が新しくなったか)。
    取得した日足は daily_cache にも入れ、上限付きモメンタムの口座が取り直さずに済むようにする。
    """
    from datetime import datetime, timezone

    state, blend = read_json(MOMO), read_json(BLEND)
    if state is None:
        pairs = [p for p in cfg["universe"]["always"] if p in tickers]
        if not pairs:
            return None, blend, [], [], False
        state = momo.fresh(cfg, pairs, tickers, now_ms)
    last_bar = now_ms // D * D - D
    do_single = state["last_bar"] is None or state["last_bar"] < last_bar
    do_blend = blend is None or blend["last_bar"] < last_bar
    if not (do_single or do_blend):
        return state, blend, [], [], False

    pairs = list(state["pairs"])
    year = datetime.fromtimestamp(now_ms / 1000, timezone.utc).year
    daily = {}
    for p in dict.fromkeys(pairs + (list(blend["pairs"]) if blend else [])):
        try:
            chunks = (client.candles(p, "1day", str(y)) for y in (year - 2, year - 1, year))
            daily[p] = completed(_merge(chunks), D, now_ms)
        except BitbankError as e:
            print(f"勢いの口座: {p} の日足を取得できません（{e}）")
    if daily_cache is not None:
        daily_cache.update(daily)

    events, extra, updated = [], [], False
    if do_single:
        result = momo.step(state, daily, tickers, cfg, now_ms, last_bar)
        if result is not None:
            events, updated = result, True
            print("勢いの判定:", "、".join(
                f"{p} {'判定待ち' if v.get('weight') is None else format(v['weight'] * 100, '.0f') + '%'}"
                for p, v in state["signals"].items()))
        else:
            print("勢いの口座: 日足がまだそろっていないため、次回に回します")
        write_json(MOMO, state)
    if do_blend:
        blend, extra = ensemble.advance(blend, pairs, daily, tickers, cfg, now_ms, last_bar)
        if blend and blend["last_bar"] == last_bar:
            updated = True
            write_json(BLEND, blend)
            print("3期間均等の判定:", blend["signals"])
        else:
            print("3期間均等: 全銘柄の日足と価格がそろうまで待ちます")
    return state, blend, events, extra, updated


def _forward_step(client, cfg: dict, now_ms: int) -> tuple[dict | None, bool]:
    """前向きの比較（BTC・ETH の機械的なルール）。日足が1本増えたとき（1日1回）だけ計算する。

    失敗しても毎時の処理は止めない。戻り値は (結果, 記録を保存すべきか)。
    """
    prev = read_json(FORWARD)
    last_bar = now_ms // D * D - D
    if prev and prev.get("computed_bar") == last_bar:
        return prev, False
    try:
        from . import forward

        model_path = Path(FORWARD_MODEL)
        model_str = model_path.read_text(encoding="utf-8") if model_path.exists() else None
        years = forward.years_needed(now_ms, bool(model_str))
        bars = {p: completed(_merge(client.candles(p, "1day", y) for y in years), D, now_ms) for p in forward.PAIRS}
        if any(not b or b[-1][5] != last_bar for b in bars.values()):
            print("前向きの比較: 日足がまだそろっていないため、次回に回します")
            return prev, False
        result = forward.evaluate(bars, cfg, model_str)
        text = result.pop("model_text", None)
        if text:                                              # 学習は1回だけ。保存したら、以後は変えない
            model_path.parent.mkdir(parents=True, exist_ok=True)
            model_path.write_text(text, encoding="utf-8")
        elif prev and prev.get("model"):
            result["model"] = prev["model"]                   # 学習したときの記録を残す
        result["computed_bar"], result["updated_at"] = last_bar, iso_jst(now_ms)
        write_json(FORWARD, result)
        print(f"前向きの比較: {result['status']}（最後に確定した日足 {result.get('last_bar')}）")
        return result, True
    except Exception as e:                                    # 比較用の計算なので、失敗しても本体は続ける
        print(f"前向きの比較: 計算できなかったため、次回に回します（{type(e).__name__}: {e}）")
        return prev, False


def _payload(fired: list[dict], now_ms: int) -> str:
    lines = [f"シグナルが出ました（{fmt_jst(now_ms)} 日本時間）。全データはリポジトリの data/snapshot.json にあります。"]
    for s in fired:
        d = {"up": "上", "down": "下"}.get(s.get("direction"), "なし")
        facts = "、".join(f"{k}={v}" for k, v in s["facts"].items())
        hold = f"、保有中（{s['holding']}）" if s.get("holding") else ""
        lines.append(f"- {s['pair']} / {s['label']} / 向き: {d}{hold} / {facts} / key={s['key']}")
    return "\n".join(lines)


def cmd_tick(args) -> None:
    cfg, defs = load_toml("config.toml"), load_toml("signals.toml").get("signal", [])
    now_ms = int(time.time() * 1000)
    held = set((read_json(ACCOUNT) or {}).get("positions", {})) | set((read_json(BASELINE) or {}).get("positions", {}))
    client = Bitbank()
    fetched = fetch_market(client, cfg, now_ms, tuple(sorted(held)))
    tickers, market = fetched["tickers"], build(fetched, cfg, now_ms)
    turnover = {p: m["ind"]["turnover_24h_jpy"] for p, m in market.items()}
    btc = tickers["btc_jpy"]["last"]
    first_run = not Path(ACCOUNT).exists()
    acct, base = Account.load(ACCOUNT, cfg, now_ms, btc), Account.load(BASELINE, cfg, now_ms, btc)
    meta = read_json(META, {"cooldowns": {}, "last_daily": None})

    # 1. 損切り・利益確定・口座全体の上限（機械的）
    events = {"claude": [], "baseline": []}
    for name, a in (("claude", acct), ("baseline", base)):
        for pair in list(a.positions):
            if pair in market:
                events[name] += a.check_exits(pair, market[pair]["hourly_all"], tickers[pair], turnover[pair], now_ms)
        events[name] += a.enforce_halt(tickers, turnover, now_ms)

    # 2. 届いている判断の適用
    applied = apply_pending(acct, tickers, cfg, now_ms)

    # 3. シグナル判定（機械的）と、比較口座の売買
    fired = evaluate(defs, market, acct, meta["cooldowns"], cfg, now_ms)
    events["baseline"] += baseline.step(base, fired, market, tickers, cfg, now_ms)
    daily_bars = {}
    momo_state, blend, momo_events, blend_events, momo_updated = _momentum_step(client, cfg, tickers, now_ms, daily_bars)

    # 日足版の口座と取得済みデータだけを共有する。Claude のシグナルには追加しない。
    def daily_for(pair, day):
        if pair in daily_bars:
            return daily_bars[pair]
        return history.momentum_daily(client, pair, day, market[pair]["daily"])

    risk_mom = RiskMomentum(cfg, now_ms, read_json(MOMENTUM_RISK))
    before = risk_mom.checkpoint()
    risk_mom.step(tickers, market, now_ms, daily_for)
    risk_changed = before != risk_mom.checkpoint()
    fw, fw_updated = _forward_step(client, cfg, now_ms)

    # 4. 判断待ちのシグナルを整理
    handled = {k for r in applied for k in r.get("signals", [])}
    pending = [s for s in read_json(PENDING, []) if now_ms - parse_iso_ms(s["time"]) < SIGNAL_TTL_H * H
               and s["key"] not in handled] + fired
    if fired:
        Path(LOG).parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            for s in fired:
                f.write(json.dumps(s, ensure_ascii=False) + "\n")

    # 5. 記録
    today = iso_jst(now_ms)[:10]
    daily = meta.get("last_daily") != today
    changed = bool(fired or applied or events["claude"] or events["baseline"] or momo_events or momo_updated
                   or daily or first_run
                   or len(pending) != len(read_json(PENDING, [])))
    meta["last_daily"] = today
    # 毎朝の相場観（Claude が outlook/ に書く）。ここでは読んで、形を確かめ、予想を採点するだけ
    ol_items = outlook.load_all(Path(OUTLOOK_DIR))
    ol_latest = outlook.latest(ol_items, now_ms)
    ol_score = outlook.score(ol_items, {p: market[p]["daily"] for p in ("btc_jpy", "eth_jpy") if p in market})
    ol_key = [ol_latest["data"]["written_at"] if ol_latest else None, ol_score["scored"], ol_score["unreadable"]]
    ol_changed = meta.get("outlook_seen") != ol_key
    meta["outlook_seen"] = ol_key
    acct.save(ACCOUNT), base.save(BASELINE), write_json(META, meta), write_json(PENDING, pending)
    write_json(OUTLOOK_SCORE, ol_score)
    write_json(MOMENTUM_RISK, risk_mom.s)
    snap = _snapshot(market, tickers, acct, base, pending, cfg, now_ms, momo_state)
    snap["outlook"] = outlook.brief(ol_latest)
    write_json(SNAPSHOT, snap, indent=None)
    if momo_updated and blend and momo_state["last_bar"] == blend["last_bar"]:
        path = Path("state/momentum_comparison.csv")
        if not path.exists():
            path.write_text("time,bar,momentum28,ensemble,baseline,btc_price\n", encoding="utf-8")
        single_eq = momo.view(momo_state, tickers)["equity"]
        blend_eq = momo.view(blend, tickers)["equity"]
        with path.open("a", encoding="utf-8") as f:
            f.write(f"{iso_jst(now_ms)},{iso_jst(blend['last_bar'])[:10]},{single_eq:.2f},{blend_eq:.2f},"
                    f"{base.equity(tickers):.2f},{btc:.2f}\n")
    if changed:
        eq_path = Path("state/equity.csv")
        if not eq_path.exists():
            eq_path.write_text("time,claude,baseline,btc_price\n", encoding="utf-8")
        with open(eq_path, "a", encoding="utf-8") as f:
            f.write(f"{iso_jst(now_ms)},{acct.equity(tickers):.0f},{base.equity(tickers):.0f},{btc:.0f}\n")
    status.write("STATUS.md", status.build(acct, base, tickers, pending, _load_log(), recent(n=5), now_ms,
                                           momo_state, risk_mom.summary(tickers), blend, forward=fw,
                                           outlook=(ol_latest, ol_score)))

    print(f"{fmt_jst(now_ms)} 対象 {len(market)}銘柄: {', '.join(market)}")
    print(f"資産 Claude {acct.equity(tickers):,.0f}円 / 比較 {base.equity(tickers):,.0f}円 / BTC {btc:,.0f}円")
    for s in fired:
        print("シグナル:", s["pair"], s["label"], s.get("direction"), s["facts"])
    for name, evs in events.items():
        for e in evs:
            print(f"約定（{name}）:", e)
    for e in blend_events:
        print("約定（3期間均等）:", e)
    for e in momo_events:
        print("約定（勢いの口座）:", e)
    for r in applied:
        print("判断を適用:", r["file"], r["outcomes"])
    if risk_changed:
        print(f"上限付き28日モメンタム {risk_mom.equity(tickers):,.0f}円 / 直近の判定 {risk_mom.s['latest']}")
    if not (fired or applied or events["claude"] or events["baseline"] or momo_events or blend_events or risk_changed):
        print("シグナル・約定・判断の適用はありませんでした")
    Path(".tick_payload.txt").write_text(_payload(fired, now_ms) if fired else "", encoding="utf-8")
    _outputs(fired=bool(fired), commit=changed or risk_changed or fw_updated or ol_changed)


def cmd_outlook_check(args) -> None:
    """outlook/ の相場観の形を確かめる。問題があれば一覧を出して、終了コード1で終わる。"""
    items = outlook.load_all(Path(OUTLOOK_DIR))
    bad = [x for x in items if x["errors"]]
    for x in items[-5:]:
        print(x["file"], "→", "形は正しい" if not x["errors"] else "、".join(x["errors"]))
    if not items:
        print("相場観のファイルはまだありません")
    if bad:
        raise SystemExit(1)


def cmd_apply(args) -> None:
    cfg = load_toml("config.toml")
    now_ms = int(time.time() * 1000)
    tickers = Bitbank().tickers()
    btc = tickers["btc_jpy"]["last"]
    acct, base = Account.load(ACCOUNT, cfg, now_ms, btc), Account.load(BASELINE, cfg, now_ms, btc)
    applied = apply_pending(acct, tickers, cfg, now_ms)
    handled = {k for r in applied for k in r.get("signals", [])}
    pending = [s for s in read_json(PENDING, []) if s["key"] not in handled]
    acct.save(ACCOUNT), write_json(PENDING, pending)
    state = read_json(MOMENTUM_RISK)
    summary = RiskMomentum(cfg, now_ms, state).summary(tickers) if state else None
    status.write("STATUS.md", status.build(acct, base, tickers, pending, _load_log(), recent(n=5), now_ms,
                                           read_json(MOMO), summary, read_json(BLEND), forward=read_json(FORWARD),
                                           outlook=(outlook.latest(outlook.load_all(Path(OUTLOOK_DIR)), now_ms),
                                                    read_json(OUTLOOK_SCORE))))
    for r in applied:
        print("判断を適用:", r["file"])
        for o in r["outcomes"]:
            print("  ", o)
    if not applied:
        print("適用する判断はありませんでした")
    _outputs(commit=bool(applied))


def cmd_backtest(args) -> None:
    """過去データでの再現。結果は reports/ に書く。本番の口座（state/）には触れない。"""
    from datetime import datetime, timezone

    from . import backtest as bt

    cfg, defs = load_toml("config.toml"), load_toml("signals.toml").get("signal", [])
    now_ms = int(time.time() * 1000)
    day = lambda s: int(datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
    start_ms = day(args.start)
    end_ms = day(args.end) if args.end else now_ms // (24 * H) * (24 * H)      # きょうの0時（UTC）まで
    hist = history.download(history.Store(args.hist), cfg, start_ms, end_ms, now_ms, workers=args.workers)
    print(f"再現を開始: {args.start} 〜 {iso_jst(end_ms)[:10]}、{len(hist['hourly'])}銘柄")
    res = bt.run(hist, cfg, defs, start_ms, end_ms)
    summary = bt.summarize(res)
    nohalt = None
    if res["halted_at"]:
        nohalt = bt.summarize(bt.run(hist, cfg, defs, start_ms, end_ms, halt=False, outcomes=False))
    c, b = cfg["costs"], cfg.get("backtest", {})
    notes = hist["notes"] + [
        "時刻 T の判定には T より前に完成した足だけを使い、売買は T に始まる1時間足の始値で約定させている（先読みなし）。",
        f"コスト: 手数料 片道{c['taker_fee_bps'] / 100:g}%（BTCは{c['taker_fee_bps_override'].get('btc_jpy', c['taker_fee_bps']) / 100:g}%）、"
        f"約定のずれ {c['slippage_bps'] / 100:g}%（薄い銘柄 {c['slippage_bps_thin'] / 100:g}%）、空売りの金利 1日{c['short_interest_daily_bps'] / 100:g}%。",
        f"過去の売値・買値の差は記録がないため、{b.get('spread_bps', 2) / 100:g}%（薄い銘柄 {b.get('spread_bps_thin', 20) / 100:g}%）と想定した。",
        "損切りと利益確定は1時間足の高値・安値で判定し、同じ足で両方に届いた場合は損切りを先とした。",
        "シグナルの条件や損切りの幅は、この結果を見る前に決めたもの。結果を見て条件を直すと、過去への当てはめすぎになる。",
        "税金は入っていない。",
    ]
    check = bt.data_check(hist)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "backtest.json", {"generated_at": iso_jst(now_ms), "summary": summary, "summary_no_halt": nohalt,
                                       "data_check": check, "notes": notes, "curve": res["curve"],
                                       "trades": res["trades"], "momentum_risk_curve": res["momentum_risk_curve"],
                                       "momentum_risk_trades": res["momentum_risk_trades"]}, indent=None)
    with open(out / "backtest_signals.csv", "w", encoding="utf-8") as f:
        f.write("time,pair,signal,direction,thin,status,side,r,why,hours\n")
        for s in res["signals"]:
            o = s.get("outcome") or {}
            f.write(",".join(str(x) for x in (s["time"], s["pair"], s["id"], s["direction"] or "", int(s["thin"]),
                                               o.get("status", "対象外"), o.get("side", ""), o.get("r", ""),
                                               o.get("why", ""), o.get("hours", ""))) + "\n")
    md = bt.to_markdown(summary, check, notes, nohalt, cfg)
    (out / "backtest.md").write_text(md, encoding="utf-8")
    print(md)


def _day_ms(text: str) -> int:
    from datetime import datetime, timezone
    return int(datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


def _replay_setup(args):
    from . import replay

    cfg, defs = load_toml("config.toml"), load_toml("signals.toml").get("signal", [])
    now_ms = int(time.time() * 1000)
    start_ms, end_ms = _day_ms(args.start), _day_ms(args.end)
    hist = history.download(history.Store(args.hist), cfg, start_ms, end_ms, now_ms, workers=args.workers,
                            log=lambda *_: None)
    exclude = set()
    if args.exclude:                                       # 前の回の結果に載っているシグナルは使わない
        for r in read_json(args.exclude)["rows"]:
            exclude.add((r["time"], r["pair"], r["signal"]))
    cases, key, rp = replay.build_cases(hist, cfg, defs, start_ms, end_ms, _day_ms(args.since), _day_ms(args.until),
                                        args.n, args.seed, exclude)
    return cfg, cases, key, rp


def cmd_replay_cases(args) -> None:
    """判断テストのケースを作る。どのケースがいつのシグナルかは、公開される場所に書かない。"""
    cfg, cases, key, rp = _replay_setup(args)
    out = Path(args.out)
    write_json(out / "cases.json", cases, indent=None)
    write_json(Path(args.hist) / "replay_key.json", key)
    if args.gap_days > 0:
        from . import replay
        groups = replay.bundle(key, args.gap_days * 24 * H, args.bundle_size, args.seed)
        write_json(out / "bundles.json", groups, indent=None)
        print(f"束は{len(groups)}個（同じ束のケースは{args.gap_days}日以上離してある）")
    print(f"{len(cases)}件のケースを作りました（{out / 'cases.json'}、{(out / 'cases.json').stat().st_size:,}バイト）")


def cmd_replay_score(args) -> None:
    """判断を採点する。ケースを作り直して、判断に使われたものと同じであることを確かめてから採点する。"""
    from . import replay

    cfg, cases, key, rp = _replay_setup(args)
    out = Path(args.out)
    if read_json(out / "cases.json") != json.loads(json.dumps(cases)):
        raise SystemExit("作り直したケースが、判断に使われた cases.json と一致しません。採点を中止します。")
    decisions = read_json(args.decisions)
    if not isinstance(decisions, list):
        raise SystemExit(f"{args.decisions} が読めません")
    groups = read_json(args.bundles) if args.bundles else None
    total = len(key)
    if args.only_decided:                                  # 判断が出なかったケースは採点から外す
        decided = {d.get("id") for d in decisions if isinstance(d, dict)}
        key = [k for k in key if k["id"] in decided]
    res = replay.score(rp, cfg, key, decisions, batch_size=args.batch, groups=groups)
    c = cfg["costs"]
    meta = {"since": args.since, "until": args.until, "notes": [
        "ケースには日付を入れず、判断した Claude は結果を知らない状態で判断した。対象期間は、判断した Claude の知識の範囲より後。",
        "当時のニュースと板は再現できないため渡していない。保有はなし、資産100万円の状態で、1件ずつ独立に判断させた。",
        "「決まった形」は比較口座と同じ（損切り＝日足の値幅の2倍、利益確定＝4倍、最長10日）。",
        "「自分の計画」は Claude が決めた損切り・利益確定・量を、本番と同じ上限の確認にかけてから約定させた。"
        "本番には保有期限がないが、ここでは10日で手仕舞いとした。",
        "約定は、シグナルを検知した時刻に始まる1時間足の始値。コストは本番と同じ設定"
        f"（手数料 片道{c['taker_fee_bps'] / 100:g}%、約定のずれ {c['slippage_bps'] / 100:g}%〜{c['slippage_bps_thin'] / 100:g}%、空売りの金利）。",
        "誤差の目安は標準誤差。平均の差がこれの2倍より小さいときは、偶然でも起こりうる。",
    ] + (["ケースは最大3件ずつ束にして渡した。同じ束のケース同士は67日以上離してあり、"
          "別のケースのデータに「その後」が写ることはない（採点時に機械的に確認している）。"] if args.bundles else
         [f"ケースは{args.batch}件ずつ束にして渡した。同じ束の別のケースに「その後」が写っていたものがあり、"
          "判断した Claude の一部がそれに気づいて報告した。使っていないとの報告だが、影響は否定できない。"]
         if args.batch > 1 else [])}
    if args.only_decided and len(key) < total:
        meta["notes"].append(f"用意した{total}件のうち、判断まで進んだのは{len(key)}件。残りは利用上限に達して判断できなかったため、採点に含めていない。")
    leaked = [r["id"] for r in res["rows"] if r["leak"]]
    if args.bundles and leaked:
        raise SystemExit(f"束の中で時期が重なっているケースがあります: {leaked}")
    write_json(out / "result.json", {"generated_at": iso_jst(int(time.time() * 1000)), **res, "meta": meta}, indent=None)
    md = replay.to_markdown(res, meta)
    (out / "result.md").write_text(md, encoding="utf-8")
    print(md)


def cmd_momentum(args) -> None:
    """日足での「勢い」の検証。結果は reports/momentum.* に書く。本番の口座には触れない。"""
    from datetime import datetime, timezone

    from . import momentum

    cfg = load_toml("config.toml")
    now_ms = int(time.time() * 1000)
    this_year = datetime.fromtimestamp(now_ms / 1000, timezone.utc).year
    years = [str(y) for y in range(2017, this_year + 1)]
    store, c = history.Store(args.hist), cfg["costs"]
    results, grids, all_bars, all_costs = {}, {}, {}, {}
    for pair in cfg["universe"]["always"]:
        bars, _ = history.fetch_candles(store, pair, "1day", years, {y for y in years if int(y) < this_year}, workers=1)
        bars = [b for b in bars if b[5] + 24 * H <= now_ms and b[3] > 0]           # 完成した日足だけ
        fee = c.get("taker_fee_bps_override", {}).get(pair, c["taker_fee_bps"])
        cost = (fee + c["slippage_bps"]) / 10_000
        all_bars[pair], all_costs[pair] = bars, cost
        r = momentum.run_asset(bars, cost)
        print(f"{pair}: 日足 {len(bars)}本" + ("" if r else "（検証に必要な日数が足りない）"))
        if pair == "btc_jpy" and os.environ.get("MOM_DEBUG"):       # 確認用：200日平均の売買を1年ぶん表示する
            bs = sorted(bars, key=lambda b: b[5])
            closes = [b[3] for b in bs]
            on = momentum.sma_on(closes)
            start = next(i for i, x in enumerate(on) if x is not None) + 1
            sim = momentum.simulate(bs, [None if x is None else float(x) for x in on], cost, start)
            for t, target, o, value in sim["log"]:
                d = iso_jst(bs[t][5])[:10]
                if d[:4] == os.environ["MOM_DEBUG"]:
                    avg = sum(closes[t - 200:t]) / 200
                    print(f"  {d} {'買う' if target else '売る'} 始値 {o:,.0f} 前日終値 {closes[t - 1]:,.0f} 200日平均 {avg:,.0f} 資産 {value:.4f}")
        if r:
            results[pair], grids[pair] = r, momentum.grid(bars, cost)
    periods = [(f"{y}年", f"{y}-01-01", f"{y + 1}-01-01") for y in range(2018, this_year + 1)]
    periods += [("2021〜2023年", "2021-01-01", "2024-01-01"), (f"2024年〜{this_year}年", "2024-01-01", f"{this_year + 1}-01-01")]
    cost_note = (f"片道で手数料{c['taker_fee_bps'] / 100:g}%（BTCは{c['taker_fee_bps_override'].get('btc_jpy', c['taker_fee_bps']) / 100:g}%）"
                 f"＋約定のずれ{c['slippage_bps'] / 100:g}%")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    # 複数の銘柄をまとめた場合。Codex の提案 002 の検証と同じ期間を、こちらの実装で計算する。
    day = lambda text: int(datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
    core, two = list(cfg["universe"]["always"]), ["btc_jpy", "eth_jpy"]
    windows = []
    for label, pairs, a, b, mult in (("2026-03-01〜2026-12-16", core, "2026-03-01", "2026-12-17", 1),
                                     ("2026-03-01〜2026-12-16", ["btc_jpy"], "2026-03-01", "2026-12-17", 1),
                                     ("2019-01-01〜2026-12-16（長い期間）", ["xrp_jpy"], "2019-01-01", "2026-12-17", 1),
                                     ("2022-01-01〜2026-12-16（長い期間）", ["btc_jpy", "xrp_jpy", "eth_jpy"], "2022-01-01", "2026-12-17", 1),
                                     ("2024-01-01〜2026-12-16（長い期間）", ["doge_jpy"], "2024-01-01", "2026-12-17", 1),
                                     ("2019-01-01〜2026-12-16（長い期間）", ["btc_jpy"], "2019-01-01", "2026-12-17", 1),
                                     ("2022-01-01〜2026-12-16（長い期間）", two, "2022-01-01", "2026-12-17", 1),
                                     ("2024-05-01〜2026-11-30", two, "2024-05-01", "2026-12-01", 1),
                                     ("2024-05-01〜2025-12-31", two, "2024-05-01", "2026-01-01", 1),
                                     ("2026-01-01〜2026-11-30", two, "2026-01-01", "2026-12-01", 1),
                                     ("2024-05-01〜2026-11-30（コスト2倍）", two, "2024-05-01", "2026-12-01", 2)):
        res = None
        if all(p in all_bars for p in pairs):
            res = momentum.portfolio_window({p: all_bars[p] for p in pairs}, {p: all_costs[p] * mult for p in pairs},
                                            day(a), day(b))
        windows.append({"label": label, "pairs": "、".join(p.split("_")[0].upper() for p in pairs), "result": res})
    # 買い・空売り・現金の切り替え。Codex の提案 004・005 を、こちらで書き起こした計算（momentum.switching）で確かめる。
    switch, short_grid = {}, []
    if all(p in all_bars for p in two):
        bt, fric = cfg.get("backtest", {}), {}
        for p in two:
            fee = c.get("taker_fee_bps_override", {}).get(p, c["taker_fee_bps"])
            fric[p] = ((fee + c["slippage_bps"] + bt.get("spread_bps", 0) / 2) / 10_000,
                       (fee + c["slippage_bps_thin"] + bt.get("spread_bps_thin", 0) / 2) / 10_000)
        two_bars = {p: all_bars[p] for p in two}
        common = dict(thin_turnover=c["thin_turnover_jpy"], interest=c["short_interest_daily_bps"] / 10_000)
        rules = {"fixed": (0.25, 0.05, False), "gate": (0.25, 0.05, True), "size": (0.30, 0.10, False),
                 "dynamic": (0.30, 0.10, True), "no_short": (0.30, 0.0, True), "short_only": (0.0, 0.096, False)}
        spans = [("通算 2025-01-01〜2026-12-16", "2025-01-01", "2026-12-17"), ("2022年", "2022-01-01", "2023-01-01"),
                 ("2023年", "2023-01-01", "2024-01-01"), ("2024年", "2024-01-01", "2025-01-01"),
                 ("2025年", "2025-01-01", "2026-01-01"), ("2026年（12-16まで）", "2026-01-01", "2026-12-17"),
                 ("2022〜2024年", "2022-01-01", "2025-01-01"), ("5年通し 2022-01-01〜2026-12-16", "2022-01-01", "2026-12-17")]
        for label, a, b in spans:
            switch[label] = {
                name + suffix: momentum.switching(two_bars, fric, day(a), day(b), buy, sell, gate,
                                                  delay=delay, cost_mult=mult, **common)
                for suffix, delay, mult in (("", 1, 1.0), ("_double", 1, 2.0), ("_delay", 2, 1.0))
                for name, (buy, sell, gate) in rules.items()}
        a, b = spans[-1][1:]
        short_grid = [{"ma_days": ma, "lookback": lb, "stop": st,
                       "result": momentum.switching(two_bars, fric, day(a), day(b), 0.0, 0.096, False, stop=st,
                                                    ma_days=ma, lookback=lb, **common)}
                      for ma in (100, 200) for lb in (28, 56) for st in (0.03, 0.05, 0.10, None)]
    md = momentum.to_markdown(results, grids, periods, cost_note, windows, switch, short_grid)
    # 前向きの比較（cbot/forward.py）に固定した計算を、研究と同じ期間で再生して、研究の表と突き合わせる
    fwd_check = {}
    if all(p in all_bars for p in two):
        from . import forward
        try:
            fwd_check = forward.backcheck({p: all_bars[p] for p in two}, cfg)
        except Exception as e:
            fwd_check = {"error": f"{type(e).__name__}: {e}"}
        published = {"dynamic": "+30.1% / -8.5% / 0.93", "volume": "+29.7% / -6.2% / 1.01", "meta": "+29.6% / -4.8% / 1.42"}
        L = ["", "## 前向きの比較に使う計算の確かめ", "",
             "`cbot/forward.py` に固定した計算を、研究（提案 008・009）と同じ期間・同じ区切りで再生したもの。損益 / 最大下落 / シャープ。", ""]
        if "rules" in fwd_check:
            L += [f"期間 {fwd_check['start']}〜{fwd_check['end']}、BTC・ETH。機械学習の学習件数: "
                  + "、".join(str(t.get("samples", t.get("error"))) for t in fwd_check["training"]) + "。", "",
                  "| ルール | 固定した計算 | 研究の表 | 売買 |", "|---|---|---|---|"]
            for name, r in fwd_check["rules"].items():
                cell = r["error"] if "error" in r else f"{r['return_pct']:+.1f}% / -{r['max_dd_pct']:.1f}% / {r['sharpe']}"
                L.append(f"| {forward.LABELS[name]} | {cell} | {published.get(name, '（この期間の表はない）')} | {r.get('trades', '–')} |")
        else:
            L.append(f"計算できなかった: {fwd_check.get('error')}")
        md += "\n".join(L) + "\n"
    (out / "momentum.md").write_text(md, encoding="utf-8")
    slim = {p: {**r, "dates": r["dates"][::7],
                "strategies": {n: {**s, "equity": [round(v, 4) for v in s["equity"][::7]]} for n, s in r["strategies"].items()}}
            for p, r in results.items()}
    write_json(out / "momentum.json", {"generated_at": iso_jst(now_ms), "results": slim, "grids": grids,
                                       "windows": windows, "switching": switch, "short_grid": short_grid,
                                       "forward_check": fwd_check}, indent=None)
    from research.verification import check_13_15              # 検証用のブランチだけ（main には入れない）
    check_13_15.main(Path("hist/ensemble"), out / "verify_pr13_15.json")
    print(md)


def cmd_probe_derivs(args) -> None:
    from . import derivs

    rows = derivs.probe()
    md = derivs.to_markdown(rows, fmt_jst(int(time.time() * 1000)))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "derivatives_probe.md").write_text(md, encoding="utf-8")
    print(md)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="cbot", description="仮想通貨の模擬売買（実際の発注はしません）")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("tick")
    sub.add_parser("apply")
    sub.add_parser("outlook-check")
    b = sub.add_parser("backtest")
    b.add_argument("--start", default="2025-01-01")
    b.add_argument("--end", default=None)
    b.add_argument("--hist", default="hist")
    b.add_argument("--out", default="reports")
    b.add_argument("--workers", type=int, default=3)
    for name in ("replay-cases", "replay-score"):
        r = sub.add_parser(name)
        r.add_argument("--start", default="2026-06-15")       # 再現を始める日（シグナルの間隔の初期化のため少し前から）
        r.add_argument("--end", default="2026-12-17")
        r.add_argument("--since", default="2026-07-01")       # ケースを選ぶ範囲
        r.add_argument("--until", default="2026-12-01")
        r.add_argument("--n", type=int, default=100)
        r.add_argument("--seed", type=int, default=1217)
        r.add_argument("--hist", default="hist")
        r.add_argument("--out", default="reports/replay")
        r.add_argument("--workers", type=int, default=3)
        r.add_argument("--exclude", default=None)             # 前の回の result.json（そこに載っているシグナルを外す）
        if name == "replay-cases":
            r.add_argument("--gap-days", type=int, default=0)  # 0より大きければ、時期が重ならない束を作る
            r.add_argument("--bundle-size", type=int, default=3)
        if name == "replay-score":
            r.add_argument("--bundles", default=None)          # 束の一覧（あれば --batch より優先）
            r.add_argument("--only-decided", action="store_true")
            r.add_argument("--decisions", default="reports/replay/decisions.json")
            r.add_argument("--batch", type=int, default=5)        # 判断する側に、何件ずつ束にして渡したか
    for name in ("momentum", "probe-derivs"):
        r = sub.add_parser(name)
        r.add_argument("--hist", default="hist")
        r.add_argument("--out", default="reports")
    args = p.parse_args(argv)
    {"tick": cmd_tick, "apply": cmd_apply, "backtest": cmd_backtest,
     "replay-cases": cmd_replay_cases, "replay-score": cmd_replay_score,
     "momentum": cmd_momentum, "probe-derivs": cmd_probe_derivs,
     "outlook-check": cmd_outlook_check}[args.cmd](args)
