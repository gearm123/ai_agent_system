"""Weekly database backup kept off the host: pg_dump to S3-compatible storage, such as Cloudflare R2 or Backblaze B2.

Off unless all four BACKUP_S3_* variables are set. Restore with pg_restore.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import tempfile
from datetime import timezone
from typing import Protocol
from urllib.parse import urlparse

from sqlalchemy import select, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels.adapters import send_email
from app.config import Settings
from app.db.models import Job, User, utcnow
from app.queue.jobs import BACKUP_DATABASE, enqueue
from app.queue.schedules import next_cron
from app.staff.access import PLATFORM_ROLE

logger = logging.getLogger(__name__)

CRON = "0 3 * * 0"  # Sunday 03:00
ZONE = "Asia/Jerusalem"
KEEP = 8
PREFIX = "backups/bot-system-"
DUMP_TIMEOUT = 1800
SCHEDULE_ROW = "backup-schedule"


class BackupError(RuntimeError):
    """The message is safe to log and to email."""


class Uploader(Protocol):
    def upload(self, key: str, path: str) -> None: ...
    def keys(self, prefix: str) -> list[str]: ...
    def delete(self, key: str) -> None: ...


class S3Uploader:
    def __init__(self, settings: Settings) -> None:
        import boto3
        from botocore.config import Config

        endpoint = settings.backup_s3_endpoint.strip()
        if "://" not in endpoint:
            endpoint = f"https://{endpoint}"
        self.bucket = settings.backup_s3_bucket.strip()
        self.client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            region_name=_region(endpoint),
            aws_access_key_id=settings.backup_s3_key_id.strip(),
            aws_secret_access_key=settings.backup_s3_secret.strip(),
            # B2 and R2 do not accept the newer default checksums.
            config=Config(request_checksum_calculation="when_required", response_checksum_validation="when_required"),
        )

    def upload(self, key: str, path: str) -> None:
        self.client.upload_file(path, self.bucket, key)

    def keys(self, prefix: str) -> list[str]:
        pages = self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix)
        return [item["Key"] for page in pages for item in page.get("Contents", [])]

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)


def _region(endpoint: str) -> str:
    """B2 signs with the region in its host name (s3.<region>.backblazeb2.com); R2 takes "auto"."""
    host = (urlparse(endpoint).hostname or "").split(".")
    return host[1] if len(host) > 3 and host[0] == "s3" and host[-2] == "backblazeb2" else "auto"


def backup_enabled(settings: Settings) -> bool:
    return all(
        value.strip()
        for value in (settings.backup_s3_endpoint, settings.backup_s3_bucket, settings.backup_s3_key_id, settings.backup_s3_secret)
    )


def dump_database(settings: Settings, path: str) -> None:
    """pg_dump in the compressed custom format. The connection goes in the environment, not the command line."""
    url = make_url(settings.sqlalchemy_url)
    if not url.drivername.startswith("postgresql"):
        raise BackupError("DATABASE_URL is not a Postgres database.")
    # A socket URL, as for Cloud SQL, has no host part: postgresql://user:pass@/db?host=/cloudsql/...
    values = {
        "PGHOST": _query(url, "host") or url.host, "PGPORT": _query(url, "port") or url.port, "PGUSER": url.username, "PGPASSWORD": url.password,
        "PGDATABASE": url.database, "PGSSLMODE": _query(url, "sslmode"),
    }
    env = {**os.environ, **{key: str(value) for key, value in values.items() if value}}
    command = ["pg_dump", "--format=custom", "--compress=9", "--no-password", f"--file={path}"]
    try:
        done = subprocess.run(command, env=env, capture_output=True, timeout=DUMP_TIMEOUT)
    except FileNotFoundError:
        raise BackupError("pg_dump is not installed.") from None
    except subprocess.TimeoutExpired:
        raise BackupError("pg_dump took too long.") from None
    if done.returncode != 0:
        detail = " ".join(done.stderr.decode("utf-8", errors="replace").split())[:300]
        raise BackupError(_redact(f"pg_dump failed: {detail}", settings, url.password))


def _query(url, name: str) -> str | None:
    value = url.query.get(name)
    return value[0] if isinstance(value, tuple) else value


def _redact(text: str, settings: Settings, password: object = None) -> str:
    for secret in (str(password or ""), settings.backup_s3_secret.strip(), settings.backup_s3_key_id.strip()):
        if secret:
            text = text.replace(secret, "<secret>")
    return text


def _store(settings: Settings, uploader: Uploader | None, dump) -> str:
    uploader = uploader or S3Uploader(settings)
    key = f"{PREFIX}{utcnow().astimezone(timezone.utc):%Y%m%d-%H%M%S}.dump"
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "database.dump")
        dump(settings, path)
        uploader.upload(key, path)
    # The names carry the time, so name order is age order.
    stored = sorted(name for name in uploader.keys(PREFIX) if name.endswith(".dump"))
    for old in stored[:-KEEP]:
        uploader.delete(old)
    return key


async def run_backup(session: AsyncSession, settings: Settings, *, uploader: Uploader | None = None, dump=dump_database) -> bool:
    """One backup now. A failure is logged and mailed to the platform admins, never raised."""
    if not backup_enabled(settings):
        return False
    try:
        key = await asyncio.to_thread(_store, settings, uploader, dump)
    except Exception as error:
        # Other errors can quote the request or the connection, so only their type is kept.
        reason = str(error) if isinstance(error, BackupError) else f"{type(error).__name__} while storing the backup."
        logger.error("Database backup failed: %s", reason)
        await _notify(session, settings, reason)
        return False
    logger.info("Database backup stored key=%s", key)
    return True


async def _notify(session: AsyncSession, settings: Settings, reason: str) -> None:
    if not settings.smtp_configured:
        logger.warning("No platform SMTP, so the backup failure was not emailed.")
        return
    addresses = {item.strip().lower() for item in settings.platform_admin_emails.split(",") if item.strip()}
    try:
        found = await session.execute(select(User.email).where(User.role == PLATFORM_ROLE, User.active.is_(True)))
        addresses |= {email.strip().lower() for email in found.scalars() if email and email.strip()}
    except Exception as error:  # the database may be what is failing
        logger.warning("Could not read the platform admins: %s", type(error).__name__)
    body = f"The weekly database backup failed.\n\n{reason}\n\nCheck the worker logs."
    for address in sorted(addresses):
        try:
            await send_email(settings, address, body, {"subject": "Database backup failed"})
        except Exception as error:
            logger.warning("Backup failure email was not sent: %s", type(error).__name__)


async def enqueue_due_backup(session: AsyncSession, settings: Settings) -> None:
    """Queue the weekly backup when it is due. One row remembers the next time; backups belong to no company."""
    if not backup_enabled(settings):
        return
    now = utcnow()
    row = await session.get(Job, SCHEDULE_ROW)
    if row is None:
        session.add(Job(id=SCHEDULE_ROW, kind="backup_schedule", status="done", payload={}, run_after=next_cron(CRON, ZONE, now)))
        await session.commit()
        return
    due = row.run_after if row.run_after.tzinfo else row.run_after.replace(tzinfo=timezone.utc)
    if due > now:
        return
    claimed = await session.execute(
        update(Job).where(Job.id == SCHEDULE_ROW, Job.run_after == row.run_after).values(run_after=next_cron(CRON, ZONE, now))
    )
    if claimed.rowcount == 1:
        await enqueue(session, BACKUP_DATABASE, {}, max_attempts=1, commit=False)
    await session.commit()
