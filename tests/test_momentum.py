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


# ---------- 「勢い」だけの比較口座 ----------
from pathlib import Path

from cbot import momo, status
from cbot.account import Account
from cbot.util import load_toml

CFG = load_toml(Path(__file__).resolve().parents[1] / "config.toml")


def _tick(price):
    return {"bid": price * 0.9999, "ask": price * 1.0001, "last": price, "vol": 1000.0, "ts": 0}


def test_momentum_account_trades_once_per_daily_bar_toward_the_judged_weight():
    up = [[100.0 * 1.004 ** i, 0, 0, 100.0 * 1.004 ** (i + 1), 1.0, i * D] for i in range(420)]      # 上げが加速し続ける
    for i in range(380, 420):
        up[i][3] = up[i - 1][3] * 1.03
        up[i][0] = up[i - 1][3]
    flat, price = [], 100.0                                                                           # 上げたあと、下げ続ける
    for i in range(420):
        nxt = price * (1.001 if i < 380 else 0.99)
        flat.append([price, 0, 0, nxt, 1.0, i * D])
        price = nxt
    short = up[-100:]                                                                                 # 日数が足りない
    last_bar, now = 419 * D, 420 * D + 7 * 60_000
    tickers = {"btc_jpy": _tick(up[-1][3]), "eth_jpy": _tick(flat[-1][3]), "sol_jpy": _tick(up[-1][3])}
    st = momo.fresh(CFG, ["btc_jpy", "eth_jpy", "sol_jpy"], tickers, now)
    assert momo.step(st, {"btc_jpy": up[:-1], "eth_jpy": flat, "sol_jpy": short}, tickers, CFG, now, last_bar) is None
    assert st["last_bar"] is None                              # 日足がそろうまで何もしない
    ev = momo.step(st, {"btc_jpy": up, "eth_jpy": flat, "sol_jpy": short}, tickers, CFG, now, last_bar)
    assert [e["pair"] for e in ev] == ["btc_jpy"] and ev[0]["side"] == "買い" and ev[0]["weight"] == 1.0
    a = st["pairs"]["btc_jpy"]
    per = 1_000_000 / 3
    assert a["cash"] == pytest.approx(0, abs=1) and a["units"] * up[-1][3] == pytest.approx(per, rel=0.003)   # コストのぶんだけ少ない
    assert a["units"] * tickers["btc_jpy"]["ask"] * 1.0005 * 1.001 == pytest.approx(per, rel=1e-9)
    assert st["pairs"]["eth_jpy"]["units"] == 0 and st["signals"]["eth_jpy"]["weight"] == 0
    assert st["signals"]["sol_jpy"]["weight"] is None and st["pairs"]["sol_jpy"]["cash"] == pytest.approx(per)
    v = momo.view(st, tickers)
    assert v["equity"] == pytest.approx(1_000_000, rel=0.002) and len(v["rows"]) == 3
    # 価格が下がって判定が0になったら、次の日足で売る
    down = up + [[up[-1][3], 0, 0, up[-1][3] * 0.5, 1.0, 420 * D]]
    for k in range(1, 6):
        down.append([down[-1][3], 0, 0, down[-1][3] * 0.9, 1.0, (420 + k) * D])
    t2 = dict(tickers, btc_jpy=_tick(down[-1][3]))
    grow = lambda bars: bars + [[bars[-1][3], 0, 0, bars[-1][3], 1.0, bars[-1][5] + (k + 1) * D] for k in range(6)]
    ev = momo.step(st, {"btc_jpy": down, "eth_jpy": grow(flat), "sol_jpy": grow(short)}, t2, CFG, now + 6 * D, 425 * D)
    assert ev and ev[0]["side"] == "売り" and st["pairs"]["btc_jpy"]["units"] == pytest.approx(0)
    text = status.build(Account.fresh(CFG, now, 100.0), Account.fresh(CFG, now, 100.0), t2, [], [], [], now, st)
    assert "「勢い」だけで機械的に売買" in text and "判定待ち" in text and "枚数換算" in text


def test_ensemble_weights_average_the_horizons_and_portfolio_window_is_point_in_time():
    bars = series(seed=5, n=700)
    closes = [b[3] for b in bars]
    w = mo.ensemble_weights(closes)
    parts = [mo.tranche_weights(mo.momentum_on(closes, n)) for n in (28, 56, 90)]
    first = next(i for i, x in enumerate(w) if x is not None)
    assert first == 90 + 365 - 1 + 4                           # いちばん長い日数の判定が5日ぶんそろってから
    assert w[600] == pytest.approx(sum(p[600] for p in parts) / 3)
    other = series(seed=6, n=700)
    start, end = 500 * D, 650 * D
    res = mo.portfolio_window({"a": bars, "b": other}, {"a": 0.0015, "b": 0.0017}, start, end)
    assert set(res) == {"持ち続ける", "28日", "3期間均等"}
    changed = [list(x) for x in bars]
    for x in changed[650:]:                                    # 期間のあとを変えても結果は同じ
        x[0], x[3] = x[0] * 5, x[3] * 5
    assert mo.portfolio_window({"a": changed, "b": other}, {"a": 0.0015, "b": 0.0017}, start, end) == res
    hold_a = mo.simulate(bars[:650], [1.0] * 650, 0.0015, 500)["equity"][-1]
    hold_b = mo.simulate(other[:650], [1.0] * 650, 0.0017, 500)["equity"][-1]
    assert res["持ち続ける"]["return_pct"] == round(((hold_a + hold_b) / 2 - 1) * 100, 1)   # 同額で始めて、動かさない
    assert mo.portfolio_window({"a": bars}, {"a": 0.0015}, 100 * D, 200 * D) is None         # 判定がそろう前の期間
