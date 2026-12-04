"""Moving stored secrets from the API_KEY key to ENCRYPTION_KEY."""

from __future__ import annotations

import pytest
from cryptography.fernet import InvalidToken

from app.db.models import CustomerConfig, CustomerConnection, Widget
from app.db.repositories import save_customer
from app.security.crypto import decrypt_text, encrypt_text
from app.security.reencrypt import reencrypt_stored_secrets
from tests.conftest import make_settings


async def _read(factory) -> list[str]:
    async with factory() as session:
        config = await session.get(CustomerConfig, "acme_test")
        connection = await session.get(CustomerConnection, ("acme_test", "google"))
        widget = await session.get(Widget, "w1")
        return [config.secrets_enc, config.embed_secret_enc, connection.refresh_token, widget.identity_secret_enc]


@pytest.mark.asyncio
async def test_old_values_are_read_then_rewritten_once(api):
    _client, application = api
    factory = application.state.session_factory
    old = make_settings(api_key="old-api-key", encryption_key="")
    new = make_settings(api_key="old-api-key", encryption_key="new-encryption-key")
    only_new = make_settings(api_key="", encryption_key="new-encryption-key")
    stored = encrypt_text(old, "secret-value")
    assert decrypt_text(new, stored) == "secret-value"
    async with factory() as session:
        await save_customer(session, customer_id="acme_test", name="Acme", agents=[], sources=[])
        session.add(CustomerConfig(customer_id="acme_test", secrets_enc=stored, embed_secret_enc="gAAAAunreadable"))
        session.add(CustomerConnection(customer_id="acme_test", platform="google", refresh_token=stored))
        session.add(Widget(id="w1", company_id="acme_test", public_key="pk1", agent_name="office-assistant", identity_secret_enc=stored))
        await session.commit()

    assert await reencrypt_stored_secrets(factory, old) == 0  # no ENCRYPTION_KEY: nothing to do
    assert await reencrypt_stored_secrets(factory, new) == 3
    first = await _read(factory)
    assert first[1] == "gAAAAunreadable"
    assert [decrypt_text(only_new, first[index]) for index in (0, 2, 3)] == ["secret-value"] * 3
    assert await reencrypt_stored_secrets(factory, new) == 0
    assert await _read(factory) == first


def test_a_new_value_uses_the_new_key():
    new = make_settings(api_key="old-api-key", encryption_key="new-encryption-key")
    stored = encrypt_text(new, "secret-value")
    assert decrypt_text(make_settings(api_key="", encryption_key="new-encryption-key"), stored) == "secret-value"
    with pytest.raises(InvalidToken):
        decrypt_text(make_settings(api_key="old-api-key", encryption_key=""), stored)


@pytest.mark.asyncio
async def test_a_broken_database_does_not_stop_startup():
    def broken():
        raise RuntimeError("database is down")

    assert await reencrypt_stored_secrets(broken, make_settings(encryption_key="new-encryption-key")) == 0
