# Baseの支払いを取引単位で確かめる

[提案と判断記録](../proposals/015-base-receipts.md) ｜ [選定した12件](cases.csv)

Python 3.10以上の標準ライブラリを使う。秘密鍵、口座接続、署名、トランザクション送信を使わない。リポジトリ直下から実行する。

```sh
python3 -m unittest discover -s research/base_receipts
python3 research/base_receipts/observed.py
```

上は合成データのテストと、公開画面から転記した金額の算術チェック。以下は[PublicNodeのBase公開RPC](https://base.publicnode.com/)を読み取る。出力先は一時ディレクトリで、同名のファイルがあると置き換える。確認済みの小さい範囲で実行すること。各ブロックの全取引を含むので広範囲の収集には別途インデックスが必要になる。

```sh
python3 research/base_receipts/scan.py --cases --out /tmp/cases.json
python3 research/base_receipts/scan.py --start 76803399 --count 12 --out /tmp/sample.json
python3 research/base_receipts/scan.py --count 12 --out /tmp/finalized.json
```

- cases は予め選定した12取引。探索時の300行を完全再現するデータではない。選定外の失敗取引も含めた採算を出す用途には使えない。
- start は開始ブロックを固定する。未指定なら実行時点の確定済みブロック末尾から指定数を読む。初回サンプルを再現するときは出力の blocks の先頭を指定する。ブロック数の範囲は1〜100。
- 金額は整数。partial_wei は送信者に関するWETH受取額からWETH流出、成功時の送付ETH、取引費用を引いた差額。ETHとWETHは1対1と仮定。手数料は実行ガス代、L1データ費、判明したオペレーター費。欠損なら保留する。ETH内部送金、WETHのラップ・アンラップ、保有資産の原価、別取引の支払い、報酬の換金費などは未反映。従って純利益ではない。
- flags が付いた成功取引は review として隔離し、失敗取引も記録する。主なフラグは burn（持分等の焼却）、other_out（他トークンの支出）、refill（資金補充）、distribution（既知の分配イベント）。誰でも送れるトークンや同じイベント形式の別実装により誤分類し得る。
- unclassified は調査候補。受給条件を確認するまで報酬として数えない。候補のある組は target と selector で集約し、送信者ごとの成功数と失敗費を計算する。同じ識別子でも契約の実装・版は別途照合する。補充などが混ざる組は合計を空欄にする。
- 主要な照合対象は正規WETH。受取人が送信者と異なる場合やcbBTCで終わる取引は自動的に収益に認定しない。取引ログの受取先と資産別の差分を別途追う。トークン名の文字列で正規資産を決めない。

[Base RPC](https://docs.base.org/base-chain/quickstart/connecting-to-base) ｜ [手数料](https://docs.base.org/specifications/transactions/network-fees) ｜ [Blockscout](https://base.blockscout.com)

### 固定した標本の再取得

```sh
python3 research/base_receipts/scan.py --start 76931539 --count 12 --out /tmp/dec30.json
```

results.json の summaries と照合する。unreviewed は画面での個別精査がまだの意味で、12件全てにRPCで機械照合を行った。書き込んだ出力の検証は以下のコマンドで行う。

```sh
python3 research/base_receipts/check_results.py /tmp/cases.json /tmp/dec30.json
```
