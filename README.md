# 会場ナビ MVP
仕様は docs/SPEC.md、受入手順は docs/ACCEPTANCE.md。Claude Codeへの指示は CLAUDE.md。

## ローカル確認
`python3 tests/check.py` の後、`python3 -m http.server 8000 --directory public` を実行し localhost:8000 を開く。localhost以外ではService WorkerにHTTPSが必要。

## テスト
- `python3 tests/check.py`：静的検査（Nodeがなければ macOS の JavaScriptCore で構文検査）。private-data があれば分割・件数規則も検査。
- `python3 tests/browser_test.py`：ブラウザ統合テスト。依存追加なし（Python標準ライブラリ + ローカルのChrome、`CHROME` 環境変数でパス指定可）。合成データのみ使用。Chromeでの検証のため、iPhone実機確認の代わりにはならない。

## 更新
公開ファイルを変更したら `public/sw.js` の `CACHE` と `public/app.js` の `VERSION` を同じ番号で上げる（check.pyが検査）。新版は待機し、アプリ上部の「更新を適用」で切り替わる。イベント前に最終版を確定し、以後デプロイしない。

## 公開
新規Publicリポジトリを作成。private-dataを絶対にコミットしない。GitHub Settings > Pages > Source: GitHub Actions。ActionsからDeploy static PWAを手動実行。公開前にgit diff --cachedと履歴を確認（ACCEPTANCE.md B）。ZIPそのものを公開しない。

## iPhone
SafariでURLを開きホーム画面に追加。ホーム画面から起動し設定で各自のJSONと無印地図 map-plain.png を取り込む。ファイルはAirDrop等で個別に渡す。機内モードで再起動テスト。バックアップは共有シートから「ファイル」に保存し、PNGは別途保持する。
