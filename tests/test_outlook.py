import json

from cbot import outlook, status
from cbot.util import D, H, parse_iso_ms

DAY0 = outlook._day_ms("2026-12-01")


def sample(date="2026-12-11", ref="2026-12-10", hour="09:30", calls=("上", "上", "下", "横ばい"), **over):
    o = {"date": date, "written_at": f"{date}T{hour}:00+09:00", "ref_bar": ref, "regime": "もみ合い", "confidence": 0.5,
         "stance": "現金で待つ", "summary": "材料が割れている。",
         "drivers": [{"topic": "マクロ", "finding": "…", "sources": ["https://example.com"]}],
         "hypotheses": [{"id": "H1", "claim": "下げ止まる", "basis": "出来高", "invalidated_if": "安値を割る", "check_by": "2026-12-18"}],
         "plan": {"take": ["安値更新の空売り"], "avoid": ["高値更新の買い"], "max_risk_pct": 1.0},
         "calls": [{"pair": p, "horizon_days": h, "direction": d} for (p, h), d in zip(outlook.CALLS, calls)]}
    o.update(over)
    return o


def bars(closes):
    return [[c, c, c, c, 1.0, DAY0 + i * D] for i, c in enumerate(closes)]


def item(o):
    return {"file": o["date"] + ".json", "data": o, "errors": outlook.validate(o)}


def test_validate_accepts_a_complete_outlook_and_names_what_is_missing():
    assert outlook.validate(sample()) == []
    assert outlook.validate([]) == ["全体が辞書ではない"]
    bad = sample(regime="強気", confidence=1.5, hypotheses=[{"id": "H1", "claim": "x"}])
    bad["calls"] = bad["calls"][:3] + [{"pair": "btc_jpy", "horizon_days": 1, "direction": "たぶん上"}]
    errors = "／".join(outlook.validate(bad))
    for word in ("regime", "confidence", "hypotheses[0]", "calls[3]", "4つ"):
        assert word in errors


def test_load_all_keeps_broken_files_visible_and_latest_skips_them(tmp_path):
    (tmp_path / "2026-12-10.json").write_text(json.dumps(sample("2026-12-10", "2026-12-09"), ensure_ascii=False), encoding="utf-8")
    (tmp_path / "2026-12-11.json").write_text("{こわれている", encoding="utf-8")
    (tmp_path / "2026-12-12.json").write_text(json.dumps(sample("2026-12-11"), ensure_ascii=False), encoding="utf-8")   # 名前と日付が違う
    items = outlook.load_all(tmp_path)
    assert [bool(x["errors"]) for x in items] == [False, True, True]
    now = parse_iso_ms("2026-12-10T12:30:00+09:00")
    lt = outlook.latest(items, now)
    assert lt["data"]["date"] == "2026-12-10" and lt["age_hours"] == 3.0 and not lt["stale"]
    assert outlook.latest(items, now + 40 * H)["stale"]
    assert outlook.latest([], now) is None and "まだ書かれていない" in outlook.brief(None)["note"]
    assert outlook.brief(lt)["stance"] == "現金で待つ" and outlook.brief(lt)["hypotheses"][0]["invalidated_if"] == "安値を割る"


def test_score_checks_calls_against_completed_bars_and_two_naive_baselines():
    # 12/10 を基準に、BTC は 1日後 +2%（上）、7日後 +0.5%（横ばい）。ETH は 1日後 -2%（下）、7日後 -5%（下）
    btc = [100] * 9 + [100, 102, 101, 101, 101, 101, 101, 100.5]
    eth = [100] * 9 + [100, 98, 97, 96, 96, 95, 95, 95]
    daily = {"btc_jpy": bars(btc), "eth_jpy": bars(eth)}
    sc = outlook.score([item(sample())], daily)             # 予想は BTC 上・上、ETH 下・横ばい
    one, seven = sc["by_horizon"]["1"], sc["by_horizon"]["7"]
    assert (one["n"], one["hit"], one["flat"], one["same"]) == (2, 2, 0, 0)       # 直前の1日は横ばいだったので「同じ向き」は外れ
    assert (seven["n"], seven["hit"], seven["flat"], seven["same"]) == (2, 0, 1, 1)
    assert sc["scored"] == 4 and sc["pending"] == 0 and [d["hit"] for d in sc["recent"]] == [True, False, True, False]
    short = outlook.score([item(sample())], {"btc_jpy": bars(btc[:12]), "eth_jpy": bars(eth[:12])})
    assert short["scored"] == 2 and short["pending"] == 2                          # 7日後はまだ結果が出ていない


