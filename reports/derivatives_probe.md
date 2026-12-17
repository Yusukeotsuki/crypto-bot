# 先物の過熱度データの取得テスト

実行: 2026-12-17 21:00。GitHub の実行環境から、口座やAPIキーなしで取れるかを確かめた。

| 提供元 | 結果 | 返ってきた内容の先頭 |
|---|---|---|
| OKX 資金調達率 | 取れた（200） | `{"code":"0","data":[{"formulaType":"withRate","fundingRate":"0.0000936612053566","fundingTime":"1797523200000","impactValue":"20000.0000000000000000","instId":"` |
| OKX 資金調達率の履歴 | 取れた（200） | `{"code":"0","data":[{"formulaType":"withRate","fundingRate":"0.0000611524511558","fundingTime":"1797494400000","instId":"BTC-USDT-SWAP","instType":"SWAP","metho` |
| OKX 建玉 | 取れた（200） | `{"code":"0","data":[{"instId":"BTC-USDT-SWAP","instType":"SWAP","oi":"3282945.75000000997","oiCcy":"32829.4575000000997","oiUsd":"1501021889.92350455846346","ts` |
| Deribit 無期限先物 | 取れた（200） | `{"jsonrpc":"2.0","result":{"timestamp":1797508853148,"state":"open","stats":{"high":45837.5,"low":42433.0,"volume":60530.22473184,"price_change":4.1081,"volume_` |
| Kraken 先物 | 取れた（200） | `{"result":"success","serverTime":"2026-12-17T12:00:53.43Z","ticker":{"symbol":"PF_XBTUSD","last":45697,"lastTime":"2026-12-17T12:00:53.323986635Z","tag":"perpet` |
| Binance 先物 | 取れない（451） | `{   "code": 0,   "msg": "Service unavailable from a restricted location according to 'b. Eligibility' in https://www.binance.com/en/terms. Please contact custom` |
| Bybit | 取れない（403） | `{     error:The Amazon CloudFront distribution is configured to block access from your country }` |
| Hyperliquid | 取れた（200） | `[{"universe":[{"szDecimals":5,"name":"BTC","maxLeverage":40,"marginTableId":56},{"szDecimals":4,"name":"ETH","maxLeverage":25,"marginTableId":55},{"szDecimals":` |
| bitFlyer FX | 取れた（200） | `{"product_code":"FX_BTC_JPY","state":"RUNNING","timestamp":"2026-12-17T12:00:53.403","tick_id":3724429,"best_bid":7401145.0,"best_ask":7402882.0,"best_bid_size"` |
