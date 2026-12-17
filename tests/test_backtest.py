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
