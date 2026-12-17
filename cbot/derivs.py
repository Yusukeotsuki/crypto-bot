"""先物の過熱度（資金調達率・建玉・先物と現物の差）の公開データが、この実行環境から取れるかを確かめる。

口座もAPIキーも使わない。取れたかどうかと、返ってきた内容の先頭だけを記録する。
"""

from __future__ import annotations

import json

import requests

ENDPOINTS = [
    ("OKX 資金調達率", "GET", "https://www.okx.com/api/v5/public/funding-rate?instId=BTC-USDT-SWAP", None),
    ("OKX 資金調達率の履歴", "GET", "https://www.okx.com/api/v5/public/funding-rate-history?instId=BTC-USDT-SWAP&limit=3", None),
    ("OKX 建玉", "GET", "https://www.okx.com/api/v5/public/open-interest?instType=SWAP&instId=BTC-USDT-SWAP", None),
    ("Deribit 無期限先物", "GET", "https://www.deribit.com/api/v2/public/ticker?instrument_name=BTC-PERPETUAL", None),
    ("Kraken 先物", "GET", "https://futures.kraken.com/derivatives/api/v3/tickers/PF_XBTUSD", None),
    ("Binance 先物", "GET", "https://fapi.binance.com/fapi/v1/premiumIndex?symbol=BTCUSDT", None),
    ("Bybit", "GET", "https://api.bybit.com/v5/market/tickers?category=linear&symbol=BTCUSDT", None),
    ("Hyperliquid", "POST", "https://api.hyperliquid.xyz/info", {"type": "metaAndAssetCtxs"}),
    ("bitFlyer FX", "GET", "https://api.bitflyer.com/v1/getticker?product_code=FX_BTC_JPY", None),
]


def probe(session=None) -> list[dict]:
    s = session or requests.Session()
    s.headers.update({"User-Agent": "crypto-bot-paper/0.1"})
    rows = []
    for name, method, url, body in ENDPOINTS:
        row = {"name": name, "url": url, "status": None, "ok": False, "sample": ""}
        try:
            r = s.post(url, json=body, timeout=12) if method == "POST" else s.get(url, timeout=12)
            row["status"] = r.status_code
            text = r.text.strip()
            try:
                json.loads(text)
                row["ok"] = r.status_code == 200
            except ValueError:
                pass
            row["sample"] = text[:220].replace("\n", " ").replace("|", "/")
        except requests.RequestException as e:
            row["sample"] = type(e).__name__
        rows.append(row)
    return rows


def to_markdown(rows: list[dict], when: str) -> str:
    L = ["# 先物の過熱度データの取得テスト", "", f"実行: {when}。GitHub の実行環境から、口座やAPIキーなしで取れるかを確かめた。", "",
         "| 提供元 | 結果 | 返ってきた内容の先頭 |", "|---|---|---|"]
    for r in rows:
        L.append(f"| {r['name']} | {'取れた' if r['ok'] else '取れない'}（{r['status'] or '接続できず'}） | `{r['sample'][:160]}` |")
    return "\n".join(L) + "\n"
