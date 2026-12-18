# CCUS CSV Download API (`ccus_csv_dl`)

## 概要

建設キャリアアップシステム（CCUS）から、指定した**現場ID**・**対象年月（YYYYMM）**の「就業履歴（月別集約）」と「就業履歴（月別カレンダー）」をPlaywrightで取得し、Boxに保存するFastAPIアプリケーションです。Boxでの処理結果はMySQLの`ccus_box_upload_history`に記録し、エラーや進行状況はローカルログにも記録します。

- CSVは**CCUSが付けたファイル名を維持**します。ZIPは作成しません。
- Boxの親フォルダの直下に、指定年月のフォルダ（例：`202209`）がなければ作成し、あれば再利用します。
- 同名ファイルは、暫定的にBoxの`modified_at`を**日本時間（JST）の日付**に変換して判定します。同日または未来日なら`SKIPPED`、過去日ならBoxの新しいファイルバージョンとして`UPDATED`、同名がなければ`CREATED`です。
- 将来はBoxの更新日時ではなく、**CSV内部に記載された出力日時**で新旧を判定する予定です（未実装）。
- MySQLの現場IDマスタからの一括取得・定期自動実行は**今後の拡張予定**であり、現時点ではSwagger UIなどから現場IDを指定します。

## フォルダ構成とファイルの役割

```text
ccus_csv_dl/
├── .env                  # CCUS・Box・MySQLの接続設定（秘密情報を含む）
├── main.py               # FastAPI。処理制御、Box年月フォルダ選択、MySQL履歴、ログ
├── monthly_dl.py         # 月別集約CSVの取得
├── calender_dl.py        # 月別カレンダーCSVの取得（ファイル名の綴りはcalender）
├── box_folder.py         # Boxの年月フォルダ検索・新規作成
├── box_upload.py         # Boxへの新規登録・同日スキップ・バージョン更新
├── mysql_history.py      # Box処理結果をMySQLにINSERT
├── mysql_schema.sql      # 履歴テーブル作成用SQL
├── CCUS-record.py        # CCUSログイン後の操作をPlaywright Inspectorで記録
├── box_connect_test.py   # Boxの認証ユーザー・フォルダ参照権限の確認用（既存の補助スクリプト）
├── requirements_box.txt  # Box連携用の依存ライブラリ
├── requirements_mysql.txt # MySQL連携も含む依存ライブラリ
├── readme.md
├── downloads/             # 個別スクリプトの標準保存先
├── logs/
│   └── ccus_api.log       # FastAPIの実行・エラーログ（実行時に作成）
└── screenshots/           # Playwrightエラー時のスクリーンショット
```

上記はプロジェクトの想定構成です。`box_connect_test.py`は元のREADMEに記載されたファイルであり、実際のコード内容はこの更新時に確認していません。過去の試作ファイル（例：`CCUS-dl_new.py`）は本番APIの必須構成ではありません。

### 主要プログラムの詳細

| ファイル | 処理内容 |
|---|---|
| `main.py` | `POST /api/ccus/download`を受け付け、Box年月フォルダを準備、2つのダウンローダーを順番に起動、Boxへ保存し、MySQLへ記録。`GET /health`も提供。 |
| `monthly_dl.py` | CCUSへログイン、現場IDを検索して選択、月別集約画面で年月指定、CSV出力後の「はい」でダウンロード。 |
| `calender_dl.py` | CCUSへログイン、現場IDを検索して選択、月別カレンダーを出力。「910_ダウンロード」→「10_帳票ダウンロード」へ進み、**「ステータス更新」ボタンが消えるまで3秒間隔で再クリック**してからダウンロード。待機上限あり。 |
| `box_folder.py` | 指定された親フォルダ直下を検索し、`YYYYMM`フォルダを再利用（`EXISTING`）または新規作成（`CREATED`）。 |
| `box_upload.py` | Boxフォルダ内の同名ファイルを検索し、`CREATED` / `UPDATED` / `SKIPPED`を判定。既存ファイルの更新ではBoxファイルIDを維持。 |
| `mysql_history.py` | Box処理ごとに`request_id`、現場ID、年月、ファイル種別、BoxファイルID、ファイル名、処理結果、処理日時をINSERT。スキップも履歴に記録。 |
| `CCUS-record.py` | `.env`を使ってCCUSにログイン後、`page.pause()`でPlaywright Inspectorを開き、手動操作をコードとして記録する開発支援ツール。 |
| `mysql_schema.sql` | `ccus_box_upload_history`の新規作成例。既存の現場IDマスタは変更しない。 |

## セットアップ（Windows / Python）

1. PythonとChromiumを利用できる環境を用意します。
2. 必要なパッケージをインストールします。

```cmd
python -m pip install -r requirements_mysql.txt
python -m playwright install chromium
```

3. `main.py`と同じフォルダに`.env`を配置します。値は例示であり、実際の認証情報を設定してください。

```dotenv
LOGIN_URL=https://www.mobile.ccus.jp/
LOGIN_ID=your_ccus_login_id
LOGIN_PASSWORD=your_ccus_password
BOX_ACCESS_TOKEN=your_box_access_token
BOX_FOLDER_ID=your_parent_box_folder_id
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=your_mysql_user
MYSQL_PASSWORD=your_mysql_password
MYSQL_DATABASE=your_database_name
# 任意：ネットワーク公開時のAPIキー
# CCUS_API_KEY=your_api_key
```

