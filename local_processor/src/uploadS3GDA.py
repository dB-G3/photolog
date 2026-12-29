import os
import boto3
from pathlib import Path
from datetime import datetime
from dotenv import load_dotenv
import argparse
import sys
import hashlib
import util

from botocore.exceptions import ClientError

from botocore.config import Config

from boto3.s3.transfer import TransferConfig
# 大容量ファイルのため、マルチパートアップロードを可能にする
transfer_config = TransferConfig(
    multipart_threshold=64 * 1024 * 1024,  # 64 MiB超でマルチパート
    multipart_chunksize=32 * 1024 * 1024,  # 1パート32 MiB
    max_concurrency=2,                     # メモリ使用を抑える
)

# .envから環境変数を読み込む（infra/.env またはプロジェクトルートの.env）
load_dotenv()

# 設定（環境変数が空の場合はデフォルト値を使用）
BUCKET_NAME_BASE = 'photolog-prod-s3-original-'
STORAGE_CLASS = 'DEEP_ARCHIVE'
ENV = "prod"

if ENV == "dev":
    ZIP_DIR = Path("../test-data/output/zip")  # ZIPファイルが格納されているディレクトリ
elif ENV == "prod":
    ZIP_DIR = Path("../real-data/output/zip")  # ZIPファイルが格納されているディレクトリ
else:
    print("環境変数 ENV は prod か dev を指定してください")
    sys.exit(1)

def calculate_sha256(file_path):
    digest = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def verify_and_upload(user_id):
    BUCKET_NAME = BUCKET_NAME_BASE + user_id

    # リトライ設定：標準的な指数バックオフを有効化
    config = Config(
        connect_timeout=60,  # 接続タイムアウト（秒）
        read_timeout=300,    # 読み取りタイムアウト（秒）
        retries = {
            'max_attempts': 1000, # 最大1000回リトライ
            'mode': 'standard' # 指数バックオフ
        }
    )
    s3_client = boto3.client('s3', config=config)

    if not ZIP_DIR.exists():
        print(f"Error: ディレクトリが見つかりません -> {ZIP_DIR}")
        return

    zip_files = list(ZIP_DIR.glob("*.zip"))
    if not zip_files:
        print(f"ディレクトリ{ZIP_DIR}にZIPファイルが見つかりません")
        return

    print(f"アップロード開始　{len(zip_files)} files...")

    num_processed_files = 0
    for zip_path in zip_files:
        file_name = zip_path.name
        s3_key = file_name

        local_sha256 = calculate_sha256(zip_path)
        local_size = zip_path.stat().st_size
        print(f"[{file_name}] Local SHA256: {local_sha256}")
        print(f"size:[{local_size}]")

        # print(f"[{file_name}] Local SHA256: {local_sha256}")

        # S3上の既存チェック
        try:
            existing = s3_client.head_object(Bucket=BUCKET_NAME, Key=s3_key, ChecksumMode="ENABLED")
        except ClientError as e:
            if e.response["Error"]["Code"] not in ("404", "NoSuchKey", "NotFound"):
                raise
            existing = None

        if existing is not None:
            saved_sha256 = existing.get("Metadata", {}).get("source-sha256")
            if (
                existing["ContentLength"] == local_size
                and saved_sha256 == local_sha256
                and existing.get("ChecksumSHA256")
            ):
                print(f"確認済みのためスキップ: {s3_key}")
            else:
                msg = f"既存キーあり・同一性を確認できないためスキップ: {s3_key}"
                print(msg)
                util.output_error_log(ZIP_DIR, msg)
                raise RuntimeError(msg)
            continue

        try:
            # 2. アップロード (マルチパートアップロードを許可)
            s3_client.upload_file(
                str(zip_path),
                BUCKET_NAME,
                s3_key,
                ExtraArgs={
                    "ChecksumAlgorithm": "SHA256",
                    "StorageClass": STORAGE_CLASS,
                    "Metadata": {
                        "Project": "photolog",
                        "Owner": "yasu",
                        "UploadDate": datetime.now().isoformat(),
                        "source-sha256": local_sha256,
                        "Environment": "prod",
                    },
                },
                Config=transfer_config,
            )
            # 3. アップロード後の確認
            uploaded = s3_client.head_object(
                Bucket=BUCKET_NAME,
                Key=s3_key,
                ChecksumMode="ENABLED",
            )
            if (
                uploaded["ContentLength"] != local_size
                or uploaded.get("Metadata", {}).get("source-sha256") != local_sha256
                or not uploaded.get("ChecksumSHA256")
            ):
                msg = f"S3アップロード後の確認に失敗: {s3_key}"
                util.output_error_log(ZIP_DIR, msg)
                raise RuntimeError(msg)
            
        except Exception as e:
            msg = f"アップロードもしくは照合失敗: {str(e)}"
            print(f"[{file_name}] {msg}")
            util.output_error_log(ZIP_DIR, msg)
            raise RuntimeError(msg)

        num_processed_files = num_processed_files + 1
        print(f"処理済み = {num_processed_files}")

def main():
    parser = argparse.ArgumentParser(description='Photolog Local Processor')
    parser.add_argument('--user', type=str, required=True, help='実行するユーザー名 (yasu, megu など)')
    args = parser.parse_args()
    user_id = args.user

    verify_and_upload(user_id)

if __name__ == "__main__":
    start_time = datetime.now()
    print(f"Upload process started at: {start_time}")
    
    main()
    
    end_time = datetime.now()
    print(f"Finished at: {end_time} (Duration: {end_time - start_time})")