import csv
import os
import re
import io
import base64
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple

from flask import (
    Flask, render_template, request, redirect, url_for, flash, send_from_directory, session
)
from werkzeug.utils import secure_filename
from PIL import Image, ExifTags

# Google Drive API
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload, MediaIoBaseUpload
from google.oauth2 import service_account

# -----------------------------
# 設定
# -----------------------------
ALLOWED_EXTENSIONS = {
    # 画像
    "jpg", "jpeg", "png", "webp",
    # 動画
    "mp4", "mov", "m4v", "avi", "wmv",
    # 音声
    "wav", "mp3", "m4a", "aac", "ogg",
}
MAX_CONTENT_LENGTH = 1024 * 1024 * 200  # 200MB

# 任意: LINE Notify（管理者向け通知）
import requests
LINE_NOTIFY_TOKEN = os.getenv("LINE_NOTIFY_TOKEN", "")

# Drive ルートフォルダ（必須）: このフォルダ直下に observations.csv と media/YYYYMMDD/ を作ります
DRIVE_ROOT_FOLDER_ID = os.getenv("DRIVE_ROOT_FOLDER_ID", "").strip()

# サービスアカウント JSON の渡し方（どちらか必須）
# 1) GOOGLE_SERVICE_ACCOUNT_JSON_B64: base64 エンコードしたJSON文字列
# 2) GOOGLE_SERVICE_ACCOUNT_JSON:     プレーンなJSON文字列
GOOGLE_SERVICE_ACCOUNT_JSON_B64 = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON_B64", "").strip()
GOOGLE_SERVICE_ACCOUNT_JSON = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()

SCOPES = ["https://www.googleapis.com/auth/drive.file"]

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", os.urandom(24))
app.config["MAX_CONTENT_LENGTH"] = MAX_CONTENT_LENGTH

# -----------------------------
# Google Drive ユーティリティ
# -----------------------------

def _write_service_account_file() -> str:
    """
    Render 環境では秘密鍵をファイルとして置かず、環境変数から一時的に service_account.json を生成します。
    戻り値は一時ファイルパス。
    """
    content = None
    if GOOGLE_SERVICE_ACCOUNT_JSON_B64:
        content = base64.b64decode(GOOGLE_SERVICE_ACCOUNT_JSON_B64).decode("utf-8")
    elif GOOGLE_SERVICE_ACCOUNT_JSON:
        content = GOOGLE_SERVICE_ACCOUNT_JSON
    else:
        raise RuntimeError("サービスアカウント情報が設定されていません。環境変数 GOOGLE_SERVICE_ACCOUNT_JSON_B64 もしくは GOOGLE_SERVICE_ACCOUNT_JSON を設定してください。")

    tmp_path = "/tmp/service_account.json"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(content)
    return tmp_path


def get_drive_service():
    path = _write_service_account_file()
    creds = service_account.Credentials.from_service_account_file(path, scopes=SCOPES)
    return build("drive", "v3", credentials=creds)


