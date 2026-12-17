import pytest

from cbot.util import D, load_toml
from research.verification.filters import FIRST, PAIRS, evaluate, fit, label, plans
from research.verification.forward import START, run


def bars(n=4):
    return [[100, 100, 100, 100, 10, START + (i - FIRST) * D] for i in range(FIRST + n)]


def test_classifier_cutoff():
    rows = bars()
    rows[FIRST][3] = 200
    classify, majority = fit(rows, FIRST - 1)
    assert majority == classify((0, 0, 0, 0)) == 0
    assert [label(x) for x in (-0.04, 0, 0.04)] == [-1, 0, 1]
    before = plans(rows, 1)
    rows[FIRST][3] = 50
    after = plans(rows, 1)
    assert before[2][0] == after[2][0]
    assert before[1][0] == after[1][0]
    for name in before[0]:
        assert before[0][name][0] == after[0][name][0]


def test_divergence_and_delay():
    rows = bars()
    rows[FIRST - 1][3:5] = [110, 1]
    out, _, _ = plans(rows, 1)
    assert out["dynamic"][0] == (1, 1.0)
    assert out["volume"][0] == (1, 0.5)
    assert plans(rows, 2)[0]["volume"][1] == out["volume"][0]


def test_mark_to_market_and_terminal_cost():
    rows = bars()
    rows[FIRST - 1][3] = 101
    rows[FIRST][3] = 101
    data = dict.fromkeys(PAIRS, rows)
    inputs = dict.fromkeys(PAIRS, plans(rows, 1, freeze=True))
    cfg = load_toml("config.toml")
    early = evaluate(cfg, data, inputs, FIRST + 2, finalize=False)
    full = evaluate(cfg, data, inputs, None, finalize=False)
    closed = evaluate(cfg, data, inputs, FIRST + 2)
    assert early["dynamic"] == full["dynamic"][:2]
    assert early["dynamic"][-1] > closed["dynamic"][-1]


def test_future_rejected(tmp_path):
    assert run(tmp_path, 0)["days"] == 0
    with pytest.raises(ValueError):
        run(tmp_path, 10**15)