def test_late_or_broken_outlooks_are_not_scored():
    daily = {"btc_jpy": bars([100] * 20), "eth_jpy": bars([100] * 20)}
    late = item(sample(hour="16:00"))                       # 日足の確定（朝9時）から7時間後
    broken = {"file": "x.json", "data": None, "errors": ["読めない"]}
    sc = outlook.score([late, broken], daily)
    assert sc["scored"] == 0 and sc["excluded_late"] == 1 and sc["unreadable"] == 1
    assert outlook.score([item(sample(hour="14:59"))], daily)["scored"] == 4


def test_status_section_shows_the_view_the_hypotheses_and_the_scoreboard():
    lt = {"data": sample(), "age_hours": 2.0, "stale": False}
    sc = outlook.score([item(sample())], {"btc_jpy": bars([100] * 20), "eth_jpy": bars([100] * 20)})
    text = "\n".join(outlook.section(lt, sc))
    for word in ("もみ合い", "現金で待つ", "H1：下げ止まる", "安値を割る", "BTC 1日後 上", "予想の答え合わせ", "いつも「横ばい」"):
        assert word in text
    assert "まだ書かれていません" in "\n".join(outlook.section(None, None))
    assert "36時間以上前" in "\n".join(outlook.section({**lt, "stale": True}, None))
    assert status.forward_section(None, 1_000_000) == []


def test_hourly_run_passes_the_outlook_to_the_judgment_inputs_and_the_status_page(tmp_path, monkeypatch):
    import shutil
    from pathlib import Path

    from cbot import cli
    from cbot.util import iso_jst, read_json
    from test_cbot import FakeBitbank
    from test_ensemble import LAST, NOW, ROOT, history

    for name in ("config.toml", "signals.toml"):
        shutil.copy(ROOT / name, tmp_path / name)
    monkeypatch.chdir(tmp_path)
    feed, rows = FakeBitbank(), history()
    monkeypatch.setattr(feed, "candles", lambda *args: rows)
    monkeypatch.setattr(cli, "Bitbank", lambda: feed)
    monkeypatch.setattr(cli.time, "time", lambda: NOW / 1000)

    cli.main(["tick"])                                       # 相場観がまだない日
    assert "まだ書かれていない" in read_json(cli.SNAPSHOT)["outlook"]["note"]
    assert "まだ書かれていません" in Path("STATUS.md").read_text(encoding="utf-8")

    today, ref = iso_jst(NOW)[:10], iso_jst(LAST)[:10]
    Path("outlook").mkdir()
    o = sample(today, ref, stance="空売りも可")
    o["written_at"] = iso_jst(NOW - 60_000)
    Path(f"outlook/{today}.json").write_text(json.dumps(o, ensure_ascii=False), encoding="utf-8")
    cli.main(["outlook-check"])
    cli.main(["tick"])
    snap = read_json(cli.SNAPSHOT)["outlook"]
    assert snap["stance"] == "空売りも可" and snap["stale"] is False and snap["plan"]["take"] == ["安値更新の空売り"]
    text = Path("STATUS.md").read_text(encoding="utf-8")
    assert "方針：**空売りも可**" in text and "予想の答え合わせ" in text
    assert read_json(cli.OUTLOOK_SCORE)["pending"] == 4      # まだ結果の出ていない予想が4つ
    cli.main(["apply"])
    assert "方針：**空売りも可**" in Path("STATUS.md").read_text(encoding="utf-8")
