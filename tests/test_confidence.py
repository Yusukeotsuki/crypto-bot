import pytest

from cbot.util import D, load_toml
from research.verification.confidence import (
    PAIRS,
    agreement,
    diagnostic,
    match,
    relative,
    simulate,
    weights,
)

CFG = load_toml("config.toml")


def day(t, state, level, o=100, c=100, high=100, w=1):
    return [
        (p, o, high, c, state if i == 0 else 0, w, level, 0.0016, 1e9, t * D)
        for i, p in enumerate(PAIRS)
    ]


def compare(rows):
    base, _, schedule, _, _ = simulate(CFG, rows, "base")
    candidate, path, orders, book, _ = simulate(CFG, rows, "both", schedule=schedule)
    assert schedule == orders and base["trades"] == candidate["trades"]
    return candidate, path, orders, book


def test_no_future_prices_or_other_coin_leak():
    own = [100] * 90 + [90, 80]
    other = [100] * 90 + [95, 105]
    assert agreement(own, other, 90, -1) == 1
    assert agreement(own, other, 90, 1) == -1
    own[-1] = 1e5
    other[-1] = 1e6
    assert agreement(own, other, 90, -1) == 1
    assert agreement([100] * 91, [100] * 91, 90, 1) == -1
    with pytest.raises(ValueError):
        agreement(own, other, 89, 1)


def test_levels_and_rules():
    assert weights("both", -1) == (0.5, 0.05)
    assert weights("both", 0) == (0.75, 0.10)
    assert weights("short", 1) == pytest.approx((1, 0.15))
    assert weights("long", -1) == (0.5, 0.1)
    assert weights("inverse", 1) == (0.5, 0.05)
    with pytest.raises(ValueError):
        weights("matched", 0, (1, 0.3))


def test_first_level_locked_across_rebalancing():
    rows = [day(1, 1, -1, w=0.5), day(2, 1, 1), day(3, 0, 0)]
    stats, path, _, book = compare(rows)
    assert stats["trades"] == 3 and book[0]["level"] == -1
    assert book[0]["deployed"] == pytest.approx(1e6 * path[0] * 0.15)
    assert stats["long_pct"] == pytest.approx(7.5)
    assert stats["short_pct"] == 0


def test_short_costs_gap_and_no_same_day_reentry():
    rows = [day(1, -1, 1), day(2, -1, -1, 110, 110, 110)]
    stats, path, _, book = compare(rows)
    assert stats["trades"] == 2 and stats["stops"] == 1 and len(book) == 1
    net = -15000 - 150000 * (0.0016 + 0.0004) - 165000 * 0.0016
    assert book[0]["pnl"] == pytest.approx(net)
    assert (path[-1] - 1) * 1e6 == pytest.approx(net)
    assert diagnostic(book)["short_1"]["wins"] == 0


def test_stop_same_day_and_fresh_level_on_reentry():
    stats, _, _, book = compare([day(1, -1, -1, high=106), day(2, -1, 1)])
    assert stats["stops"] == 1
    assert [x["level"] for x in book] == [-1, 1]
    assert book[0]["pnl"] == pytest.approx(
        -2500 - 50000 * (0.0016 + 0.0004) - 52500 * 0.0016
    )


def test_baseline_schedule_and_exposure_control():
    rows = [day(1, -1, -1), day(2, 0, 0), day(3, -1, 1), day(4, 1, -1)]
    target, _, orders, _ = compare(rows)
    control, _, sizes = match(CFG, rows, orders, target, 1)
    assert sizes == pytest.approx((0.5, 0.1))
    for k in ("long_pct", "short_pct"):
        assert control[k] == pytest.approx(target[k], abs=0.001)
    with pytest.raises(ValueError):
        simulate(CFG, rows, "both", schedule=set())
    with pytest.raises(ValueError):
        simulate(CFG, rows, "base", factor=0)


def test_next_price_cannot_change_previous_path():
    rows = [day(1, 1, 1), day(2, 1, 1), day(3, 0, 0)]
    _, a, _, _ = compare(rows)
    rows[2] = day(3, 0, 0, 95, 95)
    _, b, _, _ = compare(rows)
    assert a[:-1] == b[:-1] and a[-1] != b[-1]


def test_paired_constant_path():
    assert relative([1, 2, 3], [1, 2, 3], block=2, draws=100) == [0, 0, 0]
    with pytest.raises(ValueError):
        relative([1, 2], [1], block=1)
