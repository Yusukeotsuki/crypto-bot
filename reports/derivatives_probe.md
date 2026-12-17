# 先物の過熱度データの取得テスト

実行: 2026-12-18 02:05。GitHub の実行環境から、口座やAPIキーなしで取れるかを確かめた。

| 提供元 | 結果 | 返ってきた内容の先頭 |
|---|---|---|
| OKX 資金調達率 | 取れた（200） | `{"code":"0","data":[{"formulaType":"withRate","fundingRate":"0.0000538661506593","fundingTime":"1797552000000","impactValue":"20000.0000000000000000","instId":"` |
| OKX 資金調達率の履歴 | 取れた（200） | `{"code":"0","data":[{"formulaType":"withRate","fundingRate":"0.0000590258748552","fundingTime":"1797523200000","instId":"BTC-USDT-SWAP","instType":"SWAP","metho` |
| OKX 建玉 | 取れた（200） | `{"code":"0","data":[{"instId":"BTC-USDT-SWAP","instType":"SWAP","oi":"3147538.69000001137","oiCcy":"31475.3869000001137","oiUsd":"1446615077.00138522567474","ts` |
| Deribit 無期限先物 | 取れた（200） | `{"jsonrpc":"2.0","result":{"timestamp":1797527100716,"state":"open","stats":{"high":46245.5,"low":42433.0,"volume":57193.16791492,"price_change":6.9933,"volume_` |
| Kraken 先物 | 取れた（200） | `{"result":"success","serverTime":"2026-12-17T17:05:00.982Z","ticker":{"symbol":"PF_XBTUSD","last":45913,"lastTime":"2026-12-17T17:04:54.425773435Z","tag":"perpe` |
| Binance 先物 | 取れない（451） | `{   "code": 0,   "msg": "Service unavailable from a restricted location according to 'b. Eligibility' in https://www.binance.com/en/terms. Please contact custom` |
| Bybit | 取れない（403） | `{     error:The Amazon CloudFront distribution is configured to block access from your country }` |
| Hyperliquid | 取れた（200） | `[{"universe":[{"szDecimals":5,"name":"BTC","maxLeverage":40,"marginTableId":56},{"szDecimals":4,"name":"ETH","maxLeverage":25,"marginTableId":55},{"szDecimals":` |
| bitFlyer FX | 取れた（200） | `{"product_code":"FX_BTC_JPY","state":"RUNNING","timestamp":"2026-12-17T17:05:00.6","tick_id":5116330,"best_bid":7424105.0,"best_ask":7426337.0,"best_bid_size":0` |
