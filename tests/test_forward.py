import random
from datetime import date

import pytest

from cbot import cli, forward, momentum, status
from cbot.util import D, load_toml

CFG = load_toml("config.toml")
EPOCH = date(1970, 1, 1)
T0 = (date(2023, 1, 1) - EPOCH).days * D                     # 作り物の日足の最初の日


def walk(seed, days, px, vol=0.02):
    """上げ・下げ・横ばいの局面が混ざった作り物の日足。"""
    rnd, rows, drift = random.Random(seed), [], 0.0
    for i in range(days):
        if i % 90 == 0:
            drift = rnd.choice([-0.003, -0.0015, 0.0, 0.0015, 0.003])
        o = px * (1 + rnd.gauss(0, vol / 4))
        c = o * (1 + drift + rnd.gauss(0, vol))
        h, l = max(o, c) * (1 + abs(rnd.gauss(0, vol / 2))), min(o, c) * (1 - abs(rnd.gauss(0, vol / 2)))
        rows.append([o, h, l, c, 800.0 + rnd.random() * 400, T0 + i * D])
        px = c
    return rows


DAYS = (date(2027, 2, 1) - date(2023, 1, 1)).days
BARS = {"btc_jpy": walk(1, DAYS, 5e6), "eth_jpy": walk(2, DAYS, 3e5)}
START = forward.day_ms(forward.START)


def until(day_text):
    """その日（UTC）の日足までが確定している状態。"""
    end = forward.day_ms(day_text)
    return {p: [b for b in rows if b[5] <= end] for p, rows in BARS.items()}


class Feed:
    """bitbank の代わり。年ごとに日足を返す。"""
    def __init__(self, fail=False):
        self.calls, self.fail = 0, fail

    def candles(self, pair, ctype, year):
        self.calls += 1
        if self.fail:
            raise RuntimeError("取れない")
        lo, hi = forward.day_ms(f"{year}-01-01"), forward.day_ms(f"{int(year) + 1}-01-01")
        return [b for b in BARS[pair] if lo <= b[5] < hi]


def test_outcome_long_short_stop_and_gap():
    rows = [[100, 100, 100, 100, 1, i * D] for i in range(8)]
    rows[5][1] = rows[5][3] = 110                              # 1日目の始値100で建て、5日目の終値110で手仕舞い
    assert forward.outcome(rows, 0, 1, 0.001, 0.0004) == pytest.approx(0.10 - 0.001 * 2.1)
    # 空売りは、5日目に5%上へ届いたところで買い戻し（105）。金利は5日ぶん
    assert forward.outcome(rows, 0, -1, 0.001, 0.0004) == pytest.approx(-0.05 - 0.001 * 2.05 - 0.0004 * 5)
    hit = [list(r) for r in rows]
    hit[3][1] = 106                                            # 3日目の高値が5%上に届く → 105で買い戻し、金利は3日ぶん
    assert forward.outcome(hit, 0, -1, 0.001, 0.0004) == pytest.approx(-0.05 - 0.001 * 2.05 - 0.0004 * 3)
    gap = [list(r) for r in rows]
    gap[3][0], gap[3][1] = 108, 108                            # 3日目の始値がすでに超えている → 始値で買い戻し、金利は2日ぶん
    assert forward.outcome(gap, 0, -1, 0.001, 0.0004) == pytest.approx(-0.08 - 0.001 * 2.08 - 0.0004 * 2)


def test_engine_matches_the_independent_switching_calculation():
    data = forward.aligned(until("2026-12-01"), START - 760 * D)
    first, n = forward.NEED, len(data["btc_jpy"])
    fric = forward.friction(CFG)
    for name in ("dynamic", "size"):
        buy, sell, gate, _ = forward.RULES[name]
        dec = {p: forward.decide(data[p], list(range(first - 1, n - 1)), None) for p in data}
        mine = forward.engine(data, first, dec, fric, buy, sell, gate)
        other = momentum.switching(data, fric, data["btc_jpy"][first][5], data["btc_jpy"][-1][5] + D, buy, sell, gate)
        assert not mine["halted"] and not other["hit_30pct_halt"]
        assert mine["path"][-1] == pytest.approx(other["final"], rel=1e-12)
        assert (mine["trades"], mine["stops"]) == (other["trades"], other["stops"])


def test_replay_is_stateless_and_does_not_look_ahead():
    short, long_ = until("2027-01-10"), until("2027-01-25")
    a = forward.evaluate(short, CFG, None)
    b = forward.evaluate(long_, CFG, a.get("model_text"))
    n = len(a["series"]["days"])
    assert a["status"] == b["status"] == "稼働中" and a["days"] == n == 24 and b["days"] == 39
    for name in ("dynamic", "size", "volume"):
        assert b["series"][name][:n - 1] == a["series"][name][:n - 1]      # あとの日足が増えても、過去の資産は変わらない
    later = {p: [list(x) for x in rows] for p, rows in short.items()}
    for rows in later.values():
        rows[-1][3] *= 1.5                                                 # 最終日の終値を変えても、その日の売買は変わらない
    c = forward.evaluate(later, CFG, a.get("model_text"))
    assert [c["rules"][k]["trades"] for k in ("dynamic", "size", "volume")] == \
           [a["rules"][k]["trades"] for k in ("dynamic", "size", "volume")]
    assert c["series"]["dynamic"][:n - 1] == a["series"]["dynamic"][:n - 1]


