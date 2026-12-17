import pytest

from research.verification.trend_mix import (
    FIRST,
    GRID,
    LEGS,
    blend,
    decisions,
    optimize,
    trend,
)


def test_trend_votes_and_equality():
    assert trend([10] * 200) == (0, 0)
    assert trend(list(range(1, 201))) == (1, 1)
    assert trend(list(range(200, 0, -1))) == (-1, 0)
    c = [10] * 199 + [15]
    c[-29] = 20
    assert trend(c) == (1, 2 / 3)
    with pytest.raises(ValueError):
        trend(c[:100])


def test_boost_and_lag_ignore_open_days_close():
    rows = [[100, 100, 100, 100, 1, 0] for _ in range(FIRST + 3)]
    rows[FIRST][3] = 150
    normal, _ = decisions(rows, 1)
    delayed, _ = decisions(rows, 2)
    assert normal["boost"][1] == (1, 1)
    assert normal["multi"][1] == (1, 1)
    for name in LEGS:
        assert normal[name][:-1] == delayed[name][1:]
    rows[FIRST][3] = 50
    changed, _ = decisions(rows, 1)
    for name in LEGS:
        assert changed[name][0] == normal[name][0]


def test_annual_buy_and_hold_weights():
    assert len(GRID) == 45
    assert all(sum(w) == 1 and min(w) >= 0 and max(w) <= 0.5 for w in GRID)
    paths = {n: [1, 1] for n in LEGS}
    paths["dynamic"] = [2, 1]
    assert blend(paths, (0.5, 0.5, 0, 0, 0)) == [1.5, 1]


def test_selection_ignores_future_and_avoids_large_drawdown():
    paths = {n: [1.0, 1.01, 1.02] for n in LEGS}
    paths["dynamic"] = [2.0, 1.0, 3.0]
    history = {2022: paths, 2023: paths}
    pick = optimize(history, 2024)
    assert pick[0] == 0
    history[2024] = None
    assert optimize(history, 2024) == pick
