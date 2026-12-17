import random

import pytest

from cbot import momentum as mo

D = 86_400_000


def series(seed=1, n=900, drift=0.0005):
    rnd, price, bars = random.Random(seed), 100.0, []
    for i in range(n):
        o = price
        price = o * (1 + rnd.gauss(drift, 0.03))
        bars.append([o, max(o, price) * 1.01, min(o, price) * 0.99, price, 10.0, i * D])
    return bars


def test_signals_use_only_past_data():
    bars = series()
    closes = [b[3] for b in bars]
    full = mo.momentum_on(closes)
    for t in (400, 555, 800):
        assert mo.momentum_on(closes[:t + 1])[t] == full[t]          # t 日の判定は、t 日までのデータだけで決まる
        assert mo.sma_on(closes[:t + 1])[t] == mo.sma_on(closes)[t]
        assert mo.realized_vol(closes[:t + 1])[t] == mo.realized_vol(closes)[t]
    assert full[391] is None and full[392] is not None               # 28日＋365日ぶんたまってから判定が始まる
    # 値動きに傾向がなければ、条件を満たす日はおよそ3分の1になる（複数の乱数列の平均で確かめる）
    rates = []
    for seed in range(1, 9):
        on = [x for x in mo.momentum_on([b[3] for b in series(seed, drift=0.0)]) if x is not None]
        rates.append(sum(on) / len(on))
    assert 0.25 < sum(rates) / len(rates) < 0.42


def test_results_before_a_date_do_not_change_when_later_prices_change():
    a = series()
    b = [list(x) for x in a]
    for x in b[700:]:
        x[0], x[1], x[2], x[3] = x[0] * 3, x[1] * 3, x[2] * 3, x[3] * 3
    ra, rb = mo.run_asset(a, 0.0015), mo.run_asset(b, 0.0015)
    k = 700 - (len(a) - ra["days"])                                  # 700日目に当たる位置
    for name in mo.STRATEGIES:
        assert ra["strategies"][name]["equity"][:k] == rb["strategies"][name]["equity"][:k]


def test_trades_happen_at_next_open_with_costs():
    bars = [[100.0, 101, 99, 100.0, 1, 0], [110.0, 121, 109, 120.0, 1, D], [120.0, 121, 89, 90.0, 1, 2 * D],
            [80.0, 81, 79, 80.0, 1, 3 * D]]
    sim = mo.simulate(bars, [1.0, 1.0, 0.0, 0.0], cost=0.01, start=1)
    units = 1 / (110.0 * 1.01)                                       # 1日目の判定 → 2日目の始値110で買う
    assert sim["equity"][0] == pytest.approx(units * 120.0)
    assert sim["equity"][1] == pytest.approx(units * 90.0)           # 3日目の判定（売り）は4日目の始値で実行
    assert sim["equity"][2] == pytest.approx(units * 80.0 * 0.99) and sim["trades"] == 2
    assert sim["cost_paid"] == pytest.approx(units * 110.0 * 0.01 + units * 80.0 * 0.01)


def test_tranches_volatility_scaling_and_summary():
    assert mo.tranche_weights([True, False, True, True, True, False], hold=5)[4:] == [0.8, 0.6]
    assert mo.vol_scaled([1.0, 0.6, None], [0.8, 0.2, 0.5], target=0.4) == [0.5, 0.6, None]
    r = mo.run_asset(series(), 0.0015)
    hold, mom = r["strategies"]["持ち続ける"], r["strategies"]["勢いが強いときだけ持つ"]
    assert hold["trades"] == 1 and hold["exposure_pct"] >= 99 and hold["vs_hold_pct"] == 0.0
    assert mom["exposure_pct"] < 60 and mom["trades"] > 10
    assert r["strategies"]["勢い＋荒さで量を調整"]["exposure_pct"] <= mom["exposure_pct"]
    assert len(mo.grid(series(), 0.0015)) == 16
    md = mo.to_markdown({"btc_jpy": r}, {"btc_jpy": mo.grid(series(), 0.0015)}, [("全体", "1970-01-01", "2100-01-01")], "x")
    assert "枚数換算" in md and "将来を保証しない" in md
    assert mo.run_asset(series(n=300), 0.0015) is None               # 日数が足りなければ結果を作らない
