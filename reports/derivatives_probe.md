# 先物の過熱度データの取得テスト

実行: 2026-12-17 20:56。GitHub の実行環境から、口座やAPIキーなしで取れるかを確かめた。

| 提供元 | 結果 | 返ってきた内容の先頭 |
|---|---|---|
| OKX 資金調達率 | 取れた（200） | `{"code":"0","data":[{"formulaType":"withRate","fundingRate":"0.0000951540157790","fundingTime":"1797523200000","impactValue":"20000.0000000000000000","instId":"` |
| OKX 資金調達率の履歴 | 取れた（200） | `{"code":"0","data":[{"formulaType":"withRate","fundingRate":"0.0000611524511558","fundingTime":"1797494400000","instId":"BTC-USDT-SWAP","instType":"SWAP","metho` |
| OKX 建玉 | 取れた（200） | `{"code":"0","data":[{"instId":"BTC-USDT-SWAP","instType":"SWAP","oi":"3277813.94000001013","oiCcy":"32778.1394000001013","oiUsd":"1498773868.43712463192224","ts` |
| Deribit 無期限先物 | 取れた（200） | `{"jsonrpc":"2.0","result":{"timestamp":1797508615042,"state":"open","stats":{"high":45837.5,"low":42433.0,"volume":60462.9089371,"price_change":3.9768,"volume_d` |
| Kraken 先物 | 取れた（200） | `{"result":"success","serverTime":"2026-12-17T11:56:55.179Z","ticker":{"symbol":"PF_XBTUSD","last":45685,"lastTime":"2026-12-17T11:56:49.58433034Z","tag":"perpet` |
| Binance 先物 | 取れない（451） | `{   "code": 0,   "msg": "Service unavailable from a restricted location according to 'b. Eligibility' in https://www.binance.com/en/terms. Please contact custom` |
| Bybit | 取れない（403） | `{     error:The Amazon CloudFront distribution is configured to block access from your country }` |
| Hyperliquid | 取れた（200） | `[{"universe":[{"szDecimals":5,"name":"BTC","maxLeverage":40,"marginTableId":56},{"szDecimals":4,"name":"ETH","maxLeverage":25,"marginTableId":55},{"szDecimals":` |
| bitFlyer FX | 取れた（200） | `{"product_code":"FX_BTC_JPY","state":"RUNNING","timestamp":"2026-12-17T11:56:55.937","tick_id":3707849,"best_bid":7399241.0,"best_ask":7401222.0,"best_bid_size"` |