def drive_find_file(service, name: str, parent_id: str) -> Optional[str]:
    """親フォルダ直下で完全一致するファイルIDを返す。なければ None"""
    q = "name = '{}' and '{}' in parents and trashed = false".format(name.replace(\"'\", \"\\'\"), parent_id)
    res = service.files().list(q=q, fields="files(id, name)", pageSize=10).execute()
    files = res.get("files", [])
    return files[0]["id"] if files else None


def drive_ensure_folder(service, name: str, parent_id: str) -> str:
    """親フォルダ直下に name のフォルダを作成（なければ）。ID を返す。"""
    q = "name = '{}' and mimeType = 'application/vnd.google-apps.folder' and '{}' in parents and trashed = false".format(
        name.replace(\"'\", \"\\'\"), parent_id
    )
    res = service.files().list(q=q, fields="files(id, name)", pageSize=10).execute()
    files = res.get("files", [])
    if files:
        return files[0]["id"]
    meta = {"name": name, "mimeType": "application/vnd.google-apps.folder", "parents": [parent_id]}
    folder = service.files().create(body=meta, fields="id").execute()
    return folder["id"]


def drive_download_to_bytes(service, file_id: str) -> bytes:
    """指定ファイルを bytes でダウンロード"""
    request = service.files().get_media(fileId=file_id)
    buf = io.BytesIO()
    downloader = MediaIoBaseDownload(buf, request)
    done = False
    while not done:
        status, done = downloader.next_chunk()
    buf.seek(0)
    return buf.read()


def drive_upload_new(service, local_path: str, name: str, parent_id: str, mime: Optional[str] = None) -> str:
    meta = {"name": name, "parents": [parent_id]}
    media = MediaFileUpload(local_path, mimetype=mime, resumable=True)
    f = service.files().create(body=meta, media_body=media, fields="id").execute()
    return f["id"]


def drive_update_file(service, file_id: str, local_path: str, mime: Optional[str] = None) -> None:
    media = MediaFileUpload(local_path, mimetype=mime, resumable=True)
    service.files().update(fileId=file_id, media_body=media).execute()


# -----------------------------
# 画像 EXIF 日付取得
# -----------------------------

def extract_exif_datetime(file_storage) -> Optional[str]:
    """EXIF DateTimeOriginal を優先取得（画像のみ）。ISO 日付(YYYY-MM-DD)で返す。"""
    try:
        file_storage.stream.seek(0)
        img = Image.open(file_storage.stream)
        exif = img._getexif() or {}
        tag_map = {ExifTags.TAGS.get(k, k): v for k, v in (exif or {}).items()}
        dt_raw = tag_map.get("DateTimeOriginal") or tag_map.get("DateTime")
        if dt_raw:
            # 例: "2024:05:12 14:31:00" → "2024-05-12"
            dt = datetime.strptime(dt_raw, "%Y:%m:%d %H:%M:%S")
            return dt.strftime("%Y-%m-%d")
    except Exception:
        pass
    finally:
        try:
            file_storage.stream.seek(0)
        except Exception:
            pass
    return None


def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def normalize_contact(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    tel = re.sub(r"[^0-9-]", "", value)
    if len(tel) >= 9:
        return f"TEL:{tel}"
    if re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", value):
        return f"MAIL:{value}"
    return f"LINE:{value}"


def line_notify(message: str):
    if not LINE_NOTIFY_TOKEN:
        return
    try:
        requests.post(
            "https://notify-api.line.me/api/notify",
            headers={"Authorization": f"Bearer {LINE_NOTIFY_TOKEN}"},
            data={"message": message},
            timeout=10,
        )
    except Exception:
        pass

# -----------------------------
# Flask ルーティング
# -----------------------------

@app.route("/")
def index():
    if not DRIVE_ROOT_FOLDER_ID:
        flash("環境変数 DRIVE_ROOT_FOLDER_ID が未設定です。", "error")
    return render_template("index.html")


@app.route("/confirm", methods=["POST"])
def confirm():
    # 必須: 地図の位置、観察日（EXIF 代用可）、投稿者名
    lat = (request.form.get("lat") or "").strip()
    lng = (request.form.get("lng") or "").strip()

    species = (request.form.get("species") or "").strip()
    count = (request.form.get("count") or "").strip()
    obs_date = (request.form.get("obs_date") or "").strip()  # YYYY-MM-DD
    memo = (request.form.get("memo") or "").strip()
    observer = (request.form.get("observer") or "").strip()
    contact = normalize_contact(request.form.get("contact"))

    files = request.files.getlist("media")  # 複数可

    # EXIF から観察日補完（画像ファイルが 1 つでも持っていれば）
    if not obs_date:
        for fs in files:
            exif_date = extract_exif_datetime(fs)
            if exif_date:
                obs_date = exif_date
                break

    errors = []
    if not lat or not lng:
        errors.append("地図で位置を選んでください。")
    if not observer:
        errors.append("投稿者の名前は必須です。")
    if not obs_date:
        errors.append("観察年月日を入力するか、EXIF 付き画像を添付してください。")

    if errors:
        for e in errors:
            flash(e, "error")
        return redirect(url_for("index"))

    # ファイルは一時保存（/tmp）→ submit で Drive へアップロード
    tmp_saved = []
    for fs in files:
        if not fs or fs.filename == "":
            continue
        if not allowed_file(fs.filename):
            continue
        filename = secure_filename(fs.filename)
        stamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
        out_path = Path("/tmp") / f"{stamp}_{filename}"
        fs.save(out_path)
        tmp_saved.append(str(out_path))

    session["form"] = {
        "lat": lat, "lng": lng, "species": species, "count": count,
        "obs_date": obs_date, "memo": memo, "observer": observer,
        "contact": contact,
    }
    session["tmp_files"] = tmp_saved

    return render_template("confirm.html", form=session["form"], tmp_files=[Path(p).name for p in tmp_saved])


@app.route("/submit", methods=["POST"])
def submit():
    form = session.get("form")
    tmp_files = session.get("tmp_files", [])
    if not form:
        flash("セッションが切れました。はじめからやり直してください。", "error")
        return redirect(url_for("index"))

    if not DRIVE_ROOT_FOLDER_ID:
        flash("DRIVE_ROOT_FOLDER_ID が未設定です。", "error")
        return redirect(url_for("index"))

    service = get_drive_service()

    # 1) メディア: root/media/YYYYMMDD へ配置
    date_folder_name = datetime.now().strftime("%Y%m%d")
    media_root_id = drive_ensure_folder(service, "media", DRIVE_ROOT_FOLDER_ID)
    day_folder_id = drive_ensure_folder(service, date_folder_name, media_root_id)

    final_ids = []
    final_paths = []  # CSV の media_paths 用（見やすさのため media/YYYYMMDD/filename）

    for p in tmp_files:
        pth = Path(p)
        if not pth.exists():
            continue
        # ユーザファイル名を維持
        name = pth.name.split("_", 1)[-1] if "_" in pth.name else pth.name
        file_id = drive_upload_new(service, str(pth), name, day_folder_id, mime=None)
        final_ids.append(file_id)
        final_paths.append(f"media/{date_folder_name}/{name}")
        try:
            pth.unlink()  # tmp 削除
        except Exception:
            pass

    # 2) CSV: root/observations.csv をダウンロード→追記→更新（または新規作成）
    csv_name = "observations.csv"
    csv_id = drive_find_file(service, csv_name, DRIVE_ROOT_FOLDER_ID)

    # ヘッダ
    header = [
        "timestamp_iso", "lat", "lng", "species", "count", "obs_date",
        "memo", "observer", "contact", "media_paths"
    ]

    tmp_csv_local = "/tmp/observations.csv"
    rows = []
    if csv_id:
        # 既存 CSV を download
        content = drive_download_to_bytes(service, csv_id)
        with open(tmp_csv_local, "wb") as f:
            f.write(content)
        # 追記モード
        # 既存が空やヘッダ欠落の可能性もあるため安全に扱う
        need_header = False
        if os.path.getsize(tmp_csv_local) == 0:
            need_header = True
        with open(tmp_csv_local, "a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            if need_header:
                writer.writerow(header)
            writer.writerow([
                datetime.now().isoformat(timespec="seconds"),
                form["lat"], form["lng"], form.get("species", ""), form.get("count", ""),
                form["obs_date"], form.get("memo", ""), form["observer"], form.get("contact", ""),
                ";".join(final_paths)
            ])
        # 更新アップロード
        drive_update_file(service, csv_id, tmp_csv_local, mime="text/csv")
    else:
        # 新規作成
        with open(tmp_csv_local, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(header)
            writer.writerow([
                datetime.now().isoformat(timespec="seconds"),
                form["lat"], form["lng"], form.get("species", ""), form.get("count", ""),
                form["obs_date"], form.get("memo", ""), form["observer"], form.get("contact", ""),
                ";".join(final_paths)
            ])
        drive_upload_new(service, tmp_csv_local, csv_name, DRIVE_ROOT_FOLDER_ID, mime="text/csv")

    # 3) LINE 通知（任意）
    msg = (
        "\n".join([
            "【新規・野鳥観察投稿】(清瀬/Drive)",
            f"種名: {form.get('species') or '（未入力）'}",
            f"個体数: {form.get('count') or '（未入力）'}",
            f"観察日: {form['obs_date']}",
            f"位置: lat {form['lat']}, lng {form['lng']}",
            f"投稿者: {form['observer']}",
            f"連絡先: {form.get('contact') or '（未入力）'}",
        ])
    )
    line_notify(msg)

    # セッションクリア
    session.pop("form", None)
    session.pop("tmp_files", None)

    return redirect(url_for("thanks"))


@app.route("/thanks")
def thanks():
    return render_template("thanks.html")


# ヘルスチェック
@app.route("/health")
def health():
    return {"status": "ok"}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 10000)), debug=True)
