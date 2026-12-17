import pytest

pytest.importorskip("scipy")
from research.verification import exits as e


def candles():
    return [[100, 101, 99, 100, 1e6, i * e.D] for i in range(40)]


@pytest.mark.parametrize("side", [1, -1])
def test_atr_only_completed_and_trail_next_day(side):
    rows = candles()
    rows[15][:4] = [100, 109, 99, 108] if side == 1 else [100, 101, 91, 92]
    assert e.atr(rows, 15) == 2
    assert e.exit_price(rows, 15, 15, side, mode="atr_trail", horizon=5) == (None, "")
    rows[16][:4] = [108, 109, 104, 106] if side == 1 else [92, 96, 91, 94]
    assert e.exit_price(rows, 15, 16, side, mode="atr_trail", horizon=5) == (
        100 + side * 5,
        "stop",
    )
    assert e.exit_price(rows, 15, 16, side, mode="atr", horizon=5) == (None, "")
    rows[16][:4] = [100, 101, 99, 100]
    assert e.exit_price(rows, 15, 16, side, mode="trail", horizon=5) == (
        100,
        "gap_stop",
    )


def test_true_range_includes_gap():
    rows = candles()
    rows[14][:4] = [110, 111, 109, 110]
    assert e.atr(rows, 15) == pytest.approx((13 * 2 + 11) / 14)
    with pytest.raises(ValueError):
        e.atr(rows, 14)


@pytest.mark.parametrize("horizon", e.DAYS)
def test_horizon_and_intraday_priority(horizon):
    rows = candles()
    i = 15 + horizon - 1
    assert e.exit_price(rows, 15, i, 1, mode="fixed", horizon=horizon) == (100, "time")
    rows[i][2] = 93
    assert e.exit_price(rows, 15, i, 1, mode="fixed", horizon=horizon) == (95, "stop")


def test_release_lags_and_stale_series():
    dates = [i * e.D for i in range(40)]
    data = {code: (dates, {t: i + 1 for i, t in enumerate(dates)}) for code in e.SERIES}
    before = e.external(data, 29 * e.D)
    for code, lag in e.SERIES.items():
        data[code][1][(31 - lag) * e.D] = 999
    assert e.external(data, 29 * e.D) == before
    assert before == pytest.approx([29 / 24 - 1, 21 / 16 - 1, 5])
    with pytest.raises(ValueError):
        e.external(data, 60 * e.D)


def test_holding_selection_never_uses_evaluation_period(monkeypatch):
    split = (e.FOLDS[-2] - e.START) // e.D
    rows = candles()
    data = {p: [rows[0]] * (split + e.FIRST + 10) for p in e.PAIRS}
    orders = {p: [(0, 0)] * (split + 10) for p in e.PAIRS}

    def fake(cfg, data, orders, mode, days, factor=1):
        train = len(data[e.PAIRS[0]]) == split + e.FIRST
        return [1.0, 1.1 if days == (3 if train else 10) else 0.99], {}

    monkeypatch.setattr(e, "held", fake)
    result = e.select(e.load_toml("config.toml"), data, orders)
    for mode in e.MODES:
        assert result[mode]["days"] == 3
        assert result[mode]["test"]["return_pct"] == -1


def test_stability_compounds_across_folds():
    n = (e.END - e.START) // e.D
    path = [1.01 ** min(i, 5) for i in range(1, n + 1)]
    stats = e.stability(path)
    assert stats["without_best_5"] == 0
    assert stats["years"] == [5.1, 0.0, 0.0]
