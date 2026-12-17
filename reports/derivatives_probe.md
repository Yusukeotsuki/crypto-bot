# 先物の過熱度データの取得テスト

実行: 2026-12-17 21:44。GitHub の実行環境から、口座やAPIキーなしで取れるかを確かめた。

| 提供元 | 結果 | 返ってきた内容の先頭 |
|---|---|---|
| OKX 資金調達率 | 取れた（200） | `{"code":"0","data":[{"formulaType":"withRate","fundingRate":"0.0000876446114268","fundingTime":"1797523200000","impactValue":"20000.0000000000000000","instId":"` |
| OKX 資金調達率の履歴 | 取れた（200） | `{"code":"0","data":[{"formulaType":"withRate","fundingRate":"0.0000611524511558","fundingTime":"1797494400000","instId":"BTC-USDT-SWAP","instType":"SWAP","metho` |
| OKX 建玉 | 取れた（200） | `{"code":"0","data":[{"instId":"BTC-USDT-SWAP","instType":"SWAP","oi":"3252703.90000000928","oiCcy":"32527.0390000000928","oiUsd":"1484410457.21180423503936","ts` |
| Deribit 無期限先物 | 取れた（200） | `{"jsonrpc":"2.0","result":{"timestamp":1797511472423,"state":"open","stats":{"high":45899.5,"low":42433.0,"volume":60037.58246892,"price_change":3.2519,"volume_` |
| Kraken 先物 | 取れた（200） | `{"result":"success","serverTime":"2026-12-17T12:44:32.616Z","ticker":{"symbol":"PF_XBTUSD","last":45618,"lastTime":"2026-12-17T12:44:32.312990362Z","tag":"perpe` |
| Binance 先物 | 取れない（451） | `{   "code": 0,   "msg": "Service unavailable from a restricted location according to 'b. Eligibility' in https://www.binance.com/en/terms. Please contact custom` |
| Bybit | 取れない（403） | `{     error:The Amazon CloudFront distribution is configured to block access from your country }` |
| Hyperliquid | 取れた（200） | `[{"universe":[{"szDecimals":5,"name":"BTC","maxLeverage":40,"marginTableId":56},{"szDecimals":4,"name":"ETH","maxLeverage":25,"marginTableId":55},{"szDecimals":` |
| bitFlyer FX | 取れた（200） | `{"product_code":"FX_BTC_JPY","state":"RUNNING","timestamp":"2026-12-17T12:44:32.4","tick_id":3885783,"best_bid":7381304.0,"best_ask":7383427.0,"best_bid_size":0` |
