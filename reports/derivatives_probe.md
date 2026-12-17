# 先物の過熱度データの取得テスト

実行: 2026-12-18 01:50。GitHub の実行環境から、口座やAPIキーなしで取れるかを確かめた。

| 提供元 | 結果 | 返ってきた内容の先頭 |
|---|---|---|
| OKX 資金調達率 | 取れた（200） | `{"code":"0","data":[{"formulaType":"withRate","fundingRate":"0.0000572056391579","fundingTime":"1797552000000","impactValue":"20000.0000000000000000","instId":"` |
| OKX 資金調達率の履歴 | 取れた（200） | `{"code":"0","data":[{"formulaType":"withRate","fundingRate":"0.0000590258748552","fundingTime":"1797523200000","instId":"BTC-USDT-SWAP","instType":"SWAP","metho` |
| OKX 建玉 | 取れた（200） | `{"code":"0","data":[{"instId":"BTC-USDT-SWAP","instType":"SWAP","oi":"3147380.73000001034","oiCcy":"31473.8073000001034","oiUsd":"1438894343.09556472715848","ts` |
| Deribit 無期限先物 | 取れた（200） | `{"jsonrpc":"2.0","result":{"timestamp":1797526239123,"state":"open","stats":{"high":46245.5,"low":42433.0,"volume":57359.38057812,"price_change":6.6365,"volume_` |
| Kraken 先物 | 取れた（200） | `{"result":"success","serverTime":"2026-12-17T16:50:39.345Z","ticker":{"symbol":"PF_XBTUSD","last":45693,"lastTime":"2026-12-17T16:50:38.437622396Z","tag":"perpe` |
| Binance 先物 | 取れない（451） | `{   "code": 0,   "msg": "Service unavailable from a restricted location according to 'b. Eligibility' in https://www.binance.com/en/terms. Please contact custom` |
| Bybit | 取れない（403） | `{     error:The Amazon CloudFront distribution is configured to block access from your country }` |
| Hyperliquid | 取れた（200） | `[{"universe":[{"szDecimals":5,"name":"BTC","maxLeverage":40,"marginTableId":56},{"szDecimals":4,"name":"ETH","maxLeverage":25,"marginTableId":55},{"szDecimals":` |
| bitFlyer FX | 取れた（200） | `{"product_code":"FX_BTC_JPY","state":"RUNNING","timestamp":"2026-12-17T16:50:39.577","tick_id":5047502,"best_bid":7388573.0,"best_ask":7390915.0,"best_bid_size"` |
