"""Build a full app backup archive and upload it to Backblaze B2 (S3-compatible)."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings

BACKUP_PREFIX = "sama-acc/sama-acc-backup-"
BEIRUT = ZoneInfo("Asia/Beirut")


class BackupError(Exception):
    pass


def _beirut_now() -> datetime:
    return datetime.now(BEIRUT)


def is_sunday_in_beirut(when: datetime | None = None) -> bool:
    when = when or _beirut_now()
    if when.tzinfo is None:
        when = when.replace(tzinfo=BEIRUT)
    else:
        when = when.astimezone(BEIRUT)
    return when.weekday() == 6  # Monday=0 … Sunday=6


def _require_env(name: str) -> str:
    value = (os.environ.get(name) or "").strip()
    if not value:
        raise BackupError(f"Missing required environment variable: {name}")
    return value


def dump_database(dest_dir: Path) -> Path:
    """Write a database dump into dest_dir; return the dump file path."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    engine = settings.DATABASES["default"]["ENGINE"]

    if "postgresql" in engine:
        out = dest_dir / "database.sql"
        env = os.environ.copy()
        password = settings.DATABASES["default"].get("PASSWORD") or ""
        if password:
            env["PGPASSWORD"] = password
        cmd = [
            "pg_dump",
            "--host",
            str(settings.DATABASES["default"].get("HOST") or ""),
            "--port",
            str(settings.DATABASES["default"].get("PORT") or "5432"),
            "--username",
            str(settings.DATABASES["default"].get("USER") or ""),
            "--dbname",
            str(settings.DATABASES["default"].get("NAME") or ""),
            "--no-owner",
            "--no-acl",
            "--file",
            str(out),
        ]
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
        if proc.returncode != 0:
            raise BackupError(f"pg_dump failed: {proc.stderr or proc.stdout}")
        return out

    if "sqlite" in engine:
        db_name = settings.DATABASES["default"]["NAME"]
        src = Path(db_name)
        if not src.exists():
            raise BackupError(f"SQLite database not found: {src}")
        out = dest_dir / "db.sqlite3"
        shutil.copy2(src, out)
        return out

    raise BackupError(f"Unsupported database engine for backup: {engine}")


def build_backup_zip(zip_path: Path) -> Path:
    """Create a zip with DB dump, media/, and a small manifest."""
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = Path(tempfile.mkdtemp(prefix="sama-backup-"))
    try:
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        dump_database(data_dir)

        media_root = Path(settings.MEDIA_ROOT)
        if media_root.exists():
            # Avoid copying broken symlinks / special files that break cleanup on PA.
            shutil.copytree(
                media_root,
                data_dir / "media",
                dirs_exist_ok=True,
                ignore_dangling_symlinks=True,
            )
        else:
            (data_dir / "media").mkdir(exist_ok=True)

        now = _beirut_now()
        manifest = data_dir / "MANIFEST.txt"
        manifest.write_text(
            "\n".join(
                [
                    "Sama Accounting backup",
                    f"Created (Asia/Beirut): {now.isoformat()}",
                    f"BASE_DIR: {settings.BASE_DIR}",
                    f"DB engine: {settings.DATABASES['default']['ENGINE']}",
                    f"DB name: {settings.DATABASES['default'].get('NAME')}",
                    f"MEDIA_ROOT: {media_root}",
                    "",
                ]
            ),
            encoding="utf-8",
        )

        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for path in data_dir.rglob("*"):
                if path.is_file():
                    zf.write(path, arcname=str(path.relative_to(data_dir)))
    finally:
        shutil.rmtree(tmp_path, ignore_errors=True)
    return zip_path


def _b2_client():
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:
        raise BackupError("boto3 is required for B2 uploads. Run: pip install boto3") from exc

    key_id = _require_env("B2_KEY_ID")
    app_key = _require_env("B2_APPLICATION_KEY")
    endpoint = _require_env("B2_ENDPOINT")  # e.g. https://s3.us-west-004.backblazeb2.com
    region = (os.environ.get("B2_REGION") or "").strip() or endpoint.rstrip("/").split(".")[-3]

    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=key_id,
        aws_secret_access_key=app_key,
        region_name=region,
        config=Config(signature_version="s3v4"),
    )


def upload_and_prune(local_zip: Path, *, object_key: str | None = None) -> str:
    """
    Upload zip to B2 under BACKUP_PREFIX, then delete older sama-acc-backup-* objects.
    Returns the uploaded object key.
    """
    bucket = _require_env("B2_BUCKET_NAME")
    client = _b2_client()
    now = _beirut_now()
    key = object_key or f"{BACKUP_PREFIX}{now.strftime('%Y%m%d-%H%M%S')}-Beirut.zip"

    extra = {}
    prefix = (os.environ.get("B2_KEY_PREFIX") or "").strip().strip("/")
    if prefix and not key.startswith(prefix + "/"):
        # Allow optional namespace prefix; default key already includes sama-acc/
        pass

    client.upload_file(str(local_zip), bucket, key)

    # Keep only the file we just uploaded (delete previous weekly backups).
    paginator = client.get_paginator("list_objects_v2")
    to_delete = []
    for page in paginator.paginate(Bucket=bucket, Prefix=BACKUP_PREFIX):
        for obj in page.get("Contents") or []:
            other_key = obj["Key"]
            if other_key != key:
                to_delete.append({"Key": other_key})

    # Batch delete in chunks of 1000 (S3 limit).
    for i in range(0, len(to_delete), 1000):
        chunk = to_delete[i : i + 1000]
        client.delete_objects(Bucket=bucket, Delete={"Objects": chunk, "Quiet": True})

    return key


def run_backup(*, force: bool = False, keep_local: Path | None = None) -> dict:
    """
    Create and upload a full backup. Skips unless Sunday in Asia/Beirut (unless force=True).
    """
    now = _beirut_now()
    if not force and not is_sunday_in_beirut(now):
        return {
            "skipped": True,
            "reason": f"Not Sunday in Asia/Beirut (now={now.isoformat()})",
        }

    with tempfile.TemporaryDirectory(prefix="sama-backup-zip-") as tmp:
        tmp_path = Path(tmp)
        zip_name = f"sama-acc-backup-{now.strftime('%Y%m%d-%H%M%S')}-Beirut.zip"
        zip_path = tmp_path / zip_name
        build_backup_zip(zip_path)
        size = zip_path.stat().st_size
        key = upload_and_prune(zip_path)
        if keep_local:
            keep_local.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(zip_path, keep_local)

    return {
        "skipped": False,
        "object_key": key,
        "bytes": size,
        "created_beirut": now.isoformat(),
    }
