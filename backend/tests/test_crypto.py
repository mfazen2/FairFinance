import base64
import dataclasses
import uuid

import pytest
from app.core.crypto import (
    EncryptedToken,
    TokenCipher,
    TokenConfigurationError,
    TokenDecryptionError,
    decode_token_key,
    token_aad,
)

from tests.plaid_helpers import TEST_ACCESS_TOKEN, TEST_TOKEN_KEY


def _cipher() -> TokenCipher:
    return TokenCipher.from_base64(TEST_TOKEN_KEY, key_version=1)


def test_encrypt_decrypt_roundtrip_hides_plaintext() -> None:
    cipher = _cipher()
    user_id = uuid.uuid4()
    aad = token_aad(user_id, "item-1")

    encrypted = cipher.encrypt(TEST_ACCESS_TOKEN, aad=aad)

    assert encrypted.key_version == 1
    assert len(encrypted.nonce) == 12
    assert encrypted.ciphertext != TEST_ACCESS_TOKEN.encode()
    assert TEST_ACCESS_TOKEN.encode() not in encrypted.ciphertext
    assert TEST_ACCESS_TOKEN not in repr(encrypted)
    assert encrypted.ciphertext.hex() not in repr(encrypted)
    assert cipher.decrypt(encrypted, aad=aad) == TEST_ACCESS_TOKEN


def test_encryption_uses_fresh_nonce_for_each_token() -> None:
    cipher = _cipher()
    aad = token_aad(uuid.uuid4(), "item-1")

    first = cipher.encrypt(TEST_ACCESS_TOKEN, aad=aad)
    second = cipher.encrypt(TEST_ACCESS_TOKEN, aad=aad)

    assert first.nonce != second.nonce
    assert first.ciphertext != second.ciphertext


def test_tampered_ciphertext_fails() -> None:
    cipher = _cipher()
    aad = token_aad(uuid.uuid4(), "item-1")
    encrypted = cipher.encrypt(TEST_ACCESS_TOKEN, aad=aad)
    tampered = bytearray(encrypted.ciphertext)
    tampered[0] ^= 0x01

    with pytest.raises(TokenDecryptionError):
        cipher.decrypt(replace_ciphertext(encrypted, bytes(tampered)), aad=aad)


def test_tampered_nonce_fails() -> None:
    cipher = _cipher()
    aad = token_aad(uuid.uuid4(), "item-1")
    encrypted = cipher.encrypt(TEST_ACCESS_TOKEN, aad=aad)
    tampered_nonce = bytearray(encrypted.nonce)
    tampered_nonce[0] ^= 0x01

    with pytest.raises(TokenDecryptionError):
        cipher.decrypt(
            EncryptedToken(
                ciphertext=encrypted.ciphertext,
                nonce=bytes(tampered_nonce),
                key_version=encrypted.key_version,
            ),
            aad=aad,
        )


def test_aad_binds_token_to_user_and_item() -> None:
    cipher = _cipher()
    user_id = uuid.uuid4()
    other_user = uuid.uuid4()
    encrypted = cipher.encrypt(TEST_ACCESS_TOKEN, aad=token_aad(user_id, "item-1"))

    with pytest.raises(TokenDecryptionError):
        cipher.decrypt(encrypted, aad=token_aad(other_user, "item-1"))
    with pytest.raises(TokenDecryptionError):
        cipher.decrypt(encrypted, aad=token_aad(user_id, "item-2"))


def test_unknown_key_version_fails() -> None:
    cipher = _cipher()
    aad = token_aad(uuid.uuid4(), "item-1")
    encrypted = cipher.encrypt(TEST_ACCESS_TOKEN, aad=aad)

    with pytest.raises(TokenDecryptionError):
        cipher.decrypt(
            dataclasses.replace(encrypted, key_version=99),
            aad=aad,
        )


def test_key_rotation_decrypts_old_versions() -> None:
    old_key = bytes(range(32))
    new_key = bytes(reversed(range(32)))
    old_cipher = TokenCipher({1: old_key}, primary_version=1)
    rotating_cipher = TokenCipher({1: old_key, 2: new_key}, primary_version=2)
    aad = token_aad(uuid.uuid4(), "item-1")

    old_token = old_cipher.encrypt(TEST_ACCESS_TOKEN, aad=aad)
    new_token = rotating_cipher.encrypt("access-sandbox-rotated", aad=aad)

    assert old_token.key_version == 1
    assert new_token.key_version == 2
    assert rotating_cipher.decrypt(old_token, aad=aad) == TEST_ACCESS_TOKEN
    assert rotating_cipher.decrypt(new_token, aad=aad) == "access-sandbox-rotated"


def test_invalid_key_configuration_fails_closed() -> None:
    with pytest.raises(TokenConfigurationError):
        decode_token_key("")
    with pytest.raises(TokenConfigurationError):
        decode_token_key("not base64")
    with pytest.raises(TokenConfigurationError):
        decode_token_key(base64.b64encode(b"too-short").decode())
    with pytest.raises(TokenConfigurationError):
        TokenCipher({1: b"short"}, primary_version=1)
    with pytest.raises(TokenConfigurationError):
        TokenCipher({1: bytes(32)}, primary_version=2)


def replace_ciphertext(token: EncryptedToken, ciphertext: bytes) -> EncryptedToken:
    return EncryptedToken(
        ciphertext=ciphertext,
        nonce=token.nonce,
        key_version=token.key_version,
    )
