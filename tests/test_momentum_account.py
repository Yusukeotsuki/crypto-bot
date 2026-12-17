"""模擬口座とバックテストの共通ルール。価格は外部接続なしのテスト用。"""

import copy
import json
from pathlib import Path

import pytest

from cbot import backtest, history
from cbot.bitbank import BitbankError
from cbot.cli import _day_ms
from cbot.momentum_account import HOLD, RiskMomentum
from cbot.signals import MOM_BARS, momentum_rank
from cbot.util import D, H, load_toml

CFG = load_toml(Path(__file__).resolve().parents[1] / "config.toml")
DAY = _day_ms("2026-01-01")
BTC, ETH = "btc_jpy", "eth_jpy"


def days(day=DAY, last=102.0):
    closes = [100.0] * (MOM_BARS - 1) + [last]
    return [[c, c + 1, c - 1, c, 20, day + (i - MOM_BARS) * D] for i, c in enumerate(closes)]


def quote(price=102.0):
    return {"bid": price - 0.01, "ask": price + 0.01, "last": price, "vol": 20_000_000}


def frame(*pairs):
    return {p: {"ind": {"daily": {"atr20": 2.0}}, "hourly_all": []} for p in pairs}


def step(m, day, long=True):
    m.step({BTC: quote()}, frame(BTC), day, lambda p, d: days(d, 102.0 if long else 100.0))


def test_rank_needs_365_previous_returns_and_no_ties_or_gaps():
    bars = days()
    assert MOM_BARS == 394
    assert momentum_rank(bars[1:], DAY) is None
    assert momentum_rank(bars, DAY) == {"below": 365, "return_pct": 2, "long": True}
    assert not momentum_rank(days(last=100), DAY)["long"]
    for wrong in (0, float("nan"), float("inf")):
        broken = days()
        broken[31][3] = wrong
        assert momentum_rank(broken, DAY) is None
    bars[1][5] -= D
    assert momentum_rank(bars, DAY) is None
    assert momentum_rank(days(DAY - D), DAY) is None


@pytest.mark.parametrize("lower,expected", [(243, False), (244, True)])
def test_top_third_boundary(lower, expected):
    bars = days(last=100.0)
    # 28日ごとに前の値の半分か同値。最後の騰落率はゼロ。
    for i in range(28, len(bars)):
        bars[i][3] = bars[i - 28][3] * (0.5 if i < 28 + lower else 1)
    rank = momentum_rank(bars, DAY)
    assert rank["below"] == lower and rank["long"] is expected


