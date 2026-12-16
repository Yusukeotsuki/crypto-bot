"""GitHubのサーバーから bitbank の公開データを取得できるかを確かめる（口座もAPIキーも不要）。"""
import json
import time
from datetime import datetime, timezone

import ccxt

ex = ccxt.bitbank({"enableRateLimit": True})
markets = ex.load_markets()
jpy = [s for s, m in markets.items() if m.get("quote") == "JPY" and m.get("spot") and m.get("active", True)]
print(f"ccxt {ccxt.__version__} / 円建ての現物ペア: {len(jpy)}")

tickers = {}
for s in jpy:                      # bitbankは一括取得に未対応なので1銘柄ずつ
    try:
        tickers[s] = ex.fetch_ticker(s)
    except Exception as e:         # 取れない銘柄は飛ばして報告
        print("取得失敗:", s, type(e).__name__)
rows = []
for s in jpy:
    t = tickers.get(s) or {}
    last, vol = t.get("last"), t.get("baseVolume")
    if last and vol:
        spread = (t["ask"] - t["bid"]) / last * 100 if t.get("ask") and t.get("bid") else None
        rows.append((s, last, last * vol, spread))
rows.sort(key=lambda r: -r[2])
print("24時間の売買代金 上位15（銘柄, 価格, 売買代金[百万円], 売値と買値の差[%]）")
for s, last, turnover, spread in rows[:15]:
    print(f"  {s:<10} {last:>14,.4f} {turnover / 1e6:>10,.1f} {'' if spread is None else f'{spread:.3f}'}")
print("売買代金 1億円以上:", sum(1 for r in rows if r[2] >= 1e8), "/ 1000万円以上:", sum(1 for r in rows if r[2] >= 1e7))

m = markets["BTC/JPY"]
print("BTC/JPY 手数料 maker/taker:", m.get("maker"), m.get("taker"), "| 最小数量:", m["limits"]["amount"]["min"])
m = markets[rows[5][0]]
print(rows[5][0], "手数料 maker/taker:", m.get("maker"), m.get("taker"), "| 最小数量:", m["limits"]["amount"]["min"])

for tf, since in (("1d", "2019-01-01T00:00:00Z"), ("1d", None), ("1h", None), ("4h", None)):
    c = ex.fetch_ohlcv("BTC/JPY", tf, since=ex.parse8601(since) if since else None)
    f = lambda ms: datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")
    print(f"BTC/JPY {tf} since={since}: {len(c)}本 {f(c[0][0])} 〜 {f(c[-1][0])} 最新終値 {c[-1][4]:,.0f}")
    time.sleep(0.3)

ob = ex.fetch_order_book("BTC/JPY", limit=20)
bid, ask = ob["bids"][0], ob["asks"][0]
print("BTC/JPY 板: 最良買い", bid, "最良売り", ask, "| 上位20本の数量 買い/売り:",
      round(sum(b[1] for b in ob["bids"][:20]), 3), "/", round(sum(a[1] for a in ob["asks"][:20]), 3))
print("取得時刻(UTC):", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
