import pytest

from research.verification.meta import END, FIRST, START, D

np = pytest.importorskip("numpy")
from research.verification import sizing as s


def test_thresholds():
    assert [s.fraction(p, True) for p in (0.399, 0.4, 0.599, 0.6)] == [0, 0.5, 0.5, 1]
    assert [s.fraction(p, False) for p in (0.499, 0.50)] == [0, 1]
    assert len(s.RULES) == 8


def test_paired_resampling():
    paths = {k: [1.0, 1.02, 1.03, 1.01] * 10 for k in s.RULES}
    assert s.reality(paths, block=7, reps=101)["p"] == 1
    paths["split"] = [1.01**i for i in range(1, 41)]
    assert s.reality(paths, reps=100)["best"] == "split"


class Constant:
    def __init__(self, p):
        self.p = p

    def predict(self, x, **kw):
        if kw.get("pred_contrib"):
            return np.zeros((len(x), 8))
        return np.full(len(x), self.p)


def test_shap_requires_consistency():
    x = np.ones((3, 7))
    assert s.predict(Constant(0.5), x, True)[1].shape == (3, 7)
    with pytest.raises(ValueError):
        s.predict(Constant(0.9), x, True)


def test_side_routing_and_delay():
    rows = [
        [100, 100, 100, 100, 100, START + (i - FIRST) * D]
        for i in range(FIRST + (END - START) // D)
    ]
    rows[FIRST - 1][3:5] = [120, 1]
    rows[FIRST][3] = 80
    models = [{0: Constant(0.55), 1: Constant(0.7), -1: Constant(0.3)}] * 3
    out = s.plans(rows, models, 1)
    assert out["split_volume"][0][0] == (1, 0.5)
    assert out["split"][0][1] == (0, 0)
    assert out["meta"][0][1][0] == -1
    assert out["meta_step"][1][0] == 0.5
    assert out["split_step"][1][0] == 1
    rows[FIRST][3] = 150
    later = s.plans(rows, models, 2)
    for n in s.RULES:
        assert later[n][0][1] == out[n][0][0]
        assert later[n][1][1] == out[n][1][0]
