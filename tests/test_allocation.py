import pytest

from research.verification.allocation import (
    PAIRS,
    D,
    load_toml,
    regime,
    replay,
    signals,
)


def test_regimes():
    assert regime([1] * 199 + [2]) == 1
    assert regime([2] * 199 + [1]) == -1
    assert regime([1] * 200) == 0
    assert regime([3] * 171 + [1] * 28 + [2]) == 0
    with pytest.raises(ValueError):
        regime([1] * 199)


def test_no_future_price():
    rows = [[100, 100, 100, 100, 100, i * D] for i in range(465)]
    before = signals(rows, 460, 1)
    rows[460][3] = 120
    after = signals(rows, 460, 1)
    assert before[0] == after[0]
    assert after[1][0] == 1
    assert signals(rows, 460, 2)[1] == before[0]


def run(days, choices, rule="dynamic", factor=1):
    rows = [[100, 100, 100, 100, 1e8, 0]] + [
        [o, h, min(o, c), c, 1e8, (i + 1) * D] for i, (o, h, c) in enumerate(days)
    ]
    return replay(
        load_toml("config.toml"),
        dict.fromkeys(PAIRS, rows),
        1,
        dict.fromkeys(PAIRS, choices),
        rule,
        factor,
    )


def test_gap_and_stop_and_no_reentry():
    choices = [(-1, 1)] * 2
    gap = run([(100, 100, 100), (130, 130, 100)], choices)
    assert gap["stops"] == 2 and gap["trades"] == 4
    assert gap["return_pct"] < -6
    hit = run([(100, 106, 80), (80, 80, 80)], [(-1, 1), (0, 0)])
    assert hit["stops"] == 2 and hit["return_pct"] < -1


def test_cash_costs_and_switch():
    data = [(100, 100, 100)] * 2
    assert run(data, [(0, 1)] * 2)["flat_days"] == 2
    assert run(data, [(-1, 1)] * 2, "no_short")["trades"] == 0
    switch = [(1, 1), (-1, 1)]
    normal = run(data, switch)
    assert normal["trades"] == 8
    assert normal["return_pct"] < 0
    assert run(data, switch, factor=2)["costs_yen"] == pytest.approx(
        2 * normal["costs_yen"], abs=1
    )
