import json
import shutil
from pathlib import Path

import pytest

from cbot import baseline, cli, status
from cbot.account import Account, Reject
from cbot.bitbank import select_universe
from cbot.decisions import apply_pending
from cbot.market import build
from cbot.signals import evaluate
from cbot.util import D, H, iso_jst, load_toml

ROOT = Path(__file__).resolve().parents[1]
CFG = load_toml(ROOT / "config.toml")
DEFS = load_toml(ROOT / "signals.toml")["signal"]
NOW = 1_797_465_600_000 + 9 * H + 5 * 60_000          # 日足・1時間足の区切りから5分後


def daily_bars(closes, vol=100.0, end=NOW):
    day0 = (end // D) * D - len(closes) * D            # 最後の足は「きのう」で完成済み
    return [[c, c * 1.01, c * 0.99, c, vol, day0 + i * D] for i, c in enumerate(closes)]


def hourly_bars(closes, vols=None, end=NOW):
    h0 = (end // H) * H - len(closes) * H              # 最後の足は直前の1時間で完成済み
    vols = vols or [10.0] * len(closes)
    return [[c, c * 1.001, c * 0.999, c, v, h0 + i * H] for i, (c, v) in enumerate(zip(closes, vols))]


def tick(price, vol=2000.0, spread=0.0002):
    return {"bid": price * (1 - spread / 2), "ask": price * (1 + spread / 2), "last": price, "vol": vol, "ts": NOW}


def make_market(pair="btc_jpy", d_closes=None, h_closes=None, h_vols=None, price=None):
    d_closes = d_closes or [100.0] * 60
    h_closes = h_closes or [100.0] * 200
    price = price or h_closes[-1]
    tickers = {pair: tick(price), "btc_jpy": tick(price if pair == "btc_jpy" else 7_000_000)}
    fetched = {"tickers": tickers, "pairs": [pair],
               "raw": {pair: {"daily": daily_bars(d_closes), "hourly": hourly_bars(h_closes, h_vols),
                              "depth": {"bids": [[price * 0.999, 5.0]], "asks": [[price * 1.001, 4.0]]}}}}
    return tickers, build(fetched, CFG, NOW)


def new_account():
    return Account.load("/nonexistent/account.json", CFG, NOW, 7_000_000)


def ids(fired):
    return sorted(f["id"] for f in fired)


# ---------- シグナル ----------
def test_level_break_fires_only_on_the_crossing_and_respects_cooldown():
    flat = [100.0] * 198
    _, m = make_market(h_closes=flat + [100.5, 102.0])            # 20日高値は 101。102 で上抜け
    cool = {}
    fired = evaluate(DEFS, m, new_account(), cool, CFG, NOW)
    assert "breakout_high" in ids(fired)
    hit = next(f for f in fired if f["id"] == "breakout_high")
    assert hit["direction"] == "up" and hit["facts"]["基準の値"] == pytest.approx(101.0)
    assert "breakout_high" not in ids(evaluate(DEFS, m, new_account(), cool, CFG, NOW + H))   # 24時間は再発しない
    _, m2 = make_market(h_closes=flat + [102.0, 102.5])           # すでに上にいる（またいでいない）
    assert "breakout_high" not in ids(evaluate(DEFS, m2, new_account(), {}, CFG, NOW))
    _, m3 = make_market(h_closes=flat + [99.5, 98.0])             # 20日安値 99 を下抜け
    low = next(f for f in evaluate(DEFS, m3, new_account(), {}, CFG, NOW) if f["id"] == "breakout_low")
    assert low["direction"] == "down" and low["short_allowed"] is True


def test_signals_are_driven_by_the_definition_file():
    _, m = make_market(h_closes=[100.0] * 198 + [100.5, 102.0])
    off = [dict(d, enabled=False) if d["id"] == "breakout_high" else d for d in DEFS]
    assert "breakout_high" not in ids(evaluate(off, m, new_account(), {}, CFG, NOW))
    extra = DEFS + [{"id": "breakout_high_5", "label": "5日高値", "type": "level_break", "side": "high",
                     "lookback_days": 5, "cooldown_hours": 1}]
    assert "breakout_high_5" in ids(evaluate(extra, m, new_account(), {}, CFG, NOW))   # 条件違いを足せる
    with pytest.raises(KeyError):
        evaluate([{"id": "x", "type": "no_such_type"}], m, new_account(), {}, CFG, NOW)


def test_volume_surge_and_sharp_move_and_ma_cross():
    wobble = [100.0 + (0.1 if i % 2 else 0.0) for i in range(199)]
    _, m = make_market(h_closes=wobble + [100.9], h_vols=[10.0] * 199 + [45.0])
    f = next(x for x in evaluate(DEFS, m, new_account(), {}, CFG, NOW) if x["id"] == "volume_surge")
    assert f["direction"] == "up" and f["facts"]["出来高の倍率"] == pytest.approx(4.5)
    _, quiet = make_market(h_closes=wobble + [100.9], h_vols=[10.0] * 200)          # 出来高が伴わない
    assert "volume_surge" not in ids(evaluate(DEFS, quiet, new_account(), {}, CFG, NOW))

    _, m = make_market(h_closes=[100.0] * 196 + [99.0, 98.0, 97.0, 96.0])            # 4時間で -4%（普段の1日は約2%）
    f = next(x for x in evaluate(DEFS, m, new_account(), {}, CFG, NOW) if x["id"] == "sharp_move")
    assert f["direction"] == "down"

    _, m = make_market(d_closes=[100.0] * 58 + [99.0, 103.0])                         # 50日平均を上にまたぐ
    f = next(x for x in evaluate(DEFS, m, new_account(), {}, CFG, NOW) if x["id"] == "trend_cross")
    assert f["direction"] == "up"
    _, m = make_market(d_closes=[100.0] * 58 + [103.0, 104.0])                        # すでに上
    assert "trend_cross" not in ids(evaluate(DEFS, m, new_account(), {}, CFG, NOW))


def test_position_milestone_fires_once_per_position():
    tickers, m = make_market(price=100.0)
    a = new_account()
    plan = a.plan_open("btc_jpy", "long", 98.0, 1.0, tickers["btc_jpy"], 1e9, 1_000_000, tickers)
    a.open("btc_jpy", "long", plan, 98.0, None, NOW, {})
    tickers2, m2 = make_market(price=105.0)                                           # 損切り幅(約2)の2倍超
    cool = {}
    assert "position_milestone" in ids(evaluate(DEFS, m2, a, cool, CFG, NOW + H))
    assert "position_milestone" not in ids(evaluate(DEFS, m2, a, cool, CFG, NOW + 30 * H))


# ---------- 模擬口座 ----------
def test_long_roundtrip_costs_and_risk_sizing():
    t = {"btc_jpy": tick(100.0)}
    a = new_account()
    plan = a.plan_open("btc_jpy", "long", 95.0, 1.0, t["btc_jpy"], 1e12, 1_000_000, t)
    fill = t["btc_jpy"]["ask"] * 1.0005
    assert plan["fill"] == pytest.approx(fill)
    loss_if_stopped = plan["qty"] * ((fill - 95.0) + fill * 0.001 + 95.0 * 0.001)
    assert loss_if_stopped == pytest.approx(10_000, rel=0.01)           # 資産の1%
    a.open("btc_jpy", "long", plan, 95.0, None, NOW, {})
    assert a.s["cash"] == pytest.approx(1_000_000 - plan["qty"] * fill * 1.001)
    trade = a.market_close("btc_jpy", t["btc_jpy"], 1e12, NOW + H, "判断による手仕舞い")
    assert trade["pnl"] < 0 and a.positions == {}                        # 値動きゼロでもコスト分は損
    assert a.equity(t) == pytest.approx(1_000_000 + trade["pnl"], abs=1)


def test_short_profit_loss_and_interest():
    t = {"eth_jpy": tick(200_000.0), "btc_jpy": tick(7_000_000)}
    a = new_account()
    plan = a.plan_open("eth_jpy", "short", 210_000.0, 1.0, t["eth_jpy"], 1e12, 1_000_000, t)
    a.open("eth_jpy", "short", plan, 210_000.0, None, NOW, {})
    assert a.s["cash"] == 1_000_000                                      # 空売りでは現金は動かない
    down = {"eth_jpy": tick(180_000.0), "btc_jpy": tick(7_000_000)}
    assert a.equity(down) > 1_000_000
    trade = a.market_close("eth_jpy", down["eth_jpy"], 1e12, NOW + 2 * D, "判断による手仕舞い")
    gross = plan["qty"] * (plan["fill"] - down["eth_jpy"]["ask"] * 1.0005)
    interest = plan["qty"] * plan["fill"] * 0.0004 * 2
    assert 0 < trade["pnl"] < gross - interest + 1                       # 手数料と利息のぶん小さい
    with pytest.raises(Reject):
        a.plan_open("ltc_jpy", "short", 8000.0, 1.0, tick(7000.0), 1e12, 1_000_000, t)   # 空売りの対象外


def test_stop_and_take_profit_are_executed_mechanically():
    t = {"btc_jpy": tick(100.0)}

    def opened(tp=None):
        a = new_account()
        plan = a.plan_open("btc_jpy", "long", 95.0, 1.0, t["btc_jpy"], 1e12, 1_000_000, t, tp)
        a.open("btc_jpy", "long", plan, 95.0, tp, NOW, {})
        return a

    bar = lambda o, h, l, c, k=1: [o, h, l, c, 10.0, (NOW // H + k) * H]
    a = opened()
    assert a.check_exits("btc_jpy", [bar(100, 101, 96, 99)], t["btc_jpy"], 1e12, NOW + H) == []
    ev = a.check_exits("btc_jpy", [bar(99, 99.5, 94, 96, 2)], t["btc_jpy"], 1e12, NOW + 2 * H)
    assert ev[0]["why"] == "損切り" and ev[0]["exit"] == pytest.approx(95.0 * 0.9995)
    a = opened()
    ev = a.check_exits("btc_jpy", [bar(90, 91, 88, 89)], t["btc_jpy"], 1e12, NOW + H)     # 窓を開けて下落
    assert ev[0]["exit"] == pytest.approx(90.0 * 0.9995)                                   # 損切り価格では売れない
    a = opened(tp=110.0)
    ev = a.check_exits("btc_jpy", [bar(100, 111, 94, 100)], t["btc_jpy"], 1e12, NOW + H)  # 同じ足で両方
    assert ev[0]["why"] == "損切り"
    a = opened(tp=110.0)
    ev = a.check_exits("btc_jpy", [bar(100, 111, 99, 110)], t["btc_jpy"], 1e12, NOW + H)
    assert ev[0]["why"] == "利益確定" and ev[0]["pnl"] > 0
    a = opened()
    before = [100, 101, 90, 99, 10.0, (NOW // H) * H]                                      # 建てる前に始まった足
    assert a.check_exits("btc_jpy", [before], t["btc_jpy"], 1e12, NOW + H) == []
    assert a.check_exits("btc_jpy", [], tick(94.0), 1e12, NOW + H)[0]["why"] == "損切り"   # 現在値でも判定


def test_hard_limits_clamp_or_reject_whatever_the_decision_says():
    t = {"btc_jpy": tick(100.0), "xrp_jpy": tick(100.0)}
    a = new_account()
    plan = a.plan_open("btc_jpy", "long", 99.0, 50.0, t["btc_jpy"], 1e12, 1_000_000, t)    # 50%のリスクを要求
    assert plan["risk_pct"] <= 2.0 and plan["qty"] * plan["fill"] <= 300_000 + 1          # 2%と30%に抑える
    assert any("1回の損失上限" in c for c in plan["clamps"]) and any("30%" in c for c in plan["clamps"])
    thin = a.plan_open("btc_jpy", "long", 95.0, 2.0, t["btc_jpy"], 5_000_000, 1_000_000, t)
    assert thin["qty"] * thin["fill"] <= 50_000 + 1                                         # 売買代金の1%まで
    short = a.plan_open("xrp_jpy", "short", 101.0, 1.0, t["xrp_jpy"], 1e12, 1_000_000, t)
    assert short["risk_pct"] <= 1.0 and short["qty"] * short["fill"] <= 300_000 + 1
    for kwargs in ({"stop": None}, {"stop": 101.0}, {"stop": 99.9}, {"stop": 60.0}):       # なし・逆側・近すぎ・遠すぎ
        with pytest.raises(Reject):
            a.plan_open("btc_jpy", "long", kwargs["stop"], 1.0, t["btc_jpy"], 1e12, 1_000_000, t)
    a.open("btc_jpy", "long", plan, 99.0, None, NOW, {})
    with pytest.raises(Reject):
        a.plan_open("btc_jpy", "long", 99.0, 1.0, t["btc_jpy"], 1e12, 1_000_000, t)        # 同じ銘柄の重ね持ち


def test_brake_halves_risk_and_halt_closes_everything():
    t = {"btc_jpy": tick(100.0), "xrp_jpy": tick(100.0)}
    a = new_account()
    a.s["peak"] = 1_250_000                                                                 # 最高値から20%減
    plan = a.plan_open("btc_jpy", "long", 95.0, 2.0, t["btc_jpy"], 1e12, 1_000_000, t)
    assert plan["risk_pct"] <= 1.0 and any("半分" in c for c in plan["clamps"])
    a.open("btc_jpy", "long", plan, 95.0, None, NOW, {})
    a.s["peak"] = 1_500_000                                                                 # 30%減を超えた
    events = a.enforce_halt(t, {"btc_jpy": 1e12}, NOW + H)
    assert events[0]["why"] == "口座全体の損失上限" and a.positions == {} and a.halted
    with pytest.raises(Reject):
        a.plan_open("xrp_jpy", "long", 95.0, 1.0, t["xrp_jpy"], 1e12, a.equity(t), t)


def test_universe_adds_liquid_pairs_only():
    tickers = {p: tick(100.0, vol=1e7) for p in CFG["universe"]["always"]}
    tickers["sui_jpy"] = tick(85.0, vol=400_000)        # 3400万円
    tickers["bat_jpy"] = tick(9.0, vol=1_000_000)       # 900万円
    u = select_universe(tickers, CFG)
    assert "sui_jpy" in u and "bat_jpy" not in u and u[:5] == CFG["universe"]["always"]


# ---------- 判断の適用 ----------
def write_decision(root, name, actions, decided_ms=NOW, **extra):
    d = {"decided_at": iso_jst(decided_ms), "view": "テスト", "actions": actions, **extra}
    p = root / "decisions" / "pending"
    p.mkdir(parents=True, exist_ok=True)
    (p / name).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def test_decisions_are_validated_applied_and_archived(tmp_path):
    t = {p: tick(100.0, vol=1e7) for p in CFG["universe"]["always"]}
    a = new_account()
    write_decision(tmp_path, "20261217-0900-a.json", [
        {"action": "open", "pair": "btc_jpy", "side": "long", "risk_pct": 1.0, "stop": 95.0, "price_seen": 100.0, "reason": "テスト"},
        {"action": "open", "pair": "eth_jpy", "side": "long", "risk_pct": 1.0, "reason": "損切りなし"},
        {"action": "open", "pair": "xrp_jpy", "side": "short", "risk_pct": 1.0, "stop": 104.0, "price_seen": 90.0},
        {"action": "open", "pair": "zzz_jpy", "side": "long", "risk_pct": 1.0, "stop": 1.0},
        {"action": "skip", "pair": "sol_jpy", "reason": "出来高が伴わない"},
        {"action": "explode"},
    ], signals=["breakout_high:btc_jpy@2026-12-17T09"])
    res = apply_pending(a, t, CFG, NOW + 60_000, tmp_path)
    st = [o["status"] for o in res[0]["outcomes"]]
    assert st == ["実行", "実行せず", "実行せず", "実行せず", "見送り（判断）", "実行せず"]
    assert "損切り" in res[0]["outcomes"][1]["reason"] and "離れすぎ" in res[0]["outcomes"][2]["reason"]
    assert set(a.positions) == {"btc_jpy"} and res[0]["signals"] == ["breakout_high:btc_jpy@2026-12-17T09"]
    assert not list((tmp_path / "decisions" / "pending").glob("*.json"))
    saved = json.loads((tmp_path / "decisions" / "applied" / "20261217-0900-a.json").read_text(encoding="utf-8"))
    assert saved["result"][0]["status"] == "実行" and saved["applied_at"]

    write_decision(tmp_path, "20261217-1000-b.json", [
        {"action": "set_stop", "pair": "btc_jpy", "stop": 97.0},
        {"action": "set_stop", "pair": "btc_jpy", "stop": 120.0},
        {"action": "open", "pair": "sol_jpy", "side": "long", "risk_pct": 1.0, "stop": 95.0},
        {"action": "close", "pair": "btc_jpy", "fraction": 0.5},
    ], decided_ms=NOW - 3 * H)                                            # 3時間前の判断
    res = apply_pending(a, t, CFG, NOW + 60_000, tmp_path)
    st = [o["status"] for o in res[0]["outcomes"]]
    assert st == ["実行", "実行せず", "実行せず", "実行"]                   # 古い判断でも、守りの操作は実行する
    assert a.positions["btc_jpy"]["stop"] == 97.0 and len(a.s["trades"]) == 1

    (tmp_path / "decisions" / "pending" / "broken.json").write_text("{not json", encoding="utf-8")
    res = apply_pending(a, t, CFG, NOW + 60_000, tmp_path)
    assert res[0]["outcomes"][0]["status"] == "実行せず"


def test_baseline_follows_signals_without_judgment():
    tickers, m = make_market(h_closes=[100.0] * 198 + [100.5, 102.0], price=102.0)
    b = new_account()
    fired = evaluate(DEFS, m, new_account(), {}, CFG, NOW)
    ev = baseline.step(b, fired, m, tickers, CFG, NOW)
    pos = b.positions["btc_jpy"]
    assert ev and pos["side"] == "long" and pos["stop"] < pos["entry"] < pos["take_profit"]
    ev = baseline.step(b, [], m, tickers, CFG, NOW + 11 * D)             # 保有期限
    assert ev[0]["why"] == "保有期限" and b.positions == {}


# ---------- 毎時の処理を通しで ----------
class FakeBitbank:
    closes = [100.0] * 198 + [100.5, 102.0]

    def tickers(self):
        t = {p: tick(100.0, vol=1e7) for p in CFG["universe"]["always"]}
        t["btc_jpy"] = tick(self.closes[-1], vol=1e7)
        return t

    def daily(self, pair, now_ms):
        return daily_bars([100.0] * 60, end=now_ms)

    def hourly(self, pair, now_ms):
        closes = self.closes if pair == "btc_jpy" else [100.0] * 200
        return hourly_bars(closes, end=now_ms)

    def depth(self, pair):
        return {"bids": [[99.9, 5.0]], "asks": [[100.1, 4.0]]}

    def candles(self, pair, ctype, key):          # 長い日足は返さない（「勢い」の口座は判定待ちのまま）
        return []


def test_tick_end_to_end_records_signal_and_applies_a_decision(tmp_path, monkeypatch):
    for f in ("config.toml", "signals.toml"):
        shutil.copy(ROOT / f, tmp_path / f)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "Bitbank", FakeBitbank)
    out = tmp_path / "gh_output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))

    cli.main(["tick"])
    assert "fired=true" in out.read_text() and "commit=true" in out.read_text()
    pending = json.loads(Path("signals/pending.json").read_text(encoding="utf-8"))
    assert "breakout_high" in [s["id"] for s in pending] and all(s["pair"] == "btc_jpy" for s in pending)
    snap = json.loads(Path("data/snapshot.json").read_text(encoding="utf-8"))
    assert snap["account"]["equity"] == 1_000_000 and len(snap["pairs"]) == 5
    assert snap["pairs"]["btc_jpy"]["hourly_bars"][-1][4] == 102.0 and snap["limits"]["risk_pct_long"] == 2.0
    payload = Path(".tick_payload.txt").read_text(encoding="utf-8")
    assert "btc_jpy" in payload and "高値更新" in payload and pending[0]["key"] in payload
    assert json.loads(Path("state/baseline.json").read_text(encoding="utf-8"))["positions"]["btc_jpy"]["side"] == "long"
    text = Path("STATUS.md").read_text(encoding="utf-8")
    assert "判断待ちのシグナル" in text and "高値更新" in text and "実際の発注はしていません" in text

    import time
    write_decision(tmp_path, "20261217-0910-btc.json", [
        {"action": "open", "pair": "btc_jpy", "side": "long", "risk_pct": 1.0, "stop": 97.0, "price_seen": 102.0,
         "reason": "20日高値を出来高を伴って上抜け"}],
        decided_ms=int(time.time() * 1000), signals=[s["key"] for s in pending])
    out.write_text("")
    cli.main(["apply"])
    assert "commit=true" in out.read_text()
    acct = json.loads(Path("state/account.json").read_text(encoding="utf-8"))
    assert acct["positions"]["btc_jpy"]["stop"] == 97.0
    assert json.loads(Path("signals/pending.json").read_text(encoding="utf-8")) == []     # 判断済みになった
    text = Path("STATUS.md").read_text(encoding="utf-8")
    assert "20日高値を出来高を伴って上抜け" in text and "| btc_jpy | 買い |" in text

    out.write_text("")
    cli.main(["tick"])                                                                     # 2回目：同じシグナルは再発しない
    assert "fired=false" in out.read_text()
    assert len(Path("signals/log.jsonl").read_text(encoding="utf-8").splitlines()) == len(pending)


def test_risk_momentum_is_persisted_without_firing_claude_or_modifying_other_accounts(tmp_path, monkeypatch):
    class Quiet(FakeBitbank):
        closes = [102.0] * 200

        def candles(self, pair, ctype, key):
            return self.daily(pair, NOW)

        def daily(self, pair, now_ms):
            return daily_bars([100.0] * 393 + [102.0], end=now_ms)

    shutil.copy(ROOT / "config.toml", tmp_path)
    monkeypatch.chdir(tmp_path)
    Path("signals.toml").write_text("signal = []")
    monkeypatch.setattr(cli, "Bitbank", Quiet)
    monkeypatch.setattr(cli.time, "time", lambda: NOW / 1000)
    out = tmp_path / "gh_output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    cli.main(["tick"])
    state = Path(cli.MOMENTUM_RISK).read_text()
    pure = Path(cli.MOMO).read_text()
    assert "pairs" in json.loads(pure) and "accounts" not in json.loads(pure)
    assert sum(len(a["positions"]) for a in json.loads(state)["accounts"]) == 2
    assert "fired=false" in out.read_text() and "commit=true" in out.read_text()
    assert not Path(".tick_payload.txt").read_text()
    assert not Path(cli.LOG).exists()
    for f in (cli.ACCOUNT, cli.BASELINE):
        assert not json.loads(Path(f).read_text())["positions"]
    cli.main(["tick"])
    cli.main(["apply"])
    assert "28日モメンタム" in Path("STATUS.md").read_text()
    assert Path(cli.MOMENTUM_RISK).read_text() == state
    assert Path(cli.MOMO).read_text() == pure
