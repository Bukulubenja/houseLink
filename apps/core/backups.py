"""Nightly database backups: pg_dump (custom format, compressed) to a private S3-compatible
bucket, keeping BACKUP_RETENTION_DAYS of history.

Restore (from a machine with psql 18 and the bucket credentials):
    aws s3 cp s3://<bucket>/postgres/<file>.dump . --endpoint-url <endpoint>
    pg_restore --clean --if-exists --no-owner -d "<DATABASE_URL>" <file>.dump
"""

import logging
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import boto3
from django.conf import settings
from django.db import connections
from django.utils import timezone

logger = logging.getLogger(__name__)
PREFIX = "postgres/"
DUMP_TIMEOUT_SECONDS = 30 * 60


class BackupError(Exception):
    pass


@dataclass(frozen=True)
class BackupResult:
    key: str
    size_bytes: int
    pruned: int


def is_configured() -> bool:
    return bool(settings.BACKUP_S3_BUCKET and settings.BACKUP_S3_ENDPOINT)


def _client():
    return boto3.client(
        "s3",
        endpoint_url=settings.BACKUP_S3_ENDPOINT,
        region_name=settings.BACKUP_S3_REGION or None,
        aws_access_key_id=settings.BACKUP_S3_ACCESS_KEY_ID,
        aws_secret_access_key=settings.BACKUP_S3_SECRET_ACCESS_KEY,
    )


def _pg_env() -> dict[str, str]:
    """Connection details go in libpq environment variables, never on the command line
    (argv is visible to other processes) and never in logs."""
    db = connections["default"].settings_dict
    if not db["ENGINE"].endswith("postgresql"):
        raise BackupError("Backups need PostgreSQL.")
    return {
        **os.environ,
        "PGHOST": str(db.get("HOST") or ""),
        "PGPORT": str(db.get("PORT") or "5432"),
        "PGUSER": str(db.get("USER") or ""),
        "PGPASSWORD": str(db.get("PASSWORD") or ""),
        "PGDATABASE": str(db.get("NAME") or ""),
    }


def _dump(path: Path) -> None:
    env = _pg_env()  # checks the database is PostgreSQL first
    pg_dump = shutil.which("pg_dump")
    if pg_dump is None:
        raise BackupError("pg_dump is not installed in this image.")
    result = subprocess.run(  # noqa: S603
        [pg_dump, "--format=custom", "--compress=9", "--no-owner", f"--file={path}"],
        env=env,
        capture_output=True,
        text=True,
        timeout=DUMP_TIMEOUT_SECONDS,
        check=False,
    )
    if result.returncode != 0:
        raise BackupError(f"pg_dump failed ({result.returncode}): {result.stderr.strip()[:500]}")


def prune(client: object, *, now: object | None = None) -> int:
    cutoff = (now or timezone.now()) - timedelta(days=settings.BACKUP_RETENTION_DAYS)
    old = []
    for page in client.get_paginator("list_objects_v2").paginate(
        Bucket=settings.BACKUP_S3_BUCKET, Prefix=PREFIX
    ):
        old += [{"Key": o["Key"]} for o in page.get("Contents", []) if o["LastModified"] < cutoff]
    for start in range(0, len(old), 1000):
        client.delete_objects(
            Bucket=settings.BACKUP_S3_BUCKET, Delete={"Objects": old[start : start + 1000]}
        )
    return len(old)


def run_backup() -> BackupResult:
    if not is_configured():
        raise BackupError("Backup bucket is not configured (BACKUP_S3_*).")
    stamp = timezone.localtime().strftime("%Y-%m-%d_%H%M%S")
    key = f"{PREFIX}{stamp[:7].replace('-', '/')}/houselink_{stamp}.dump"
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "backup.dump"
        _dump(path)
        size = path.stat().st_size
        if size == 0:
            raise BackupError("pg_dump produced an empty file.")
        client = _client()
        client.upload_file(str(path), settings.BACKUP_S3_BUCKET, key)
    pruned = prune(client)
    logger.info("Database backup %s uploaded (%s bytes); pruned %s old", key, size, pruned)
    return BackupResult(key=key, size_bytes=size, pruned=pruned)
