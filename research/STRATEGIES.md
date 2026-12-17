# 戦略の一覧

段階の意味は `AGENTS.md` の「戦略の段階」を参照。数字は各レポートから。

| 戦略 | 提案 | 実装 | 独立検証 | 段階 | 場所 | 根拠 |
|---|---|---|---|---|---|---|
| Claude の判断（シグナルで起動） | 持ち主 | Claude | 判断の再現テスト2回。選ぶ力はまだ確認できていない | 運用中 | `PLAYBOOK.md` | `reports/replay2/result.md` |
| シグナルに機械的に従う | Claude | Claude | まだ | 比較口座 | `cbot/baseline.py` | `reports/backtest.md` |
| 勢い（日足版：28日、上位3分の1、5日保有） | Codex | Claude | 済。Codex のドル建ての検証と、Claude の円建ての検証が近い水準 | 比較口座、判断材料 | `cbot/momentum.py`、`cbot/momo.py` | `reports/momentum.md` |
| 勢い（上限付き5枠、1時間ごとに損切り） | Codex | Codex | 済。数字は再現できた。持ち高が小さく、優位性の証拠としては弱い | 比較口座（2026-12-17 に取り込み） | `cbot/momentum_account.py` | `research/verification/2026-12-17-pr1-momentum-risk.md` |
| 勢い（28・56・90日均等） | Codex | Codex | 済。現物の数字は一致。BTC 中心では下落が小さいが、XRP・DOGE 単独では28日より悪い | 比較口座（2026-12-17 に取り込み） | `cbot/ensemble.py` | [5銘柄の結果](proposals/002-ensemble.md)、[確認の記録](verification/2026-12-17-pr2-ensemble.md) |
| 相場の状態で戦略を切り替える | Codex | まだ | まだ | 提案 | `research/proposals/001-regime-switching.md` | これから |
| 先物の過熱度（資金調達率、建玉、先物と現物の差） | Codex | Codex（研究のみ） | 一部。現物の行は一致。先物のデータを使う4条件は再実行していない | 資金調達率・建玉の縮小案は採用保留。先物と現物の差は未検証 | `research/verification/ensemble.py` | [4条件の比較](proposals/003-derivatives.md) |
| オンチェーンの資金流入 | Codex | まだ | まだ | 提案。データの提供元が未定 | — | — |
| BTC・ETH下落トレンドの空売り | Codex | Codex（研究のみ） | まだ | 過去検証済み、独立検証待ち | `research/verification/downtrend.py` | [条件と結果](proposals/004-downtrend.md) |
| BTC・ETHの動的配分 | Codex | Codex（研究のみ） | まだ | 過去検証済み、採用保留 | `research/verification/allocation.py` | [比較](proposals/005-allocation.md) |
| 変動率調整・相対強弱・年次選択 | Codex | Codex（研究のみ） | まだ | 過去検証済み、採用保留 | `research/verification/rolling.py` | [結果](proposals/006-rolling.md) |
| 買い増し・複数期間・年次配分 | Codex | Codex（研究のみ） | まだ | 過去検証済み、採用保留 | `research/verification/trend_mix.py` | [結果](proposals/007-trend-mix.md) |
| 出来高・先物・局面分類 | Codex | Codex（研究のみ） | まだ | 過去検証済み、90日評価待ち | `research/verification/filters.py`、`forward.py` | [結果](proposals/008-filters.md) |
| LightGBMと市場間比較 | Codex | Codex（研究のみ） | まだ | 過去検証済み、採用保留 | `research/verification/meta.py` | [結果](proposals/009-meta.md) |
| 売買別学習・段階配分・出来高 | Codex | Codex（研究のみ） | まだ | 過去検証済み、採用保留 | `research/verification/sizing.py` | [結果](proposals/010-sizing.md) |
| 費用後回帰・確率補正・3条件決済 | Codex | Codex（研究のみ） | まだ | 過去検証済み、採用保留 | `research/verification/expectancy.py` | [結果](proposals/011-expectancy.md) |
