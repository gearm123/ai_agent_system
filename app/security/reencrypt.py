"""At web startup, move stored secrets from the API_KEY key to ENCRYPTION_KEY."""

from __future__ import annotations

import logging

from sqlalchemy import select, update

from app.config import Settings
from app.db.models import CustomerConfig, CustomerConnection, LineConnection, McpServer, MetaPage, SlackWorkspace, TelegramBot, TwilioConnection, WhatsAppNumber, Widget
from app.security.crypto import reencrypted

logger = logging.getLogger(__name__)

ENCRYPTED_COLUMNS = (
    CustomerConfig.secrets_enc,
    CustomerConfig.embed_secret_enc,
    Widget.identity_secret_enc,
    CustomerConnection.refresh_token,
    TelegramBot.token_enc,
    WhatsAppNumber.token_enc,
    WhatsAppNumber.app_secret_enc,
    WhatsAppNumber.verify_token_enc,
    MetaPage.token_enc,
    MetaPage.app_secret_enc,
    MetaPage.verify_token_enc,
    McpServer.secret_enc,
    SlackWorkspace.bot_token_enc,
    TwilioConnection.token_enc,
    LineConnection.secret_enc,
    LineConnection.token_enc,
)


async def reencrypt_stored_secrets(session_factory, settings: Settings) -> int:
    """Rewrite values only the old key reads. Safe to repeat. Never raises and never logs a value."""
    if not settings.encryption_key.strip():
        return 0
    count = failed = 0
    for column in ENCRYPTED_COLUMNS:
        name = f"{column.class_.__tablename__}.{column.key}"
        try:
            async with session_factory() as session:
                values = list((await session.execute(select(column).where(column != "").distinct())).scalars())
                changed = 0
                for value in values:
                    try:
                        fresh = reencrypted(settings, value or "")
                    except Exception:
                        failed += 1  # neither key reads it; it stays as it is
                        continue
                    if fresh is None:
                        continue
                    # Matching on the old value leaves anything written meanwhile alone.
                    done = await session.execute(
                        update(column.class_).where(column == value).values({column.key: fresh})
                    )
                    changed += done.rowcount
                await session.commit()
                count += changed
        except Exception as exc:  # the message could hold values, so only its type is logged
            logger.error("Re-encrypting %s failed: %s", name, type(exc).__name__)
    logger.info("Re-encrypted %s stored secrets with ENCRYPTION_KEY", count)
    if failed:
        logger.warning("%s stored secrets could not be read with either key", failed)
    return count
