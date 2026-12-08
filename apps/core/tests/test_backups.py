from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from apps.core import backups, tasks

BUCKET = override_settings(
    BACKUP_S3_BUCKET="backups",
    BACKUP_S3_ENDPOINT="https://s3.example",
    BACKUP_S3_ACCESS_KEY_ID="id",
    BACKUP_S3_SECRET_ACCESS_KEY="secret",
    BACKUP_RETENTION_DAYS=30,
)
NOW = datetime(2026, 12, 8, 2, 30, tzinfo=UTC)


class FakeS3:
    def __init__(self, objects: list[dict] | None = None) -> None:
        self.objects = objects or []
        self.uploaded: list[tuple[str, str, int]] = []
        self.deleted: list[str] = []

    def upload_file(self, path: str, bucket: str, key: str) -> None:
        self.uploaded.append((bucket, key, Path(path).stat().st_size))

    def get_paginator(self, name: str) -> SimpleNamespace:
        return SimpleNamespace(paginate=lambda **kw: [{"Contents": self.objects}])

    def delete_objects(self, Bucket: str, Delete: dict) -> None:
        self.deleted += [o["Key"] for o in Delete["Objects"]]


@pytest.fixture
def postgres(monkeypatch):
    """Pretend the default database is PostgreSQL and capture the pg_dump call."""
    calls = {}
    db = {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": "db.internal",
        "PORT": "5432",
        "USER": "app",
        "PASSWORD": "pw-secret",
        "NAME": "houselink",
    }
    monkeypatch.setattr(backups, "connections", {"default": SimpleNamespace(settings_dict=db)})

    def fake_run(argv, env, **kwargs):
        calls["argv"], calls["env"] = argv, env
        Path(next(a for a in argv if a.startswith("--file=")).split("=", 1)[1]).write_bytes(
            b"x" * 10
        )
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(backups.subprocess, "run", fake_run)
    monkeypatch.setattr(backups.shutil, "which", lambda name: f"/usr/bin/{name}")
    return calls


@BUCKET
def test_backup_dumps_uploads_and_keeps_password_off_the_command_line(postgres, monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(backups, "_client", lambda: s3)
    result = backups.run_backup()
    assert result.key.startswith("postgres/") and result.key.endswith(".dump")
    assert s3.uploaded == [("backups", result.key, 10)]
    assert "pw-secret" not in " ".join(postgres["argv"])
    assert postgres["env"]["PGPASSWORD"] == "pw-secret"
    assert "--format=custom" in postgres["argv"]


@BUCKET
def test_prune_removes_only_backups_older_than_retention():
    s3 = FakeS3(
        [
            {"Key": "postgres/old.dump", "LastModified": NOW - timedelta(days=31)},
            {"Key": "postgres/recent.dump", "LastModified": NOW - timedelta(days=29)},
        ]
    )
    assert backups.prune(s3, now=NOW) == 1
    assert s3.deleted == ["postgres/old.dump"]


@BUCKET
def test_failed_dump_raises_and_uploads_nothing(postgres, monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(backups, "_client", lambda: s3)
    monkeypatch.setattr(
        backups.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stderr="connection refused"),
    )
    with pytest.raises(backups.BackupError, match="connection refused"):
        backups.run_backup()
    assert s3.uploaded == []


@BUCKET
def test_empty_dump_is_an_error(postgres, monkeypatch):
    monkeypatch.setattr(backups, "_client", FakeS3)

    def empty(argv, env, **kwargs):
        Path(next(a for a in argv if a.startswith("--file=")).split("=", 1)[1]).write_bytes(b"")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(backups.subprocess, "run", empty)
    with pytest.raises(backups.BackupError, match="empty"):
        backups.run_backup()


def test_task_skips_without_a_bucket(settings):
    settings.BACKUP_S3_BUCKET = ""
    assert tasks.backup_database() == "skipped"


@BUCKET
def test_task_returns_the_uploaded_key(postgres, monkeypatch):
    monkeypatch.setattr(backups, "_client", FakeS3)
    assert tasks.backup_database().startswith("postgres/")


def test_command_reports_a_missing_bucket(settings):
    settings.BACKUP_S3_BUCKET = ""
    with pytest.raises(CommandError, match="not configured"):
        call_command("backup_database")


@BUCKET
def test_command_runs_a_backup(postgres, monkeypatch, capsys):
    monkeypatch.setattr(backups, "_client", FakeS3)
    call_command("backup_database")
    assert "Uploaded postgres/" in capsys.readouterr().out


def test_backup_is_scheduled_nightly(settings):
    entry = settings.CELERY_BEAT_SCHEDULE["backup-database"]
    assert entry["task"] == "apps.core.tasks.backup_database"


@BUCKET
def test_backups_refuse_a_non_postgres_database(monkeypatch):
    db = {"ENGINE": "django.db.backends.sqlite3"}
    monkeypatch.setattr(backups, "connections", {"default": SimpleNamespace(settings_dict=db)})
    with pytest.raises(backups.BackupError, match="PostgreSQL"):
        backups.run_backup()


@BUCKET
def test_missing_pg_dump_is_reported(postgres, monkeypatch):
    monkeypatch.setattr(backups.shutil, "which", lambda name: None)
    with pytest.raises(backups.BackupError, match="not installed"):
        backups.run_backup()