def test_rotation_reloading_and_holding_without_avoidable_fees():
    m = RiskMomentum(CFG, DAY)
    for i in range(HOLD):
        step(m, DAY + i * D)
        assert sum(len(a.positions) for a in m.accounts) == i + 1
    m = RiskMomentum(CFG, DAY, json.loads(json.dumps(m.s)))
    before = copy.deepcopy(m.s)
    m.step({BTC: quote()}, frame(BTC), DAY + 4 * D + H, lambda *_: pytest.fail("同日再判定"))
    assert m.s == before
    first = m.accounts[DAY // D % HOLD]
    old = first.s["fees_paid"]
    step(m, DAY + 5 * D)
    assert first.s["fees_paid"] == old and not first.s["trades"]
    assert first.positions[BTC]["due"] == DAY + 10 * D
    step(m, DAY + 6 * D, long=False)
    summary = m.summary({BTC: quote()})
    assert summary["open_positions"] == 4 and summary["trades"] == 1
    assert summary["fees"] > 0 and summary["final"] < 1_000_000


def test_missing_close_exits_at_maturity_and_missing_quote_never_fills():
    m = RiskMomentum(CFG, DAY)
    step(m, DAY)
    a = next(a for a in m.accounts if a.positions)
    m.step({}, {}, DAY + 5 * D, lambda *_: [])
    assert BTC in a.positions
    m.step({BTC: quote()}, frame(BTC), DAY + 5 * D + H, lambda *_: [])
    assert not a.positions and a.s["trades"][0]["why"] == "保有期限（遅延）"
    step(m, DAY + 6 * D)
    m.step({BTC: quote()}, frame(BTC), DAY + 11 * D, lambda *_: [])
    assert not any(a.positions for a in m.accounts)
    assert m.s["missing"] > 0


def test_hourly_stop_precedes_daily_roll_and_does_not_reopen_in_same_day():
    m = RiskMomentum(CFG, DAY)
    step(m, DAY)
    market = frame(BTC)
    market[BTC]["hourly_all"] = [[102, 103, 90, 101, 50, DAY]]
    m.step({BTC: quote()}, market, DAY + H, lambda *_: pytest.fail("同日再判定"))
    t, = [t for a in m.accounts for t in a.s["trades"]]
    assert t["why"] == "損切り" and t["pnl"] < 0 and t["side"] == "long"
    assert not any(a.positions for a in m.accounts)


def test_global_risk_limits_across_independent_slots():
    cfg = copy.deepcopy(CFG)
    cfg["limits"]["max_positions"] = 1
    m = RiskMomentum(cfg, DAY)
    step(m, DAY)
    # 今日の枠に保有がなくても、昨日の枠にはBTCがある。
    m.step({BTC: quote(), ETH: quote()}, frame(BTC, ETH), DAY + D,
           lambda p, d: days(d, 100.0 if p == BTC else 102.0))
    assert not any(ETH in a.positions for a in m.accounts)
    m.s["peak"] = 1_500_000
    step(m, DAY + D + H)
    assert m.s["halted_at"] and not any(a.positions for a in m.accounts)
    step(m, DAY + 2 * D)
    assert not any(a.positions for a in m.accounts)


def test_position_cap_also_applies_to_all_slots_together():
    m = RiskMomentum(CFG, DAY)
    step(m, DAY)
    previous = sum(a.exposure({BTC: quote()})["long"] for a in m.accounts)
    limit = previous + 2000
    m.cfg = copy.deepcopy(CFG)
    m.cfg["limits"]["max_position_pct"] = 100 * limit / m.equity({BTC: quote()})
    step(m, DAY + D)
    total = sum(a.exposure({BTC: quote()})["long"] for a in m.accounts)
    assert previous + 1000 < total <= limit


def test_year_boundary_uses_previous_two_calendar_years_and_handles_fetch_failure():
    assert history.first_year(DAY) == 2024
    bars = days()

    class Client:
        def candles(self, pair, ctype, key):
            assert (pair, ctype, key) == (BTC, "1day", "2024")
            return bars[:-365]

    class Failed:
        def candles(self, *args):
            raise BitbankError("offline")

    assert history.momentum_daily(Client(), BTC, DAY, bars[-365:]) == bars
    assert history.momentum_daily(Failed(), BTC, DAY, bars[-365:]) == []


def test_backtest_uses_previous_close_next_open_and_isolates_existing_account():
    hours = [[103, 104, 102, 103, 200_000, DAY + i * H] for i in range(-24, 145)]
    daily = days() + [[103, 104, 99, 100, 30, DAY + i * D] for i in range(6)]
    hist = {"hourly": {BTC: hours}, "daily": {BTC: daily}}
    res = backtest.run(hist, CFG, [], DAY, DAY + 6 * D)
    assert res["final"] == res["btc_final"] == 1_000_000 and res["signals"] == []
    assert res["momentum_risk"]["checks"] == 6 and res["momentum_risk"]["missing"] == 6
    trade, = res["momentum_risk_trades"]
    assert trade["entry"] == pytest.approx(103 * 1.0001 * 1.0005)
    assert trade["exit"] == pytest.approx(103 * 0.9999 * 0.9995)
    assert trade["why"] == "保有期限" and trade["pnl"] < 0
    assert res["momentum_risk"]["final"] == 1_000_000 + trade["pnl"]
    assert "上限付き28日モメンタム" in backtest.to_markdown(backtest.summarize(res), [], [], None, CFG)
    # 当日の終値や翌日以降のデータを変更しても、開始日の買いは変わらない。
    daily[MOM_BARS][3] = 900.0
    cut = backtest.run(hist, CFG, [], DAY, DAY + H)
    assert cut["momentum_risk"]["open_positions"] == 1
    assert cut["momentum_risk_curve"][0] == res["momentum_risk_curve"][0]
    hours.pop(24)  # 開始時の1時間足が欠けたら直前終値で代替約定しない
    assert backtest.run(hist, CFG, [], DAY, DAY + H)["momentum_risk"]["open_positions"] == 0
