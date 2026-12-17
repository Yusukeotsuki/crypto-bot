# 先物の過熱度データの取得テスト

実行: 2026-12-17 13:39。GitHub の実行環境から、口座やAPIキーなしで取れるかを確かめた。

| 提供元 | 結果 | 返ってきた内容の先頭 |
|---|---|---|
| OKX 資金調達率 | 取れた（200） | `{"code":"0","data":[{"formulaType":"withRate","fundingRate":"0.0000701572596225","fundingTime":"1797494400000","impactValue":"20000.0000000000000000","instId":"` |
| OKX 資金調達率の履歴 | 取れた（200） | `{"code":"0","data":[{"formulaType":"withRate","fundingRate":"0.0000730840192783","fundingTime":"1797465600000","instId":"BTC-USDT-SWAP","instType":"SWAP","metho` |
| OKX 建玉 | 取れた（200） | `{"code":"0","data":[{"instId":"BTC-USDT-SWAP","instType":"SWAP","oi":"3173078.9300000091","oiCcy":"31730.789300000091","oiUsd":"1430516000.9329741025439","ts":"` |
| Deribit 無期限先物 | 取れた（200） | `{"jsonrpc":"2.0","result":{"timestamp":1797482384620,"state":"open","stats":{"high":45341.0,"low":42433.0,"volume":62169.3268661,"price_change":0.238,"volume_de` |
| Kraken 先物 | 取れた（200） | `{"result":"success","serverTime":"2026-12-17T04:39:44.734Z","ticker":{"symbol":"PF_XBTUSD","last":45051,"lastTime":"2026-12-17T04:39:38.220953642Z","tag":"perpe` |
| Binance 先物 | 取れない（451） | `{   "code": 0,   "msg": "Service unavailable from a restricted location according to 'b. Eligibility' in https://www.binance.com/en/terms. Please contact custom` |
| Bybit | 取れない（403） | `{     error:The Amazon CloudFront distribution is configured to block access from your country }` |
| Hyperliquid | 取れた（200） | `[{"universe":[{"szDecimals":5,"name":"BTC","maxLeverage":40,"marginTableId":56},{"szDecimals":4,"name":"ETH","maxLeverage":25,"marginTableId":55},{"szDecimals":` |
| bitFlyer FX | 取れた（200） | `{"product_code":"FX_BTC_JPY","state":"RUNNING","timestamp":"2026-12-17T04:39:45.673","tick_id":2234049,"best_bid":7304496.0,"best_ask":7306041.0,"best_bid_size"` |