def test_running_account_is_marked_not_liquidated():
    data = forward.aligned(until("2026-12-01"), START - 760 * D)
    first, n = forward.NEED, len(data["btc_jpy"])
    dec = {p: forward.decide(data[p], list(range(first - 1, n - 1)), None) for p in data}
    live = forward.engine(data, first, dec, forward.friction(CFG), 0.30, 0.10, False, finalize=False)
    done = forward.engine(data, first, dec, forward.friction(CFG), 0.30, 0.10, False, finalize=True)
    assert live["path"][:-1] == done["path"][:-1]
    held = sum(1 for p in live["positions"].values() if p["long_pct"] > 0 or p["short_pct"] > 0)
    assert done["trades"] == live["trades"] + sum((p["long_pct"] > 0) + (p["short_pct"] > 0) for p in live["positions"].values())
    assert all(p["long_pct"] == 0 and p["short_pct"] == 0 for p in done["positions"].values()) and held >= 0


def test_volume_rule_only_halves_buys_on_rising_price_with_falling_volume():
    rows = BARS["btc_jpy"][:1200]
    js = list(range(600, 1199))
    base, vol = forward.decide(rows, js, None), forward.decide(rows, js, "volume")
    halved = 0
    for j, (s, w), (s2, w2) in zip(js, base, vol):
        f = forward.features(rows, j)
        assert s2 == s and w2 == (w / 2 if f[0] > 0 and f[3] < 0 else w)
        halved += w2 != w
    assert halved > 0


def test_training_uses_only_outcomes_known_before_the_start():
    fric, rate = forward.friction(CFG), 0.0004
    xs, ys = forward.training_set(until("2026-12-30"), START, fric, rate)
    changed = {p: [list(b) for b in rows] for p, rows in until("2026-12-30").items()}
    for rows in changed.values():
        for b in rows:
            if b[5] >= START:
                b[0], b[1], b[2], b[3] = b[0] * 3, b[1] * 3, b[2] * 3, b[3] * 3
    assert forward.training_set(changed, START, fric, rate) == (xs, ys)
    assert 0 < len(ys) <= 2 * forward.MODEL["days"]
    with pytest.raises(ValueError):
        forward.training_set(until("2026-12-10"), START, fric, rate)      # 開始の前日の日足がまだない


def test_hourly_step_waits_trains_once_and_then_only_replays(tmp_path, monkeypatch):
    pytest.importorskip("lightgbm")
    monkeypatch.chdir(tmp_path)
    feed = Feed()
    at = lambda text, hour=1: forward.day_ms(text) + hour * 3_600_000    # その日の UTC 1時（前日の日足が確定している）

    fw, saved = cli._forward_step(feed, CFG, at("2026-12-17"))
    assert saved and fw["status"] == "開始待ち" and not (tmp_path / cli.FORWARD_MODEL).exists()
    calls = feed.calls
    assert cli._forward_step(feed, CFG, at("2026-12-17", 5)) == (fw, False) and feed.calls == calls   # 同じ日は取り直さない

    fw, saved = cli._forward_step(feed, CFG, at("2026-12-18"))
    model = (tmp_path / cli.FORWARD_MODEL).read_text(encoding="utf-8")
    assert saved and fw["days"] == 0 and fw["model"]["samples"] > 0 and fw["model"]["trained_through"] == "2026-12-17"
    assert set(fw["next"]) == set(forward.RULES) and fw["next_day"] == "2026-12-18" and "model_text" not in fw

    fw, saved = cli._forward_step(feed, CFG, at("2026-12-19"))
    assert saved and fw["status"] == "稼働中" and fw["days"] == 1 and set(fw["rules"]) == set(forward.RULES)
    assert all("error" not in r for r in fw["rules"].values())
    assert (tmp_path / cli.FORWARD_MODEL).read_text(encoding="utf-8") == model                       # モデルは固定
    assert fw["model"]["trained_through"] == "2026-12-17"
    first_day = {k: fw["series"][k][0] for k in forward.RULES}

    fw, _ = cli._forward_step(feed, CFG, at("2027-01-05"))
    assert fw["days"] == 18 and {k: fw["series"][k][0] for k in forward.RULES} == first_day
    assert (tmp_path / cli.FORWARD_MODEL).read_text(encoding="utf-8") == model
    text = "\n".join(status.forward_section(fw, 1_000_000))
    assert "前向きの比較" in text and "基準＋機械学習" in text and "参考：3期間均等" in text and "次の始値（2027-01-05）" in text

    broken = cli._forward_step(Feed(fail=True), CFG, at("2027-01-06"))                               # 失敗しても止まらない
    assert broken == (fw, False)


def test_without_a_model_the_other_rules_still_run():
    fw = forward.evaluate(until("2027-01-10"), CFG, "これはモデルではない")
    assert fw["status"] == "稼働中" and "error" in fw["model"] and "error" in fw["rules"]["meta"]
    assert all("error" not in fw["rules"][k] for k in ("dynamic", "size", "volume"))
    assert "計算できない" in "\n".join(status.forward_section(fw, 1_000_000))


def test_missing_days_are_not_filled():
    holes = until("2027-01-10")
    del holes["eth_jpy"][-40]
    assert forward.evaluate(holes, CFG, "x")["status"] == "日足が欠けている"
