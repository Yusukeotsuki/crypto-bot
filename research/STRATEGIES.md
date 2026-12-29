# 戦略の一覧

段階の意味は `AGENTS.md` の「戦略の段階」を参照。数字は各レポートから。

| 戦略 | 提案 | 実装 | 独立検証 | 段階 | 場所 | 根拠 |
|---|---|---|---|---|---|---|
| Claude の判断（毎朝の相場観 → シグナルで起動） | 持ち主 | Claude | 判断の再現テスト2回。選ぶ力はまだ確認できていない。相場観は過去にさかのぼって公平に試せないので、毎日の予想をコードが採点する（2026-12-18〜） | 運用中 | `OUTLOOK.md`、`PLAYBOOK.md`、`cbot/outlook.py` | `reports/replay2/result.md`、`STATUS.md` の「予想の答え合わせ」 |
| シグナルに機械的に従う | Claude | Claude | まだ | 比較口座 | `cbot/baseline.py` | `reports/backtest.md` |
| 勢い（日足版：28日、上位3分の1、5日保有） | Codex | Claude | 済。Codex のドル建ての検証と、Claude の円建ての検証が近い水準 | 比較口座、判断材料 | `cbot/momentum.py`、`cbot/momo.py` | `reports/momentum.md` |
| 勢い（上限付き5枠、1時間ごとに損切り） | Codex | Codex | 済。数字は再現できた。持ち高が小さく、優位性の証拠としては弱い | 比較口座（2026-12-17 に取り込み） | `cbot/momentum_account.py` | `research/verification/2026-12-17-pr1-momentum-risk.md` |
| 勢い（28・56・90日均等） | Codex | Codex | 済。現物の数字は一致。BTC 中心では下落が小さいが、XRP・DOGE 単独では28日より悪い | 比較口座（2026-12-17 に取り込み） | `cbot/ensemble.py` | [5銘柄の結果](proposals/002-ensemble.md)、[確認の記録](verification/2026-12-17-pr2-ensemble.md) |
| 相場の状態で戦略を切り替える | Codex | まだ | まだ | 提案 | `research/proposals/001-regime-switching.md` | これから |
| 先物の過熱度（資金調達率、建玉、先物と現物の差） | Codex | Codex（研究のみ） | 一部。現物の行は一致。先物のデータを使う4条件は再実行していない | 資金調達率・建玉の縮小案は採用保留。先物と現物の差は未検証 | `research/verification/ensemble.py` | [4条件の比較](proposals/003-derivatives.md) |
| オンチェーンの資金流入 | Codex | まだ | まだ | 提案。データの提供元が未定 | — | — |
| BTC・ETH下落トレンドの空売り | Codex | Codex（研究のみ） | 済。別に書いた計算で近い値。利益は下落した年（2022、2026）に集中し、コスト2倍や1日遅れで大きく減る | 過去検証済み、採用保留（2026-12-17 に研究として取り込み） | `research/verification/downtrend.py` | [条件と結果](proposals/004-downtrend.md) |
| BTC・ETHの動的配分 | Codex | Codex（研究のみ） | 済。表の90個が別に書いた計算と一致。「上向きのときだけ買う」条件は1日遅れに弱い | 過去検証済み、採用保留（2026-12-17 に研究として取り込み） | `research/verification/allocation.py` | [比較](proposals/005-allocation.md) |
| 中期トレンド、空売りの延長、米ドル流動性とFOMC初動 | Codex | Codex（研究のみ） | 再実行で表の115個が一致（同じコードの再現。コードの読み込みはまだ） | 過去検証済み、採用保留 | `research/verification/cycles.py`、`announcement.py` | [結果](proposals/015-cycles.md) |
| 変動率調整・相対強弱・年次選択 | Codex | Codex（研究のみ） | 再実行で表の60個が一致（同じコードの再現） | 過去検証済み、採用保留 | `research/verification/rolling.py` | [結果](proposals/006-rolling.md) |
| 買い増し・複数期間・年次配分 | Codex | Codex（研究のみ） | 再実行で表の84個が一致（同じコードの再現） | 過去検証済み、採用保留 | `research/verification/trend_mix.py` | [結果](proposals/007-trend-mix.md) |
| 出来高・先物・局面分類 | Codex | Codex（研究のみ） | 再実行で表の84個が一致（同じコードの再現） | 過去検証済み、90日評価待ち | `research/verification/filters.py`、`forward.py` | [結果](proposals/008-filters.md) |
| LightGBMと市場間比較 | Codex | Codex（研究のみ） | 済。表の204個が一致。BTC・ETH では設定27通りで下落が小さいが、効いたのは2024年だけで、XRP・DOGE では効かない | 過去検証済み、採用保留 | `research/verification/meta.py` | [結果](proposals/009-meta.md) |
| 売買別学習・段階配分・出来高 | Codex | Codex（研究のみ） | 再実行で表の252個が一致（同じコードの再現。コードの読み込みはまだ） | 過去検証済み、採用保留 | `research/verification/sizing.py` | [結果](proposals/010-sizing.md) |
| 費用後回帰・確率補正・3条件決済 | Codex | Codex（研究のみ） | 再実行で表の246個が一致（同じコードの再現。コードの読み込みはまだ） | 過去検証済み、採用保留 | `research/verification/expectancy.py` | [結果](proposals/011-expectancy.md) |
| 前向きの比較（基準・条件なし・出来高・機械学習、BTC・ETH） | Codex（005・008・009） | Claude（`cbot/forward.py` に固定） | 固定した計算が研究の結果と一致することを確認 | 比較（2026-12-18 開始、持ち主の指示） | `cbot/forward.py`、`state/forward.json` | [決めごと](../docs/forward-comparison.md) |
| ATR・追随決済・保有期限・軽量化・外部市場 | Codex | Codex（研究のみ） | 再実行で表の378個が一致（同じコードの再現。コードの読み込みはまだ） | 過去検証済み、採用保留 | `research/verification/exits.py` | [結果](proposals/012-exits.md) |
| 政策・発言・暗号技術の報道と相場の方向 | Codex | Codex（研究のみ） | 再実行で表の18個が一致。出どころの一覧は17件中2件を確認 | 公表日14件を事後調査、採用保留 | `research/verification/events.py`、`event_study.py` | [結果](proposals/013-events.md) |
| 金利予想の変化・関税と先物建玉、ニュース解釈の採点 | Codex | Codex（研究のみ） | 再実行で表の75個が一致。毎朝の手順への追加（2a・2b）はそのままは入れず、考え方だけを `OUTLOOK.md` に反映 | 35公表日を調査。確率の検証は未開始 | `research/verification/shocks.py`、`news_forecasts.py` | [結果](proposals/014-shocks.md) |
| Baseの実行者・受取人と費用の照合 | Codex | Codex（読取のみ） | 未実施 | 探索。固定12件と別の連続12ブロックを確認 | [実装](base_receipts/README.md) | [提案・観測結果](proposals/015-base-receipts.md) |

PR の確認の記録：[#3・#4](verification/2026-12-17-pr3-pr4-switching.md)、[#5〜#10](verification/2026-12-17-pr5-pr8-filters-ml.md)、[#13〜#16](verification/2026-12-18-pr13-pr15.md)。
