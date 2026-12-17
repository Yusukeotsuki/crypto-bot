from copy import deepcopy

import pytest

from cbot.util import D, load_toml
from research.verification.allocation import replay
from research.verification.announcement import BAR, aggregate, simulate
from research.verification.cycles import FIRST, PAIRS, PARAM, adverse, decide, regimes


def test_regime_current_day_excluded():
    rows = [[1, 1, 1, 1, 1, i * D] for i in range(FIRST + 2)]
    rows[FIRST][3] = 0.8
    assert regimes(rows) == [(0, 0), (3, 0)]
    assert regimes(rows, 2) == [(0, 0), (0, 0)]


def test_persistence_and_macro_exit():
    base = [(-1, 0.5), (0, 0.5), (0, 0.5), (1, 0.5)]
    votes = [(3, 0), (2, 1), (2, 1), (0, 3)]
    risk = [True, True, False, False]

    def states(rule):
        return [x for x, w in decide(base, votes, risk, rule)]

    assert states("price") == [-1, 0, 0, 1]
    assert states("cycle") == [-1, -1, -1, 1]
    assert states("extend") == [-1, -1, -1, 1]
    assert states("macro_extend") == [-1, -1, 0, 1]
    assert decide(base, votes, [False] * 4, "usd_gate")[0][0] == 0
    assert decide(base, votes, [False] * 4, "macro_gate")[0][0] == 0


def test_macro_cutoffs():
    now = 400 * D
    macro = {}
    for key, (lag, steps, _) in PARAM.items():
        end = now - lag * D
        stamps = [end - (90 * D * i // steps) for i in range(steps, -1, -1)] + [end + D]
        values = dict.fromkeys(stamps, 1)
        values[end] = 2
        macro[key] = (stamps, values)
    expected = {"DFII10": True, "DTWEXBGS": True, "GLI": False, "M2SL": False}
    assert adverse(macro, now) == expected
    changed = deepcopy(macro)
    for dates, series in changed.values():
        series[dates[-1]] = 1000
    assert adverse(changed, now) == expected
    with pytest.raises(ValueError):
        adverse(macro, now + 130 * D)


def test_short_log_records_interest_without_changing_portfolio():
    cfg = load_toml("config.toml")
    rows = [[100, 100, 100, 100, 1e8, i * D] for i in range(4)]
    data = dict.fromkeys(PAIRS, rows)
    plan = {key: [(-1, 1), (-1, 1), (0, 1)] for key in PAIRS}
    plain = replay(cfg, data, 1, plan, "dynamic")
    log = []
    assert replay(cfg, data, 1, plan, "dynamic", short_log=log) == plain
    assert [x["days"] for x in log] == [2, 2]
    assert sum(x["net_yen"] for x in log) == pytest.approx(-plain["costs_yen"], abs=1)
    assert plain["trades"] == 4


def intraday():
    return {t: [100, 100, 100, 100] for t in range(0, D, BAR)}


@pytest.mark.parametrize("count", [1, 4, 16])
def test_wait_for_entry_and_costs(count):
    s = intraday()
    s[(count - 1) * BAR] = [100, 100, 98, 99]
    s[count * BAR] = [99, 150, 90, 100]
    x = simulate(0, s, count, lambda _: 0.001, 0.0004)
    assert x["initial"] == pytest.approx(-0.01)
    assert x["react"] == pytest.approx(-0.0024)
    s[D - BAR][3] = 93
    y = simulate(0, s, count, lambda _: 0.001, 0.0004)
    assert y["initial"] == x["initial"]
    assert y["react"] == pytest.approx(0.07 - 0.001 - 0.00093 - 0.0004)


def test_stop_gap_and_scope():
    s = intraday()
    s[0] = [100, 100, 95, 95]
    s[3 * BAR] = [109, 110, 99, 100]
    short = simulate(0, s, 1, lambda _: 0.001, 0.0004)
    assert short["react"] == pytest.approx(-0.09 - 0.001 - 0.00109 - 0.0004)
    s[0] = [100, 100, 100, 100]
    flat = simulate(0, s, 1, lambda _: 0.001, 0.0004)
    assert flat["react"] == 0
    x = aggregate([[short, flat], [flat, flat]])
    assert x["active_events"] == 1 and x["negative_pairs"] == 1
    assert x["react_pct"] == pytest.approx(short["react"] * 10, abs=0.001)
