"""The weekly backup with a fake uploader: retention, the off switch, the failure notice and the schedule."""

from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.core import backup
from app.db.models import Job, User, utcnow
from tests.conftest import make_settings

S3 = {
    "backup_s3_endpoint": "https://s3.us-west-004.backblazeb2.com", "backup_s3_bucket": "b",
    "backup_s3_key_id": "key-id-123", "backup_s3_secret": "very-secret",
}


class FakeUploader:
    def __init__(self, existing: int = 0, broken: bool = False) -> None:
        self.objects = [f"{backup.PREFIX}202001{day:02d}-030000.dump" for day in range(1, existing + 1)]
        self.broken = broken

    def upload(self, key, path):
        if self.broken:
            raise OSError("denied for very-secret")
        self.objects.append(key)

    def keys(self, prefix):
        return [key for key in self.objects if key.startswith(prefix)]

    def delete(self, key):
        self.objects.remove(key)


def _dump(_settings, path):
    with open(path, "wb") as file:
        file.write(b"dump")


@pytest.fixture
def mail(monkeypatch) -> list:
    sent: list = []

    async def send(_settings, to, body, data):
        sent.append((to, data["subject"], body))

    monkeypatch.setattr(backup, "send_email", send)
    return sent


@pytest.mark.asyncio
async def test_retention_keeps_the_newest_eight(session, mail):
    uploader = FakeUploader(existing=10)
    assert await backup.run_backup(session, make_settings(**S3), uploader=uploader, dump=_dump)
    assert len(uploader.objects) == 8 and mail == []
    assert min(uploader.objects).endswith("20200104-030000.dump") and not max(uploader.objects).startswith(f"{backup.PREFIX}2020")


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", list(S3))
async def test_disabled_unless_every_variable_is_set(session, mail, missing):
    settings = make_settings(**{**S3, missing: ""})
    uploader = FakeUploader()
    assert not await backup.run_backup(session, settings, uploader=uploader, dump=_dump)
    await backup.enqueue_due_backup(session, settings)
    assert uploader.objects == [] and mail == [] and (await session.execute(select(Job))).first() is None


@pytest.mark.asyncio
async def test_a_failure_mails_the_platform_admins_without_secrets(session, mail, caplog):
    session.add(User(id="p1", customer_id=None, name="p", role="platform_admin", email="boss@example.com", active=True, allowed_agents=[]))
    await session.commit()
    settings = make_settings(**S3, smtp_host="smtp.example.com", smtp_from="bot@example.com")
    uploader = FakeUploader(existing=10, broken=True)
    assert not await backup.run_backup(session, settings, uploader=uploader, dump=_dump)
    assert [item[:2] for item in mail] == [("boss@example.com", "Database backup failed")]
    assert "very-secret" not in mail[0][2] + caplog.text and len(uploader.objects) == 10


@pytest.mark.asyncio
async def test_the_weekly_job_is_queued_when_due(session):
    settings = make_settings(**S3)
    await backup.enqueue_due_backup(session, settings)
    row = await session.get(Job, backup.SCHEDULE_ROW)
    first = row.run_after.replace(tzinfo=row.run_after.tzinfo or ZoneInfo("UTC")).astimezone(ZoneInfo(backup.ZONE))
    assert (first.weekday(), first.hour, first.minute) == (6, 3, 0)
    row.run_after = utcnow() - timedelta(minutes=1)
    await session.commit()
    await backup.enqueue_due_backup(session, settings)
    await backup.enqueue_due_backup(session, settings)
    queued = (await session.execute(select(Job).where(Job.status == "queued"))).scalars().all()
    assert [job.kind for job in queued] == ["backup_database"]


@pytest.mark.asyncio
async def test_health_needs_no_sign_in(api):
    client, _application = api
    assert (await client.get("/health")).status_code == 200
    assert (await client.head("/health")).status_code == 200
