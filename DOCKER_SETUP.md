# CCUS API Docker Compose 起動手順

## ファイル配置

`Dockerfile`、`docker-compose.yml`、`.dockerignore`を、`main.py`・`monthly_dl.py`・`calender_dl.py`・`box_folder.py`・`box_upload.py`・`mysql_history.py`・`requirements_mysql.txt`と同じフォルダに配置します。既存の`.env`も同じ場所に残します。`.env`はDockerイメージにコピーされず、Composeの`env_file`でコンテナに環境変数として渡されます。

## MySQL接続の注意

Windowsホスト上でMySQLを実行している場合、コンテナ内の`127.0.0.1`はコンテナ自身を指します。`.env`の`MYSQL_HOST`を`host.docker.internal`に変更してください。MySQLがDockerの別サービスなら、そのComposeサービス名を指定します。MySQLが外部サーバーなら接続可能なホスト名/IPを指定します。MySQL側で接続許可、ユーザー権限、ファイアウォールを確認してください。

## 起動

```cmd
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose logs -f ccus-api
```

ブラウザで`http://127.0.0.1:8000/docs`を開き、`POST /api/ccus/download`を実行します。ヘルスチェックは`http://127.0.0.1:8000/health`です。

```json
{
  "site_id": "00215345401371",
  "month": "202209",
  "box_folder_id": "447750724261",
  "wait_seconds": 180,
  "headless": false
}
```

`headless=false`でも仮想ディスプレイ（Xvfb）で動作します。ブラウザ画面はWindowsデスクトップには表示されません。エラー時は`screenshots`、ログは`logs/ccus_api.log`を確認します。

## 運用上の注意

- APIはWindowsホストの`127.0.0.1:8000`にのみ公開します。別端末からのアクセスが必要な場合は、認証・HTTPS・アクセス制御を設計してから公開してください。`.env`に`CCUS_API_KEY`を設定した場合はSwaggerから`X-API-Key`ヘッダーが必要です。
- 既存のMySQLは起動しません。接続先のMySQLが利用可能である必要があります。
- `monthly_output_dir` / `calendar_output_dir`はコンテナ内部のパスです。Windowsの`C:\...`を直接指定しないでください。永続保存したい場合は`/app/downloads/...`のようにマウントされたパスを使用してください。
- `main.py`は実行ごとに`/app`配下の一時ディレクトリを作成し、通常は処理後に削除します。
- コンテナイメージにはPlaywright Chromiumと日本語フォントをインストールします。初回ビルドには時間とディスク容量が必要です。
- Chromiumの共有メモリ不足を避けるため`ipc: host`を使用し、`init: true`で子プロセスを回収します。Linuxコンテナの権限・分離方針は本番運用前に見直してください。
- CCUS・Box・MySQLの外部接続を伴う実機テストは未実施です。まず`/health`、次に実際のAPI呼び出しを検証してください。

## 停止・更新

```cmd
docker compose down
docker compose up -d --build
docker compose logs --tail 100 ccus-api
```
