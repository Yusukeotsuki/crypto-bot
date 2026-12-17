import pytest

from research.verification.rolling import FIRST, PAIRS, chain, choose, inputs, scale


def test_scale():
    assert scale([100] * 31) == 1
    assert 0 < scale([100, 120] * 15 + [100]) < 0.2
    with pytest.raises(ValueError):
        scale([100] * 30)


def test_relative_and_vol_use_completed_prices():
    a, b = PAIRS
    data = {p: [[100] * 4 for _ in range(FIRST + 3)] for p in PAIRS}
    data[a][FIRST][3] = 150
    vol, pair = inputs(data, 1)
    assert vol[a][0] == 1 and vol[a][1] < 1
    assert pair[a][0] == pair[b][0] == (0, 0)
    assert pair[a][1] == (1, 1 / 3) and pair[b][1] == (-1, 0)
    late, delayed = inputs(data, 2)
    assert delayed[a][1:] == pair[a][:-1]
    assert late[a][1:] == vol[a][:-1]


def test_selection_uses_only_previous_two_years():
    def row(x, y, z):
        return {
            k: {"sharpe": s} for k, s in zip(("dynamic", "vol", "relative"), (x, y, z))
        }

    history = {2022: row(1, 2, None), 2023: row(2, 2, 100)}
    assert choose(history, 2024) == "vol"
    history[2024] = row(100, 0, 0)
    assert choose(history, 2024) == "vol"
    history[2022] = row(2, 2, 0)
    history[2023] = row(2, 2, 0)
    assert choose(history, 2024) == "dynamic"


def test_chain_keeps_peak_across_years():
    stats = chain([[1.25, 1.1], [1.0, 0.9]])
    assert stats["return_pct"] == -1
    assert stats["max_dd_pct"] == 20.8
