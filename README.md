# kiyose-birdline-drive （清瀬市・野鳥観察 LINE 投稿フォーム / Google Drive 保存）

Flask + Leaflet の投稿フォーム。**CSV もメディアも Google Drive に保存**します。Render (GitHub連携) で動作。

## 機能
- 地図クリックで緯度経度を取得（必須）
- 画像/動画/音声を複数アップロード
- 画像の EXIF から観察日を自動補完（未入力時）
- 確認画面 → 送信 → お礼表示
- Google Drive:
  - ルートフォルダ直下に `observations.csv`（自動生成・追記）
  - `media/YYYYMMDD/` にメディア保存
- 任意: LINE Notify で管理通知

## Google 側の準備（初回のみ）
1. **Google Cloud Console** でプロジェクトを作り **Google Drive API** を有効化
2. **サービスアカウント**を作成 → JSON キーを発行
3. Google Drive に保存用フォルダ（例: `清瀬市野鳥観察`）を作成し、
   **サービスアカウントのメール（`...iam.gserviceaccount.com`）を編集者として共有**
4. そのフォルダの URL から **フォルダID** を取得（`folders/XXXX...` の `XXXX...` 部分）

## Render デプロイ
1. 本フォルダを GitHub に push
2. Render で Web Service を作成（Python）
   - Build: `pip install -r requirements.txt`
   - Start: `gunicorn -w 2 -b 0.0.0.0:$PORT app:app`
3. **環境変数** を設定
   - `DRIVE_ROOT_FOLDER_ID` … 上記のフォルダID
   - `GOOGLE_SERVICE_ACCOUNT_JSON_B64` … サービスアカウント JSON を base64 化した文字列（推奨）
     - 例: `base64 -w0 service-account.json` で作成（Windows: `certutil -encode` など）
   - （任意）`LINE_NOTIFY_TOKEN`
   - `SECRET_KEY` は Render 側で Generate 推奨
4. デプロイすると `/health` が `{"status":"ok"}` を返せば成功

## ローカル開発
```bash
python -m venv .venv && source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
# .env に DRIVE_ROOT_FOLDER_ID と GOOGLE_SERVICE_ACCOUNT_JSON_B64 を設定（ローカルでも同様に動作可）
python app.py  # http://127.0.0.1:10000
```

## データ仕様
- CSV 列: `timestamp_iso, lat, lng, species, count, obs_date, memo, observer, contact, media_paths`
- `media_paths` は `media/YYYYMMDD/ファイル名` を `;` 区切りで格納

## セキュリティ/運用メモ
- サービスアカウントは保存フォルダだけに共有（最小権限）。
- ファイル名は `secure_filename()` 済み。拡張子で簡易フィルタ。必要なら MIME 検査を追加。
- 連絡先は軽い整形（TEL/MAIL/LINE プレフィックス）。厳密なバリデーションは要件次第。
- 公開用URLの発行や ACL 設定はしていません（必要であれば Drive API で共有リンク生成を追加可能）。

## 変更点（ローカル保存版→Drive保存版）
- ローカル `data/` は廃止。アップロードは `/tmp` に一時保存 → 即 Drive へ移動
- `observations.csv` は Drive にダウンロードして追記 → 更新（初回は新規作成）

© 清瀬の自然を守る会
