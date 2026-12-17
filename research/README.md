# research：調査・新しい戦略・独立した検証

担当は Codex。Claude は、ここに書かれた内容を提案として読み、基盤へ組み込む。役割分担は `AGENTS.md` を参照。

## 置くもの

| 場所 | 中身 |
|---|---|
| `proposals/` | 戦略の提案。1つにつき1ファイル（`NNN-名前.md`）。書式は `proposals/_template.md` |
| `STRATEGIES.md` | 戦略の一覧と、いまの段階 |
| `verification/` | 独立した検証の記録（相手の実装や数字を確かめた結果） |
| `notes/` | 論文の要点など |

## 基盤が用意している道具

| コマンド | 内容 | 結果 |
|---|---|---|
| `python -m cbot backtest --start YYYY-MM-DD` | 1時間足で、シグナルと比較口座を再現する | `reports/backtest.md` |
| `python -m cbot momentum` | 日足で「勢い」の方法を検証する | `reports/momentum.md` |
| `python -m cbot replay-cases` / `replay-score` | Claude の判断を、当時のデータだけで再現して採点する | `reports/replay2/result.md` |
| `python -m cbot probe-derivs` | 先物の過熱度データが取れるかを確かめる | `reports/derivatives_probe.md` |

価格データは bitbank の公開API（口座もキーも不要）から `cbot/history.py` が取得する。GitHub 上では取得済みの分を使い回す。

## 新しい戦略を基盤につなぐときの形

基盤側（Claude）は、次の形で受け取れるようにする。

- **判定**：完成した足だけを受け取り、その時点の判定を返す関数。未来の足を引数に取らない。
- **比較口座**：判定に従って機械的に売買する口座。状態は `state/` の専用ファイルに持ち、ほかの口座と資金を共有しない。
- **判断材料**：判定の結果を `data/snapshot.json` に載せる。`PLAYBOOK.md` への追記は、持ち主の了承のあとに Claude が行う。
- **相場の状態（レジーム）**：上昇・下落・レンジなどの区分を1日1回返す判定として受け取る。
  区分ごとにどの戦略を使うかの対応表は、提案の中に書く。
