from copy import deepcopy
from pathlib import Path

import pytest

from cbot.util import D, load_toml
from research.verification.downtrend import bearish, simulate

CFG = load_toml(Path(__file__).resolve().parents[1] / "config.toml")
START = 200 * D


def bars():
    return [[300 - i, 300 - i, 300 - i, 300 - i, 10**7, i * D] for i in range(205)]


def run(rows, cfg=CFG):
    return simulate(cfg, {"btc_jpy": rows}, START, 205 * D)


def test_both_conditions_are_strict():
    assert bearish(list(range(200, 0, -1)))
    assert not bearish([100.0] * 200)
    assert not bearish([100.0] * 171 + [50.0] * 28 + [60.0])
    assert not bearish([10.0] * 171 + [100.0] * 28 + [90.0])
    with pytest.raises(ValueError):
        bearish([1] * 199)


def test_entry_and_interest():
    path, r = run(bars())
    assert r["trades"] == 1 and r["stops"] == 0 and path[-1] > 1_000_000
    assert r["interest_yen"] > 0 and r["fees_yen"] > 0
    doubled = deepcopy(CFG)
    doubled["costs"]["short_interest_daily_bps"] *= 2
    assert path[-1] - run(bars(), doubled)[0][-1] == pytest.approx(
        r["interest_yen"], abs=1
    )


def test_new_position_stop_and_gap():
    now = bars()
    now[200][1] = 125
    path, r = run(now)
    assert r["stops"] == 1 and path[0] < 1_000_000
    gap = bars()
    gap[201][:4] = [130, 130, 98, 99]
    path2, s = run(gap)
    assert s["stops"] == 1 and s["worst_trade_yen"] < -20000
    assert path2[0] == run(bars())[0][0]
    assert path2[1] < path[0]


def test_allowlist_and_no_lookahead():
    denied = deepcopy(CFG)
    denied["universe"]["short_allowed"] = []
    assert run(bars(), denied)[1]["trades"] == 0
    altered = bars()
    altered[-1][:4] = [200, 200, 200, 200]
    assert run(altered)[0][:-1] == run(bars())[0][:-1]
    assert run([[i + 1] * 4 + [1e7, i * D] for i in range(205)])[1]["trades"] == 0
