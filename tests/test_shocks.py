import json
from datetime import timedelta

import pytest

from cbot.history import Store
from cbot.util import D, H
from research.verification.events import instant
from research.verification.news_forecasts import collect, probability, report, score
from research.verification.shocks import (
    calendar,
    exposure,
    ms,
    plan_on,
    separate,
    unwind,
)

DAY = ms("2025-04-02")
T = instant("2025-04-02T18:00:00Z")


def test_meeting_and_policy():
    row = {
        "date": "2025-04-02",
        "source": "primary",
        "topic": "trade",
        "action": "ease",
    }
    assert calendar({DAY: 1, DAY + D: -1, DAY + 2 * D: 0.99}, []) == {
        DAY: -1,
        DAY + D: 1,
        DAY + 2 * D: 0,
    }
    assert calendar({DAY: 1}, [row]) == {DAY: 0}
    assert calendar({}, [row, row]) == {DAY: 1}
    assert calendar({}, [row | {"source": "press"}]) == {}


def test_futures_time_cutoff_and_missing():
    last = DAY + 40 * H
    oi = {last - 2 * D: 10, last: 9, last + D: 200}
    rates = {DAY - D: 0.01, DAY: -0.02}
    assert unwind(DAY, rates, oi)
    assert not unwind(DAY, {DAY - D: 0}, oi)
    assert not unwind(DAY, rates, oi | {last: 10})
    with pytest.raises(KeyError):
        unwind(DAY, rates, {})
    with pytest.raises(ValueError):
        unwind(DAY, rates, oi | {last: float("nan")})


def test_reaction_expires_and_rechecks():
    flags = exposure({DAY: -1}, {DAY: True}, "joint")
    assert [t for t, v in flags.items() if v] == [DAY + i * D for i in range(3, 10)]
    assert not any(exposure({DAY: -1}, {DAY: False}, "short").values())
    late = exposure({DAY: -1, DAY + D: 0}, {}, "news", 1)
    assert [t for t, v in late.items() if v] == [DAY + 4 * D]
    assert plan_on((1, 0.2), True, "joint") == (0, 0)
    assert plan_on((0, 0), True, "short") == (-1, 0)
    assert plan_on((-1, 0.2), True, "short") == (-1, 0.2)
    assert plan_on((1, 0.5), False, "news") == (1, 0.5)


def test_no_overlapping():
    rows = [{"day": d} for d in ["2025-02-01", "2025-02-21", "2025-02-22"]]
    assert separate(rows[::-1]) == [rows[0], rows[2]]


def inputs(tmp_path, prior_time, source="primary", due=T):
    info = {
        "story": "test",
        "topic": "macro",
        "scope": "market",
        "url": "https://example.org/forecast",
    }
    prior = info | {"expected_action": "unchanged", "due_at": due.isoformat()}
    reading = {
        "model": "test",
        "channel": "test",
        "invalidated_if": "test",
        "p_down_7d": 0.8,
    }
    e = info | {
        "action": "tighten",
        "published_at": T.isoformat(),
        "seen_at": T.isoformat(),
        "source": source,
        "reading": reading,
        "url": "https://example.org/release",
    }
    docs = [
        {"written_at": prior_time.isoformat(), "expectations": [prior]},
        {"written_at": (T + timedelta(hours=1)).isoformat(), "events": [e]},
        {
            "written_at": (T + timedelta(days=1)).isoformat(),
            "events": [e | {"reading": reading | {"p_down_7d": 0}}],
        },
    ]
    for i, doc in enumerate(docs):
        (tmp_path / f"{i}.json").write_text(json.dumps(doc))


def test_asof_and_first_reading(tmp_path):
    inputs(tmp_path, T - timedelta(days=1))
    assert not collect(tmp_path, T)
    rows = collect(tmp_path, T + timedelta(days=2))
    assert len(rows) == 1 and rows[0]["p"] == 0.8 and rows[0]["surprise"]
    assert rows[0]["expected"] == "unchanged"
    assert (
        report(tmp_path, Store(tmp_path / "absent"), T + timedelta(days=10))["brier"]
        is None
    )


@pytest.mark.parametrize(
    "hours,source,due", [(0, "primary", 2), (-8, "press", 1), (-8, "primary", -1)]
)
def test_no_retroactive_surprise(tmp_path, hours, source, due):
    inputs(tmp_path, T + timedelta(hours=hours), source, T + timedelta(hours=due))
    assert collect(tmp_path, T + timedelta(days=1))[0]["surprise"] is None


@pytest.mark.parametrize("value", [-0.01, True, 1.1, float("nan")])
def test_invalid_probability(value):
    with pytest.raises(ValueError):
        probability(value)


def test_scoring_strictly_after_recording():
    rec = {"scope": "market", "written_at": T.isoformat(), "p": 0.8}
    first = DAY + D
    t = instant("2025-04-10T00:00:00Z")
    bars = {
        p: {first + i * D: (10, close) for i in range(7)}
        for p, close in [("btc_jpy", 11), ("eth_jpy", 8)]
    }
    assert score(rec, bars, t - timedelta(seconds=1))["status"] == "pending"
    assert score(rec, bars, t)["brier"] == pytest.approx(0.04)
    assert score(rec | {"scope": "btc_jpy"}, bars, t)["down"] == 0
    del bars["eth_jpy"][first + 3 * D]
    assert score(rec, bars, t)["status"] == "missing"
