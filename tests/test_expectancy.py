import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")
from research.verification import expectancy as e


def bars(n):
    return [[100, 100, 100, 100, 1e7, e.START + (i - e.FIRST) * e.D] for i in range(n)]


@pytest.mark.parametrize("side", [1, -1])
def test_barriers(side):
    assert e.barrier([100, 110, 90, 100], 100, side, 1) == (100 - 5 * side, "both_stop")
    assert e.barrier([100, 101, 99, 101], 100, side, 4) == (None, "")
    assert e.barrier([100, 101, 99, 101], 100, side, 5) == (101, "time")
    assert e.barrier([100 - 10 * side, 110, 90, 100], 100, side, 2) == (
        100 - 10 * side,
        "gap_stop",
    )
    assert e.barrier([100 + 10 * side, 110, 90, 100], 100, side, 2) == (
        100 + 10 * side,
        "gap_take",
    )


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("event", ["gap", "take", "both", "time"])
def test_realized_equals_label(side, event):
    cfg = e.load_toml("config.toml")
    rows = bars(e.FIRST + 5)
    if event == "gap":
        rows[-4][:4] = [100 - 10 * side, 110, 90, 100]
    elif event == "take":
        rows[-3][:4] = [100, 106 if side == 1 else 100, 94 if side == -1 else 100, 100]
    elif event == "both":
        rows[-5][:4] = [100, 106, 94, 100]
    p, q = e.PAIRS
    orders = {p: [(side, 1)] + [(0, 0)] * 4, q: [(0, 0)] * 5}
    path, counts = e.triple(cfg, {p: rows, q: rows}, orders, 1)
    pnl = e.target(rows, e.FIRST - 1, side, 0.0016, 0.0004)
    assert path[-1] == pytest.approx(1 + (0.3 if side == 1 else 0.1) * pnl)
    assert sum(counts.values()) == 1


def test_cutoff_and_no_calibration_overlap():
    cfg = e.load_toml("config.toml")
    rows = bars(1202)
    for i, r in enumerate(rows):
        r[:4] = [2000 - i] * 4
    cutoff = rows[1200][-1]
    data = dict.fromkeys(e.PAIRS, rows)
    before = e.samples(cfg, data, cutoff)
    rows[1200][:4] = [9999] * 4
    for a, b in zip(before, e.samples(cfg, data, cutoff), strict=True):
        np.testing.assert_array_equal(a, b)
    dates = before[0]
    assert max(dates) + 5 * e.D < cutoff
    train, hold = e.calibration_masks(dates, cutoff)
    assert hold.sum() == 360 and train.sum() == 1090
    assert max(dates[train]) + 5 * e.D < min(dates[hold])


def test_sigmoid_and_feature_count():
    a, b = e.calibrate(np.array([-2.0, -1.0, 1.0, 2.0]), np.array([0, 0, 1, 1]))
    assert a > 0 and abs(b) < 1e-5
    assert len(e.REMOVED) == 7