`.env`には認証情報が含まれるため、Gitへコミットしたり、画面共有・ログへ出力したりしないでください。Boxの固定アクセストークンは期限切れになるため、継続運用には自動更新方式の導入が必要です。

4. MySQLに履歴テーブル`ccus_box_upload_history`を用意します。新規環境では`mysql_schema.sql`を実行します。既存テーブルがある場合は**削除・再作成せず**、定義を確認してください。

## 起動とSwagger UIでのテスト

```cmd
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

- Swagger UI：`http://127.0.0.1:8000/docs`
- ヘルスチェック：`http://127.0.0.1:8000/health`
- API：`POST /api/ccus/download`

Swagger UIの「Try it out」から、次のようなJSONを入力して「Execute」を押します。

```json
{
  "site_id": "00215345401371",
  "month": "202209",
  "box_folder_id": "447750724261",
  "wait_seconds": 180,
  "headless": false
}
```

- `site_id`：先頭の0を保持する**文字列**。
- `month`：対象年月の6桁文字列（YYYYMM）。2種類のCSVとBoxの子フォルダ名に使用。
- `box_folder_id`：**親フォルダID**。省略時は`.env`の`BOX_FOLDER_ID`を使用。上記のIDは過去のTESTフォルダでのテスト例です。
- `wait_seconds`：検索結果・帳票生成などの待機上限（既定180秒）。
- `headless`：`true`ならブラウザ非表示、`false`なら表示。
- `monthly_output_dir` / `calendar_output_dir`：任意のローカル保存先。省略時はFastAPIが一時フォルダを使用し、処理後に削除します。

**処理順序**：Box年月フォルダを確認・作成 → 月別集約CSV取得 → 月別カレンダーCSV取得 → 各ファイルをBoxの年月フォルダへ登録・更新・スキップ → 各結果をMySQLへ記録 → JSONレスポンス。親フォルダに既にあるCSVは自動移動しません。

### Box上のファイル更新規則（暫定）

| 状況 | action | 動作 |
|---|---|---|
| 対象年月フォルダ内に同名ファイルがない | `CREATED` | 新規アップロード |
| 同名ファイルのBox更新日が今日（JST）または未来 | `SKIPPED` | アップロードしない |
| 同名ファイルのBox更新日が昨日以前（JST） | `UPDATED` | 既存BoxファイルIDに新しいバージョンをアップロード |

**注意**：Boxの`modified_at`は厳密なアップロード日時ではありません。将来的にCSV内の出力日時を解析して置き換える予定です。また、現状はCSVを取得してからBoxの同日判定を行います。

### MySQL履歴の確認

`ccus_box_upload_history`にはファイル単位で履歴を記録します。主な列：`id`, `request_id`, `site_id`, `target_month`, `file_type`, `box_folder_id`, `box_file_id`, `file_name`, `action`, `processed_at_utc`。日時はUTCです。

```sql
SELECT id, request_id, site_id, target_month, file_type,
       box_folder_id, box_file_id, file_name, action, processed_at_utc
FROM ccus_box_upload_history
ORDER BY id DESC
LIMIT 20;
```

`file_type`は`monthly`または`calendar`。`action`は`CREATED`、`UPDATED`、`SKIPPED`です。MySQL書き込みに失敗してもBoxの処理を自動ロールバックしないため、再実行前にBoxの状態を確認してください。

## 個別ダウンロードと操作記録

```cmd
python monthly_dl.py --site-id 00215345401371 --month 202209 --output-dir "C:\CCUS\monthly"
python calender_dl.py --site-id 00215345401371 --month 202209 --output-dir "C:\CCUS\calendar"
python CCUS-record.py
```

- 個別ダウンローダーは元のファイル名で保存し、同名ファイルがローカルにある場合は上書きせずエラーにします。
- `CCUS-record.py`はログイン後の操作記録用で、通常のAPI実行には不要です。Inspectorの記録を共有する際はパスワード等を除去してください。

## ログ・障害対応

- ログ：`logs/ccus_api.log`（UTF-8、10MBでローテーション、バックアップ5世代）。
- 画面操作エラーのスクリーンショット：`screenshots/`。
- 代表的なエラー：`SITE_NOT_FOUND`（現場未検出）、`REPORT_NOT_READY`（帳票待機超過）、`OUTPUT_NOT_FOUND`（保存ファイル未検出）、`BOX_FOLDER_NOT_FOUND`（Boxフォルダ未検出／権限）、`BOX_UNAUTHORIZED`（Box認証）、`MYSQL_HISTORY_FAILED`（MySQL履歴登録失敗）。
- API失敗時はSwagger UIの`Response body`、`request_id`、ログを照合します。機密情報がログやスクリーンショットに含まれる可能性があるため、アクセスを制限してください。

## 運用上の注意と今後の拡張

1. Box APIトークンの自動更新とAPIアクセス制限を本番運用前に整備する。
2. 帳票ダウンロード画面に過去の帳票が複数ある場合、現在のカレンダーダウンローダーは既定で**最初のダウンロードボタン**を選ぶため、帳票の現場ID・年月を行単位で照合する改善が必要。
3. `ステータス更新`ボタンの消失を帳票完成の判定としている。CCUS側のUI変更時は再確認する。
4. MySQL現場IDマスタからの対象抽出、Boxの現場別フォルダ自動作成、定期実行、失敗時再試行は今後の実装対象。
5. Boxの同日判定をCSV内部の出力日時に切り替える予定。

