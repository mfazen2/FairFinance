"""Application-level AES-256-GCM encryption for Plaid access tokens.

Only the ciphertext, 12-byte nonce, and key version are persisted. The
associated data binds a ciphertext to its owning user and Plaid item so a
database row cannot be moved to another user or item without failing
authentication.
"""

import base64
import binascii
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE_BYTES = 12
KEY_BYTES = 32


class TokenConfigurationError(ValueError):
    """Raised when token encryption configuration is missing or invalid."""


class TokenDecryptionError(Exception):
    """Raised when a stored token cannot be authenticated or decrypted."""


@dataclass(frozen=True)
class EncryptedToken:
    """Encrypted token material. Secrets are hidden from repr/log output."""

    ciphertext: bytes = field(repr=False)
    nonce: bytes = field(repr=False)
    key_version: int


def token_aad(user_id: UUID, plaid_item_id: str) -> str:
    """Build the associated data that binds a token to its user and item."""

    return f"{user_id}:{plaid_item_id}"


def decode_token_key(value: str) -> bytes:
    """Decode a base64-encoded 32-byte encryption key."""

    raw = value.strip()
    if not raw:
        raise TokenConfigurationError("Token encryption key is empty")
    try:
        key = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        raise TokenConfigurationError("Token encryption key must be valid base64") from None
    if len(key) != KEY_BYTES:
        raise TokenConfigurationError("Token encryption key must decode to 32 bytes")
    return key


class TokenCipher:
    """AES-256-GCM cipher with key-version support for rotation."""

    def __init__(self, keys: Mapping[int, bytes], primary_version: int) -> None:
        if not keys:
            raise TokenConfigurationError("At least one token encryption key is required")
        if primary_version not in keys:
            raise TokenConfigurationError("Primary token key version is not configured")
        ciphers: dict[int, AESGCM] = {}
        for version, key in keys.items():
            if not isinstance(version, int) or version < 1:
                raise TokenConfigurationError("Token key versions must be positive integers")
            if len(key) != KEY_BYTES:
                raise TokenConfigurationError("Token encryption keys must be 32 bytes")
            ciphers[version] = AESGCM(key)
        self._ciphers = ciphers
        self._primary_version = primary_version

    @classmethod
    def from_base64(cls, key_base64: str, *, key_version: int = 1) -> "TokenCipher":
        if key_version < 1:
            raise TokenConfigurationError("Token key version must be a positive integer")
        return cls({key_version: decode_token_key(key_base64)}, primary_version=key_version)

    @property
    def primary_version(self) -> int:
        return self._primary_version

    def encrypt(self, plaintext: str, *, aad: str) -> EncryptedToken:
        nonce = os.urandom(NONCE_BYTES)
        ciphertext = self._ciphers[self._primary_version].encrypt(
            nonce,
            plaintext.encode("utf-8"),
            aad.encode("utf-8"),
        )
        return EncryptedToken(
            ciphertext=ciphertext,
            nonce=nonce,
            key_version=self._primary_version,
        )

    def decrypt(self, token: EncryptedToken, *, aad: str) -> str:
        if len(token.nonce) != NONCE_BYTES or not token.ciphertext:
            raise TokenDecryptionError("Invalid encrypted token")
        cipher = self._ciphers.get(token.key_version)
        if cipher is None:
            raise TokenDecryptionError("Unknown token key version")
        try:
            plaintext = cipher.decrypt(
                token.nonce,
                token.ciphertext,
                aad.encode("utf-8"),
            )
        except (InvalidTag, ValueError):
            raise TokenDecryptionError("Token authentication failed") from None
        try:
            return plaintext.decode("utf-8")
        except UnicodeDecodeError:
            raise TokenDecryptionError("Token payload is not valid text") from None
