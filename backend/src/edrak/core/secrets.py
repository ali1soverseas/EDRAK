"""Encrypt the secrets a workspace saves (a database address, an API's auth headers) before they are stored.

The key is EDRAK_SECRETS_KEY in the project's .env, never in the database: a copy of edrak.db alone holds only
ciphertext. Without the key nothing is saved (SecretsKeyMissing); with a different key nothing is read
(SecretsKeyWrong). Make a key with:

    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

from edrak.core.config import settings

KEY_COMMAND = 'python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'


class SecretsKeyMissing(RuntimeError):
    """EDRAK_SECRETS_KEY is not set, or is not a valid key."""


class SecretsKeyWrong(RuntimeError):
    """A stored secret was encrypted with another key (or was changed)."""


def key_configured() -> bool:
    try:
        _fernet()
        return True
    except SecretsKeyMissing:
        return False


def _fernet() -> Fernet:
    key = (settings.EDRAK_SECRETS_KEY or "").strip()
    if not key:
        raise SecretsKeyMissing(f"Set EDRAK_SECRETS_KEY in .env to save secrets. Make one with: {KEY_COMMAND}")
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError) as exc:
        raise SecretsKeyMissing(f"EDRAK_SECRETS_KEY is not a valid key. Make one with: {KEY_COMMAND}") from exc


def encrypt(plain: str) -> str:
    return _fernet().encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise SecretsKeyWrong(
            "A saved secret cannot be read with the current EDRAK_SECRETS_KEY. Enter it again."
        ) from exc


def new_key() -> str:
    return Fernet.generate_key().decode("ascii")
