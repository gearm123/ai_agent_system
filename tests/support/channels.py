"""Capture outbound email, WhatsApp, and Telegram instead of sending them."""

from __future__ import annotations


class Captured:
    emails: list[dict] = []
    whatsapp: list[dict] = []
    telegram: list[dict] = []

    @classmethod
    def reset(cls) -> None:
        cls.emails = []
        cls.whatsapp = []
        cls.telegram = []


def install(monkeypatch) -> None:
    Captured.reset()

    async def email(settings, to, body, data):
        Captured.emails.append({"to": to, "body": body, "data": data})

    async def whatsapp(settings, to, body):
        Captured.whatsapp.append({"to": to, "body": body})

    async def telegram(settings, chat_id, body):
        Captured.telegram.append({"chat_id": chat_id, "body": body})

    monkeypatch.setattr("app.queue.handlers.send_email", email)
    monkeypatch.setattr("app.queue.handlers.send_whatsapp", whatsapp)
    monkeypatch.setattr("app.queue.handlers.send_telegram", telegram)
