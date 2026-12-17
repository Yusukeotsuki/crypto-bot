import pytest

from research.verification.meta import (
    END,
    FIRST,
    FOLDS,
    PAIRS,
    START,
    D,
    examples,
    load_toml,
    outcome,
    plans,
    train,
)


def bars(n):
    return [[100, 100, 100, 100, 1e6, START + (i - FIRST) * D] for i in range(n)]


def test_five_day_net_and_gap():
    rows = bars(6)
    assert outcome(rows, 0, 1, 0.002, 0.0004) == pytest.approx(-0.004)
    assert outcome(rows, 0, -1, 0.002, 0.0004) == pytest.approx(-0.006)
    rows[2][:4] = [120, 121, 119, 120]
    assert outcome(rows, 0, -1, 0.002, 0.0004) == pytest.approx(-0.2 - 0.0044 - 0.0004)
    rows[1][1] = 110
    assert outcome(rows, 0, -1, 0.002, 0.0004) == pytest.approx(-0.05 - 0.0041 - 0.0004)


def test_no_unfinished_training_labels():
    rows = bars(1220)
    for i, r in enumerate(rows):
        r[:4] = [2000 - i] * 4
    cutoff = rows[1200][5]
    before = list(examples(rows, cutoff, 0.002, 0.0004))
    assert len(before) == 730
    rows[1200][:4] = [9999] * 4
    assert before == list(examples(rows, cutoff, 0.002, 0.0004))


def test_filters_only_use_completed_data():
    rows = bars(FIRST + (END - START) // D)
    rows[FIRST - 1][3:5] = [120, 1]

    def predict(x):
        return [1.0] * len(x), [0.0] * len(x)

    models = [(predict, 0.3, 10)] * (len(FOLDS) - 1)
    a, b = plans(rows, 1, models)
    assert a["meta"][0] == (0, 0)
    assert a["combined"][0] == a["volume"][0] == (1, 0.5)
    assert b["loss"][0] == 0.5 and b["combined"][0] == b["vol"][0] < 1
    rows[FIRST][3] = 1
    fresh, scales = plans(rows, 1, models)
    for key in a:
        assert fresh[key][0] == a[key][0]
        assert scales[key][0] == b[key][0]


def test_optional_lightgbm():
    pytest.importorskip("lightgbm")
    rows = bars(1201)
    for i, r in enumerate(rows):
        r[:4] = [2000 - i if i % 10 else 2100 - i] * 4
    predict, rate, n = train(
        load_toml("config.toml"), dict.fromkeys(PAIRS, rows), rows[-1][5]
    )
    assert n > 0 and 0 < rate < 1
    assert all(0 <= v[0] <= 1 for v in predict([[0.0] * 7]))
