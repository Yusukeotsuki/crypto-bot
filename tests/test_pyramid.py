import pytest

from cbot.util import D, load_toml
from research.verification.allocation import replay
from research.verification.pyramid import PAIRS, Leg, Short, paired, simulate, size

CFG = load_toml("config.toml")


def run(days, rule="both", states=None, delay=1):
    rows = [[100, 100, 100, 100, 1e7, i * D] for i in range(delay)]
    rows.extend(
        [o, h, min(o, c), c, 1e7, (i + delay) * D] for i, (o, h, c) in enumerate(days)
    )
    data = {p: rows for p in PAIRS}
    if states is None:
        states = [-1] * len(days)
    plan = {PAIRS[0]: [(s, 0.5) for s in states], PAIRS[1]: [(0, 0)] * len(days)}
    curve = []
    stats = simulate(CFG, data, plan, rule, first=delay, delay=delay, record=curve)
    if rule == "base":
        old = []
        replay(CFG, data, delay, plan, "dynamic", record=old)
        assert curve == pytest.approx(old)
    return stats, curve


def test_levels_once_not_intraday():
    x = Short(100, 105)
    assert not x.advance(96, 0.05, True)
    assert x.advance(89, 0.05, True)
    assert (x.stage, x.stop) == (1, 100)
    assert not x.advance(94, 0.05, True)
    assert x.advance(90, 0.05, True)
    assert (x.stage, x.stop) == (2, 95)
    assert not x.advance(85, 0.05, True)


def test_additions_are_separate_from_stop():
    days = [(100, 101, 95), (95, 96, 90), (90, 91, 88)]
    for rule in ("base", "stop", "add", "both"):
        result, path = run(days, rule)
        assert result["adds"] == (2 if rule in ("both", "add") else 0)
        assert result["stops"] == 0
        assert result["short_net_yen"] == pytest.approx(1e6 * (path[-1] - 1), abs=1)
    # 初日の終値しかまだ使えず、2段目は翌々日。
    assert run(days[:1])[0]["adds"] == 0
    assert run(days[:2])[0]["adds"] == 1
    assert run(days, delay=2)[0]["adds"] == 1


def test_bounce_and_signal_exit_block_additions():
    days = [(100, 100, 94), (97, 99, 91)]
    v, _ = run(days)
    assert v["adds"] == 0 and v["skips"] == 1
    v, _ = run([(100, 100, 94), (94, 94, 85)], states=[-1, 0])
    assert v["adds"] == 0 and v["trades"] == 2


def test_stop_gap_fill_and_no_immediate_reentry():
    v, _ = run([(100, 101, 95), (103, 104, 95)])
    assert (v["stops"], v["adds"], v["shorts"]) == (1, 0, 1)
    assert v["short_net_yen"] == round(-3000 - 100000 * 0.0016 - 103000 * 0.0016 - 40)
    v, _ = run([(100, 101, 95), (95, 101, 91)])
    assert v["adds"] == 1 and v["stops"] == 1 and v["add_net_yen"] < 0
    assert run([(100, 101, 95), (95, 101, 91)], "add")[0]["stops"] == 0


def test_orders_and_interest():
    days = [(100, 101, 95), (95, 96, 95)]
    stats, _ = run(days)
    # 1000単位を2日、追加は当日のみ。建値に利息、手仕舞い時価に費用。
    assert stats["add_net_yen"] == -90
    assert stats["short_net_yen"] == round(
        5000 - 100000 * 0.0016 - 95000 * 0.0016 - 80 - 90
    )
    assert stats["max_sell_at_order_pct"] <= 15
    assert run(days, "base")[0]["short_net_yen"] == 4608


def test_size_limits():
    empty = Short(100, 105)

    def amount(pos, brake=False, volume=1e8, room=1e6):
        return size(CFG, pos, 100, 0.0016, 0.0004, volume, 1e6, brake, 0.2, room)

    assert amount(empty) == 150000
    assert 0 < amount(empty, brake=True) < 100000
    assert amount(empty, volume=50000) == 0
    assert amount(empty, room=3000) == 3000
    assert amount(Short(100, 105, [Leg(100, 150000, 100)])) == 0
    assert amount(Short(100, 126)) == 0


def test_no_add_after_same_day_drop_or_losing_campaign():
    # 大きな窓で初回の追加をした後、前回より高ければ追加しない。
    stats, _ = run([(100, 100, 92), (86, 91, 89), (89, 91, 88)])
    assert stats["adds"] == 1 and stats["skips"] == 1
    pos = Short(100, 105, [Leg(100, 1e5, 6000)])
    assert pos.net(95, 0.0016) < 0


def test_matched_resampling():
    same = paired([1, 2, 3], [1, 2, 3], block=2, draws=100)
    assert same["bootstrap_95_pct"] == [0, 0]
    jump = paired([1, 1.1, 1.1], [1, 1, 1], block=1, draws=100)
    assert jump["relative_pct"] == 10 and jump["without_best_block_pct"] == 0
    with pytest.raises(ValueError):
        paired([1], [], block=1)
