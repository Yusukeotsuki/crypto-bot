import json
from datetime import timedelta

import pytest

from research.verification.event_study import overlay, sample
from research.verification.events import archive, digest, instant, validate

T = instant("2025-04-03T12:00:00Z")
BTC = "btc_jpy"
ETH = "eth_jpy"


def event(**changes):
    return {
        "story": "policy",
        "topic": "trade",
        "scope": "market",
        "action": "tighten",
        "source": "primary",
        "url": "https://example.org/test",
        "published_at": T.isoformat(),
        "seen_at": T.isoformat(),
    } | changes


def test_time_and_late_repost():
    late = event(seen_at=(T + timedelta(hours=10)).isoformat())
    assert digest([late], T)[BTC]["bias"] == 0
    assert digest([late], T + timedelta(hours=10))[BTC]["bias"] == -1
    assert digest([event(), late], T + timedelta(hours=72))[BTC]["bias"] == 0
    assert instant("2025-04-03T21:00:00+09:00") == T


@pytest.mark.parametrize(
    "change",
    [
        {"seen_at": "2025-04-03T12:00:00"},
        {"seen_at": "2025-04-03T11:59:59Z"},
        {"url": "http://example.org"},
        {"topic": "ai_security"},
        {"scope": "other"},
        {"source": "post"},
        {"story": ""},
    ],
)
def test_bad_record(change):
    with pytest.raises(ValueError):
        validate(event(**change))


def test_revision_and_conflict():
    later = T + timedelta(hours=1)
    for action, bias in [("withdrawn", 0), ("ease", 1)]:
        update = event(
            action=action, published_at=later.isoformat(), seen_at=later.isoformat()
        )
        assert digest([update, event()], T)[BTC]["bias"] == -1
        assert digest([update, event()], later)[BTC]["bias"] == bias
    for other in ["policy", "different"]:
        x = digest([event(), event(story=other, action="ease")], T)[BTC]
        assert x["bias"] == 0 and x["conflict"]


def test_watch_is_not_an_incident_or_a_correction():
    items = [
        event(source="press", action="warning"),
        event(topic="ai_security", action="research"),
        event(source="unverified", action="tighten"),
        event(source="press", action="withdrawn"),
    ]
    x = digest(items + items, T)[BTC]
    assert x["bias"] == 0 and len(x["watch"]) == 4
    assert digest(items + [event()], T)[BTC]["bias"] == -1
    hit = digest([event(topic="security", scope=ETH, action="incident")], T)
    assert hit[BTC]["bias"] == 0 and hit[ETH]["bias"] == -1


def test_daily_visibility_and_coverage(tmp_path):
    file = tmp_path / "2025-04-03.json"
    file.write_text("{}")
    assert archive(tmp_path, T)["scan"] == "missing"

    def save(status, written=T):
        file.write_text(
            json.dumps(
                {
                    "written_at": written.isoformat(),
                    "event_scan": status,
                    "events": [event()],
                }
            )
        )

    save("partial")
    assert archive(tmp_path, T)["pairs"][BTC]["bias"] == 0
    save("complete", T + timedelta(hours=1))
    assert archive(tmp_path, T)["scan"] == "missing"
    assert archive(tmp_path, T + timedelta(hours=1))["pairs"][BTC]["bias"] == -1
    assert archive(tmp_path, T + timedelta(hours=37))["pairs"][BTC]["bias"] == 0
    save("missing")
    with pytest.raises(ValueError):
        archive(tmp_path, T)
    save("complete", T - timedelta(hours=1))
    with pytest.raises(ValueError):
        archive(tmp_path, T)


def test_public_sample_mixed_day_and_watch():
    rows = sample()
    assert digest(rows, instant("2025-04-04T00:00:00Z"))[BTC]["bias"] == -1
    assert digest(rows, instant("2025-04-11T00:00:00Z"))[ETH]["conflict"]
    for day in ["2025-10-12", "2026-12-07"]:
        x = digest(rows, instant(day + "T00:00:00Z"))[BTC]
        assert x["bias"] == 0 and x["watch"]


def test_overlay():
    for bias in (-1, 1):
        assert overlay((bias, 0.2), bias, "lead") == (bias, 0.2)
        assert overlay((-bias, 0.2), bias, "veto") == (0, 0)
        assert overlay((0, 0), bias, "lead") == (bias, 1 / 3)
        assert overlay((bias, 0.5), 0, "lead") == (bias, 0.5)
    assert overlay((0, 0), 1, "explore") == (0, 0)
    assert overlay((1, 0.5), -1, "explore") == (-1, 0)
