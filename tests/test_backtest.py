import copy
import random
from pathlib import Path

import pytest

from cbot import backtest as bt
from cbot import history
from cbot.bitbank import BitbankError
from cbot.util import D, H, load_toml

ROOT = Path(__file__).resolve().parents[1]
CFG = load_toml(ROOT / "config.toml")
DEFS = load_toml(ROOT / "signals.toml")["signal"]
T0 = 1_750_000_000_000 // D * D                      # ある日の0時（UTC）


def to_daily(hourly):
    days = {}
    for o, h, l, c, v, ts in hourly:
        d = days.setdefault(ts // D * D, [o, h, l, c, 0.0, ts // D * D])
        d[1], d[2], d[3], d[4] = max(d[1], h), min(d[2], l), c, d[4] + v
    return [days[k] for k in sorted(days)]


def walk(seed, days=90, price=1_000_000.0, vol=10.0, sigma=0.006):
    rnd, bars = random.Random(seed), []
    for i in range(days * 24):
        o = price
        price = o * (1 + rnd.gauss(0, sigma))
        hi, lo = max(o, price) * (1 + abs(rnd.gauss(0, sigma / 3))), min(o, price) * (1 - abs(rnd.gauss(0, sigma / 3)))
        v = vol * (4 if rnd.random() < 0.03 else 1) * rnd.uniform(0.5, 1.5)
        bars.append([o, hi, lo, price, v, T0 + i * H])
    return bars


def make_hist(seeds=(1, 2)):
    hourly = {"btc_jpy": walk(seeds[0]), "eth_jpy": walk(seeds[1], price=300_000.0, vol=40.0)}
    return {"hourly": hourly, "daily": {p: to_daily(b) for p, b in hourly.items()}}


def flat_hist(tail):
    """60日間ずっと100万円（日足の高値101万・安値99万）で、最後に tail の足が続く。"""
    bars = [[1_000_000.0, 1_010_000.0, 990_000.0, 1_000_000.0, 10.0, T0 + i * H] for i in range(60 * 24)]
    for k, (o, h, l, c) in enumerate(tail):
        bars.append([o, h, l, c, 10.0, T0 + (60 * 24 + k) * H])
    return {"hourly": {"btc_jpy": bars}, "daily": {"btc_jpy": to_daily(bars)}}


def strip(res):
    sig = [(s["t"], s["id"], s["pair"], s["direction"]) for s in res["signals"]]
    return res["trades"], sig, res["final"], res["curve"], res["max_dd_pct"]


def test_backtest_trades_on_synthetic_walk():
    res = bt.run(make_hist(), CFG, DEFS, T0 + 60 * D, T0 + 90 * D)
    s = bt.summarize(res)
    assert res["steps"] == 30 * 24 and len(res["signals"]) > 10 and len(res["trades"]) > 3
    assert s["signals"]["scored"] > 3 and s["baseline"]["fees"] > 0
    assert {r["side"] for r in s["signals"]["by_signal"]} == {"買い", "空売り"}
    assert "Claude の判断の成績ではありません" in bt.to_markdown(s, bt.data_check(make_hist()), ["x"], None, CFG)


def test_no_lookahead_results_do_not_depend_on_later_data():
    a = make_hist()
    X = T0 + 80 * D
    b = copy.deepcopy(a)
    rnd = random.Random(99)
    for pair in b["hourly"]:
        for bar in b["hourly"][pair]:
            if bar[5] >= X:                                   # X 以降は別の世界にする
                k = rnd.uniform(0.5, 2.0)
                bar[0], bar[1], bar[2], bar[3], bar[4] = bar[0] * k, bar[1] * k * 1.1, bar[2] * k * 0.9, bar[3] * k, bar[4] * 3
            elif bar[5] == X - H:                             # 最後の1時間は、始値だけ同じで中身を変える
                bar[1], bar[2], bar[3], bar[4] = bar[0] * 1.3, bar[0] * 0.7, bar[0] * 1.2, bar[4] * 9
        b["daily"][pair] = to_daily(b["hourly"][pair])
    ra = bt.run(a, CFG, DEFS, T0 + 60 * D, X, outcomes=False)
    rb = bt.run(b, CFG, DEFS, T0 + 60 * D, X, outcomes=False)
    assert len(ra["trades"]) > 2 and strip(ra) == strip(rb)
    full = bt.run(a, CFG, DEFS, T0 + 60 * D, T0 + 90 * D, outcomes=False)   # 長く回した結果の前半とも一致する
    early = [t for t in full["trades"] if t["closed_at"] <= ra["end"]]
    assert early == ra["trades"]


def test_entry_fills_at_next_open_with_costs_and_matches_signal_outcome():
    # 1時間足の終値が20日高値(101万)を上回る → 次の足の始値(102.5万)で買う → その後上昇して利益確定
    tail = [(1_000_000, 1_025_000, 1_000_000, 1_020_000), (1_025_000, 1_030_000, 1_020_000, 1_028_000)]
    tail += [(1_028_000 + 2_000 * k, 1_032_000 + 2_000 * k, 1_026_000 + 2_000 * k, 1_030_000 + 2_000 * k) for k in range(60)]
    hist = flat_hist(tail)
    start, end = T0 + 60 * D, T0 + 60 * D + len(tail) * H
    res = bt.run(hist, CFG, DEFS, start, end)
    sig = next(s for s in res["signals"] if s["id"] == "breakout_high")
    assert sig["t"] == start + H                               # 上抜けた足が完成した時刻に検知
    trade = res["trades"][0]
    ask = 1_025_000 * (1 + CFG["backtest"]["spread_bps"] / 2 / 10_000)
    assert trade["entry"] == pytest.approx(ask * (1 + CFG["costs"]["slippage_bps"] / 10_000), rel=1e-9)
    atr = 20_000.0                                             # 日足の値幅は毎日 101万-99万
    assert trade["why"] == "利益確定" and trade["exit"] == pytest.approx((ask + 4 * atr) * (1 - 0.0005), rel=1e-6)
    assert trade["pnl"] > 0 and trade["decision"] == "baseline:breakout_high"
    o = sig["outcome"]
    assert o["status"] == "決済" and o["why"] == "利益確定" and o["r"] == pytest.approx(trade["r_multiple"], abs=0.02)
    assert 1.8 < o["r"] < 2.0                                  # 4倍÷2倍=2R から、コストのぶんだけ小さい


def test_short_stop_out_and_outcome_costs():
    # 20日安値(99万)を下回る → 空売り → 急反発で損切り
    tail = [(1_000_000, 1_000_000, 975_000, 980_000), (975_000, 980_000, 970_000, 978_000),
            (978_000, 1_030_000, 978_000, 1_025_000), (1_025_000, 1_026_000, 1_020_000, 1_024_000)]
    hist = flat_hist(tail)
    start = T0 + 60 * D
    res = bt.run(hist, CFG, DEFS, start, start + len(tail) * H)
    trade = next(t for t in res["trades"] if t["side"] == "short")
    assert trade["why"] == "損切り" and trade["pnl"] < 0 and -1.2 < trade["r_multiple"] < -1.0   # 1Rとコスト
    o = next(s for s in res["signals"] if s["id"] == "breakout_low")["outcome"]
    assert o["side"] == "short" and o["why"] == "損切り" and o["r"] == pytest.approx(trade["r_multiple"], abs=0.02)


def test_halt_rule_can_be_switched_off_for_reference_only():
    cfg = copy.deepcopy(CFG)
    cfg["limits"]["halt_drawdown_pct"] = 0.5                   # すぐ止まる設定
    hist = make_hist()
    halted = bt.run(hist, cfg, DEFS, T0 + 60 * D, T0 + 90 * D, outcomes=False)
    free = bt.run(hist, cfg, DEFS, T0 + 60 * D, T0 + 90 * D, halt=False, outcomes=False)
    assert halted["halted_at"] and not free["halted_at"] and len(free["trades"]) > len(halted["trades"])
    assert halted["open_positions"] == 0


# ---------- データの取得と保存 ----------
class FakeCandles:
    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def candles(self, pair, ctype, key):
        self.calls.append(key)
        if key in self.fail:
            raise BitbankError("HTTP 500")
        day = int(key)
        return [[1.0, 2.0, 0.5, 1.5, 10.0, day * 1000 + i] for i in range(2)]


def test_fetch_candles_caches_only_final_days_and_stops_on_failure(tmp_path):
    store, fake = history.Store(tmp_path), FakeCandles()
    keys, final = ["20260101", "20260102", "20260103"], {"20260101", "20260102"}
    bars, n = history.fetch_candles(store, "btc_jpy", "1hour", keys, final, client_factory=lambda pause: fake)
    assert n == 3 and len(bars) == 6
    fake.calls.clear()
    bars, n = history.fetch_candles(store, "btc_jpy", "1hour", keys, final, client_factory=lambda pause: fake)
    assert fake.calls == ["20260103"] and len(bars) == 6       # 確定していない日だけ取り直す
    bad = FakeCandles(fail={"20260104"})
    with pytest.raises(BitbankError):                          # 取れない日があれば、作り物で埋めずに止まる
        history.fetch_candles(store, "btc_jpy", "1hour", keys + ["20260104"], final, client_factory=lambda pause: bad)


def test_day_keys_cover_range_with_margin():
    keys = history.day_keys(T0, T0 + 2 * D)
    assert len(keys) == 5 and keys == sorted(keys)


# ---------- 判断の再現テスト ----------
import json
import re

from cbot import replay


def _cases(n=8):
    hist = make_hist()
    return replay.build_cases(hist, CFG, DEFS, T0 + 60 * D, T0 + 90 * D, T0 + 61 * D, T0 + 79 * D, n, seed=7)


def test_cases_are_blinded_deterministic_and_point_in_time():
    cases, key, rp = _cases()
    again, key2, _ = _cases()
    assert cases == again and key == key2 and len(cases) == 8
    text = json.dumps(cases, ensure_ascii=False)
    assert not re.search(r"20\d\d-\d\d", text) and '"t"' not in text and "outcome" not in text and "std" not in text
    c, k = cases[0], key[0]
    assert c["id"] == k["id"] and c["pair"] == k["pair"] and c["hourly_bars"][-1][0] == "H-1" and len(c["hourly_bars"]) == 48
    # ケースの最後の足は、シグナルの時刻より前に完成した足（その時刻に始まる足は含まない）
    last_done = [b for b in rp.h[k["pair"]] if b[5] + H <= k["t"]][-1]
    assert c["hourly_bars"][-1][4] == pytest.approx(last_done[3], rel=1e-5)
    now_bar = next(b for b in rp.h[k["pair"]] if b[5] == k["t"])
    assert c["price"] == pytest.approx(now_bar[0], rel=1e-6)          # 現在値はその足の始値


def test_score_own_plan_matches_fixed_form_and_handles_skip_and_bad_orders():
    cases, key, rp = _cases()
    decisions = []
    for c, k in zip(cases, key):
        sign = 1 if k["direction"] == "up" else -1
        ref = c["ask"] if sign == 1 else c["bid"]
        atr = c["daily"]["atr20"]
        decisions.append({"id": c["id"], "action": "open", "side": "long" if sign == 1 else "short", "risk_pct": 1.0,
                          "stop": ref - sign * 2 * atr, "take_profit": ref + sign * 4 * atr, "score": 50, "reason": "x"})
    res = replay.score(rp, CFG, key, decisions)
    for r in res["rows"]:                                      # 同じ損切り・利益確定なら、2通りの採点は一致するはず
        assert r["own"]["status"] == "決済" and r["own"]["r"] == pytest.approx(r["std_r"], abs=0.03)
        assert r["taken_std_r"] == r["std_r"]
    s = res["summary"]
    assert s["std_taken"]["n"] == 8 and s["std_skipped"]["n"] == 0 and s["own_r"]["avg"] == pytest.approx(s["std_all"]["avg"], abs=0.03)

    decisions[0] = {"id": cases[0]["id"], "action": "skip", "score": 10, "reason": "見送り"}
    bad = dict(decisions[1]); bad["stop"] = bad["take_profit"]      # 損切りが反対側
    decisions[1] = bad
    flip = dict(decisions[2])                                       # シグナルと逆向きに建てる
    flip["side"] = "short" if flip["side"] == "long" else "long"
    flip["stop"], flip["take_profit"] = flip["take_profit"], flip["stop"]
    decisions[2] = flip
    decisions.pop()                                                 # 最後の1件は判断なし
    res = replay.score(rp, CFG, key, decisions)
    rows, c = res["rows"], res["summary"]["counts"]
    assert rows[0]["action"] == "skip" and rows[0]["own"] is None
    assert rows[1]["own"]["status"] == "実行せず" and c["上限などで実行されず"] >= 1
    if key[2]["pair"] in CFG["universe"]["short_allowed"] or flip["side"] == "long":
        assert rows[2]["taken_std_r"] is not None and rows[2]["taken_std_r"] != rows[2]["std_r"]
    assert rows[-1]["action"] == "判断なし" and c["判断なし"] == 1 and c["見送り"] == 1
    md = replay.to_markdown(res, {"since": "a", "until": "b", "notes": ["n"]})
    assert "選ぶ力" in md and "判断の内訳" in md


def test_spearman_and_stats():
    assert replay.spearman([1, 2, 3, 4], [10, 20, 30, 40]) == 1.0
    assert replay.spearman([1, 2, 3, 4], [4, 3, 2, 1]) == -1.0
    assert replay.spearman([1, 1, 2, 2], [5, 5, 5, 5]) is None
    st = replay._stats([1.0, -1.0, 2.0])
    assert st["n"] == 3 and st["win_pct"] == 66.7 and st["avg"] == pytest.approx(0.667)


def test_leak_flags_mark_cases_whose_future_is_visible_in_the_same_bundle():
    k = lambda i, t, pair: {"id": f"c{i:03d}", "t": t, "pair": pair}
    key = [k(1, 0, "sol_jpy"), k(2, 30 * D, "sol_jpy"), k(3, 20 * D, "eth_jpy"), k(4, 100 * D, "btc_jpy"),
           k(5, 70 * D, "eth_jpy"),                                    # ここまでが1つ目の束
           k(6, 5 * D, "sol_jpy"), k(7, 200 * D, "sol_jpy")]           # 2つ目の束
    out = replay.leaks(key, 5)
    assert out["c001"] == "同じ銘柄"        # 30日後の同じ銘柄のケースに、その後の日足が写る
    assert out["c002"] is None             # あとのケースは、同じ銘柄なら40日以上先、別の銘柄なら24日以上先
    assert out["c003"] == "BTC"            # 10日後に別の銘柄のケースがあり、そのBTCの日足に「その後」が写る
    assert out["c004"] is None             # 束の中でいちばん後
    assert out["c005"] == "BTC"            # 30日後のケースがBTCそのもので、日足が30日ぶん入っている
    assert out["c006"] is None             # 別の束のケースは関係しない
    assert set(replay.leaks(key, 1).values()) == {None}     # 1件ずつ渡せば重なりは起きない


def test_bundles_keep_cases_far_apart_and_leave_no_overlap():
    rnd = random.Random(3)
    key = [{"id": f"c{i:03d}", "t": rnd.randrange(0, 153 * D), "pair": rnd.choice(["btc_jpy", "sol_jpy", "eth_jpy"])}
           for i in range(1, 101)]
    groups = replay.bundle(key, 67 * D, 3, seed=1)
    by_id = {k["id"]: k for k in key}
    assert sorted(x for g in groups for x in g) == sorted(by_id) and max(len(g) for g in groups) <= 3
    for g in groups:
        ts = sorted(by_id[x]["t"] for x in g)
        assert all(b - a >= 67 * D for a, b in zip(ts, ts[1:]))
    assert set(replay.leaks(key, groups=groups).values()) == {None}          # 重なりは起きない
    assert any(v for v in replay.leaks(key, batch_size=5).values())          # 番号順に5件ずつなら起きる
    assert replay.bundle(key, 67 * D, 3, seed=1) == groups                   # 同じ種なら同じ束


def test_select_excludes_signals_used_before():
    sig = lambda t, pair: {"t": t, "time": f"T{t}", "pair": pair, "id": "x", "label": "L", "outcome": {"status": "決済"}}
    signals = [sig(i, "btc_jpy") for i in range(10)]
    first = replay.select(signals, 0, 10, 5, seed=1)
    used = {(s["time"], s["pair"], s["label"]) for s in first}
    second = replay.select(signals, 0, 10, 5, seed=1, exclude=used)
    assert not {s["t"] for s in first} & {s["t"] for s in second}


def test_scoring_excludes_an_exit_after_the_requested_end():
    hist = flat_hist([(1_000_000, 1_025_000, 1_000_000, 1_020_000),
                      (1_025_000, 1_026_000, 1_020_000, 1_022_000),
                      (1_022_000, 1_200_000, 1_022_000, 1_200_000)])
    start = T0 + 60 * D

    def outcome(hours):
        res = bt.run(hist, CFG, DEFS, start, start + hours * H)
        return next(s["outcome"] for s in res["signals"] if s["id"] == "breakout_high")

    assert outcome(2) == {"status": "未決済"}
    assert outcome(3)["why"] == "利益確定"
