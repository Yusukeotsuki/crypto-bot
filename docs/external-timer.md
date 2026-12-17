# 外部のタイマーから毎時起動する

GitHub のスケジュール実行（`tick.yml` の `cron`）は、混雑時に遅れたり飛ばされたりする。2026-12-17 は、8:29 から21時台までの13回の予定のうち、
スケジュールで動いたのは1回だけだった。手動での実行（`workflow_dispatch`）は毎回成功するので、外部のタイマーから手動実行と同じ入口を毎時たたく。

- タイマーは Google Apps Script（Google のアカウントで無料）。コードは [`external-timer.gs`](external-timer.gs)。
- 同じスクリプトで、日本株の `kabu-bot` の日次の処理（平日の17時台）も起動する。
- GitHub 側のスケジュールは予備として残す。両方が動いても、処理は順番に実行され、同じ売買を二重に行うことはない。
- 自動実行のファイル（`.github/workflows/`）は変えていない。

## 手順

### 1. GitHub でトークンを作る

GitHub の右上のアイコン → Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token。

| 項目 | 入れるもの |
|---|---|
| Token name | `external-timer` など |
| Expiration | 選べるいちばん長い期間 |
| Repository access | Only select repositories → `crypto-bot` と `kabu-bot` |
| Permissions → Repository permissions → Actions | Read and write |

ほかの権限は足さない。作成後に表示される `github_pat_` で始まる文字列を控える（表示は1回だけ）。

このトークンでできるのは、2つのリポジトリの自動実行の起動・中止・無効化まで。コードの変更や、登録済みの秘密情報の読み出しはできない。
**トークンは、リポジトリ、Claude との会話、スクリプトのコードのどこにも書かない。**

### 2. Google Apps Script にスクリプトを置く

1. <https://script.google.com> を開き、「新しいプロジェクト」を作る。
2. 最初から入っているコードを消し、[`external-timer.gs`](external-timer.gs) の中身を貼って保存する。
3. 左の歯車「プロジェクトの設定」→ 下の「スクリプト プロパティ」→「スクリプト プロパティを追加」。プロパティに `GITHUB_TOKEN`、値に手順1のトークンを入れて保存する。

### 3. 1回動かして確かめる

エディタに戻り、上の関数の選択を `hourly` にして「実行」。初回は Google の承認画面が出るので、自分のアカウントで許可する。
下の実行ログに `Yusukeotsuki/crypto-bot tick.yml: 204`（または `200`）と出れば成功。GitHub の Actions に `tick` の実行が1つ増える。

`401` や `403` はトークンの間違いか権限不足、`404` はリポジトリの選び忘れ。

### 4. 毎時のトリガーを付ける

左の時計「トリガー」→「トリガーを追加」。

| 項目 | 選ぶもの |
|---|---|
| 実行する関数 | `hourly` |
| イベントのソース | 時間主導型 |
| 時間ベースのトリガーのタイプ | 時間ベースのタイマー |
| 時間の間隔 | 1時間おき |

毎時、Google が決めた同じ分に実行される。失敗したときは Google からメールが届く。

## 止めるとき・期限が来たとき

- 止める：Apps Script の「トリガー」で削除する。GitHub の Settings でトークンを削除（Revoke）すると、起動そのものができなくなる。
- トークンの期限が切れると `401` で失敗し、メールが届く。手順1で作り直し、手順2の3でスクリプト プロパティの値を入れ替える。
