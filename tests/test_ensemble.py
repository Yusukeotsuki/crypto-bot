import json
import shutil
from pathlib import Path
from random import Random

import pytest

from cbot import cli, ensemble, momo, status
from cbot.account import Account
from cbot.util import D, load_toml, read_json, write_json

ROOT = Path(__file__).resolve().parents[1]
CFG = load_toml(ROOT / "config.toml")
PAIR = "btc_jpy"
NOW = 20500 * D + 12345
LAST = 20499 * D
TICKS = {PAIR: {"bid": 99., "ask": 101., "last": 100.}}


def history(seed=9):
    rnd = Random(seed)
    p, rows = 100., []
    for i in range(500):
        p *= rnd.uniform(.95, 1.05)
        rows.append([p, p, p, p, 1, LAST - (499 - i) * D])
    return rows


def test_votes_from_completed_bars_match_independent_rank_counts():
    assert ensemble.REQUIRED == 459
    for seed in range(6):
        bars = history(seed)
        closes = [r[3] for r in bars]
        counts = {}
        for n in (28, 56, 90):
            # >= 小さい順で244番目。閾値と同じ場合も買いに含める。
            move = [closes[i] / closes[i-n] for i in range(n, len(closes))]
            counts[str(n)] = sum(sum(x <= move[i] for x in move[i-364:i+1]) >= 244
                                 for i in range(len(move)-5, len(move)))
        signal = ensemble.judge(bars[-459:])
        assert signal == ensemble.judge(bars)
        assert signal["votes"] == counts and signal["weight"] == sum(counts.values()) / 15
        assert ensemble.judge(bars[-458:]) is None


def test_no_partial_initialization_or_mutation_on_invalid_data():
    bars = history()
    for invalid in [bars[-458:], bars[:-1], bars[:200] + bars[201:], bars + [bars[-1]]]:
        assert ensemble.advance(None, [PAIR], {PAIR: invalid}, TICKS, CFG, NOW, LAST) == (None, [])
    for k in ("bid", "ask", "last"):
        bad = {PAIR: dict(TICKS[PAIR], **{k: float("nan")})}
        assert ensemble.advance(None, [PAIR], {PAIR: bars}, bad, CFG, NOW, LAST) == (None, [])
    assert ensemble.advance(None, [PAIR], {PAIR: bars}, TICKS, CFG, LAST + D - 1, LAST) == (None, [])
    eth = "eth_jpy"
    tickers = dict(TICKS, eth_jpy=TICKS[PAIR])
    state, _ = ensemble.advance(None, [PAIR, eth], {PAIR: bars, eth: bars}, tickers, CFG, NOW, LAST)
    saved = json.dumps(state)
    for shift in (-D, 0, D):
        later = history() + [[1, 1, 1, 1, 1, LAST+D]]
        _, events = ensemble.advance(state, [PAIR, eth], {PAIR: later, eth: bars}, tickers,
                                     CFG, NOW+shift, LAST+shift)
        assert not events and json.dumps(state) == saved


class Feed:
    def __init__(self):
        self.calls = 0
        self.bars = history()
        for i in range(50):
            self.bars[-50+i][3] = 1000 * (1.1 ** i)

    def candles(self, pair, span, year):
        self.calls += 1
        return self.bars + [[1, 1, 1, 1, 1, LAST+D]]


def test_upgrade_uses_one_fetch_and_persists_independent_portfolio(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    feed = Feed()
    legacy = momo.fresh(CFG, [PAIR], TICKS, NOW-D)
    legacy["last_bar"] = LAST
    write_json(cli.MOMO, legacy)
    single, blend, old_events, extra, updated = cli._momentum_step(feed, CFG, TICKS, NOW)
    assert updated and feed.calls == 3 and not old_events
    assert single == read_json(cli.MOMO) == legacy and read_json(cli.BLEND) == blend
    assert extra[0]["weight"] == 1 and extra[0]["side"] == "買い"
    assert blend["pairs"][PAIR]["units"] == pytest.approx(1e6 / 1.001 / (101 * 1.0005))
    assert cli._momentum_step(feed, CFG, TICKS, NOW+1000)[2:] == ([], [], False)
    assert feed.calls == 3
    account = Account.fresh(CFG, NOW, 100.)
    report = status.build(account, account, TICKS, [], [], [], NOW, single, blend=blend)
    assert "3期間均等" in report and "5/5 | 5/5 | 5/5" in report
    feed.bars.append([1, 1, 1, 1, 1, LAST+D])
    single, blend, _, extra, updated = cli._momentum_step(feed, CFG, TICKS, NOW+D)
    assert feed.calls == 6 and updated and single["last_bar"] == blend["last_bar"] == LAST+D
    assert extra[0]["side"] == "売り" and extra[0]["price"] == pytest.approx(99 * .9995)


def test_tick_records_flat_day_once_without_changing_decision_inputs(tmp_path, monkeypatch):
    from test_cbot import FakeBitbank

    for name in ("config.toml", "signals.toml"):
        shutil.copy(ROOT / name, tmp_path / name)
    monkeypatch.chdir(tmp_path)
    feed = FakeBitbank()
    bars = history()
    for i in range(100):
        bars[-100+i][3] = 0.99 ** i
    monkeypatch.setattr(feed, "candles", lambda *args: bars)
    monkeypatch.setattr(cli, "Bitbank", lambda: feed)
    monkeypatch.setattr(cli.time, "time", lambda: NOW/1000)
    for _ in range(2):
        cli.main(["tick"])
    assert read_json(cli.BLEND)["trades"] == []
    assert len(Path("state/momentum_comparison.csv").read_text().splitlines()) == 2
    assert "votes" not in Path(cli.SNAPSHOT).read_text()
    cli.main(["apply"])
    assert "3期間均等" in Path("STATUS.md").read_text()


def test_research_flags_use_previous_funding_and_lagged_oi_only():
    from research.verification.ensemble import flags, H

    rates = {NOW - i*D: .0001 for i in range(1, 92)}
    oi = {NOW - 32*H - i*D: 100. for i in range(98)}
    assert not any(flags(NOW, rates, oi).values())
    rates[NOW] = 1.
    oi[NOW - 8*H] = 1000.
    assert not any(flags(NOW, rates, oi).values())
    rates[NOW-D] = .0002
    oi[NOW-32*H] = 110.
    assert all(flags(NOW, rates, oi).values())
    del oi[NOW-32*H]
    with pytest.raises(KeyError):
        flags(NOW, rates, oi)
