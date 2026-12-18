import base64
import time
from typing import Any

import jwt
import pytest
from app.auth.jwks import JWKSCache
from app.auth.tokens import JWKSUnavailableError, TokenVerificationError
from app.auth.verifier import Auth0TokenVerifier
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "https://tenant.example/"
AUDIENCE = "https://api.example"
KID = "test-key-1"


def _b64url_uint(value: int) -> str:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _jwks_entry(private_key: rsa.RSAPrivateKey, kid: str = KID) -> dict[str, Any]:
    numbers = private_key.public_key().public_numbers()
    return {
        "kty": "RSA",
        "use": "sig",
        "alg": "RS256",
        "kid": kid,
        "n": _b64url_uint(numbers.n),
        "e": _b64url_uint(numbers.e),
    }


def _payload(**overrides: Any) -> dict[str, Any]:
    now = int(time.time())
    payload: dict[str, Any] = {
        "sub": "auth0|rsa-user",
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + 3600,
        "scope": "read:spending",
    }
    payload.update(overrides)
    return payload


def _token(
    payload: dict[str, Any],
    private_key: rsa.RSAPrivateKey,
    *,
    kid: str = KID,
    algorithm: str = "RS256",
) -> str:
    return jwt.encode(payload, private_key, algorithm=algorithm, headers={"kid": kid})


@pytest.fixture(scope="module")
def private_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def other_private_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _cache_for(
    private_key: rsa.RSAPrivateKey,
    *,
    kid: str = KID,
    min_refresh_seconds: int = 30,
) -> tuple[JWKSCache, list[int]]:
    calls = [0]
    entry = _jwks_entry(private_key, kid)

    async def fetch_keys() -> list[dict[str, Any]]:
        calls[0] += 1
        return [entry]

    cache = JWKSCache(
        "https://tenant.example/.well-known/jwks.json",
        fetch_keys=fetch_keys,
        min_refresh_seconds=min_refresh_seconds,
    )
    return cache, calls


def _verifier(cache: JWKSCache) -> Auth0TokenVerifier:
    return Auth0TokenVerifier(issuer=ISSUER, audience=AUDIENCE, jwks=cache)


async def test_valid_rs256_token_is_accepted(private_key: rsa.RSAPrivateKey) -> None:
    cache, calls = _cache_for(private_key)
    verifier = _verifier(cache)

    claims = await verifier.verify(_token(_payload(), private_key))

    assert claims.sub == "auth0|rsa-user"
    assert claims.scopes == frozenset({"read:spending"})
    assert claims.issuer == ISSUER
    assert claims.audience == (AUDIENCE,)
    assert calls == [1]


async def test_expired_token_is_rejected(private_key: rsa.RSAPrivateKey) -> None:
    cache, _ = _cache_for(private_key)
    verifier = _verifier(cache)
    expired = _payload(exp=int(time.time()) - 120)

    with pytest.raises(TokenVerificationError):
        await verifier.verify(_token(expired, private_key))


async def test_wrong_audience_is_rejected(private_key: rsa.RSAPrivateKey) -> None:
    cache, _ = _cache_for(private_key)
    verifier = _verifier(cache)

    with pytest.raises(TokenVerificationError):
        await verifier.verify(_token(_payload(aud="other-api"), private_key))


async def test_wrong_issuer_is_rejected(private_key: rsa.RSAPrivateKey) -> None:
    cache, _ = _cache_for(private_key)
    verifier = _verifier(cache)

    with pytest.raises(TokenVerificationError):
        await verifier.verify(_token(_payload(iss="https://attacker.example/"), private_key))


async def test_bad_signature_is_rejected(
    private_key: rsa.RSAPrivateKey, other_private_key: rsa.RSAPrivateKey
) -> None:
    cache, _ = _cache_for(private_key)
    verifier = _verifier(cache)

    with pytest.raises(TokenVerificationError):
        await verifier.verify(_token(_payload(), other_private_key))


async def test_non_rs256_algorithm_is_rejected(private_key: rsa.RSAPrivateKey) -> None:
    cache, _ = _cache_for(private_key)
    verifier = _verifier(cache)
    unsigned = jwt.encode(_payload(), key="", algorithm="none", headers={"kid": KID})

    with pytest.raises(TokenVerificationError):
        await verifier.verify(unsigned)


async def test_unknown_kid_is_cached_and_does_not_hammer_jwks(
    private_key: rsa.RSAPrivateKey,
) -> None:
    cache, calls = _cache_for(private_key, min_refresh_seconds=30)
    verifier = _verifier(cache)

    with pytest.raises(TokenVerificationError):
        await verifier.verify(_token(_payload(), private_key, kid="unknown-key"))
    with pytest.raises(TokenVerificationError):
        await verifier.verify(_token(_payload(), private_key, kid="unknown-key"))

    assert calls == [1]


async def test_key_rotation_refreshes_after_min_interval(
    private_key: rsa.RSAPrivateKey,
) -> None:
    calls = [0]
    old_entry = _jwks_entry(private_key, "old-key")
    new_entry = _jwks_entry(private_key, "new-key")

    async def fetch_keys() -> list[dict[str, Any]]:
        calls[0] += 1
        return [old_entry] if calls[0] == 1 else [old_entry, new_entry]

    cache = JWKSCache(
        "https://tenant.example/.well-known/jwks.json",
        fetch_keys=fetch_keys,
        min_refresh_seconds=0,
    )
    verifier = _verifier(cache)

    await verifier.verify(_token(_payload(), private_key, kid="old-key"))
    claims = await verifier.verify(_token(_payload(), private_key, kid="new-key"))

    assert claims.sub == "auth0|rsa-user"
    assert calls == [2]


async def test_jwks_failure_fails_closed(private_key: rsa.RSAPrivateKey) -> None:
    async def fetch_keys() -> list[dict[str, Any]]:
        raise OSError("network unavailable")

    cache = JWKSCache(
        "https://tenant.example/.well-known/jwks.json",
        fetch_keys=fetch_keys,
        min_refresh_seconds=0,
    )
    verifier = _verifier(cache)

    with pytest.raises(JWKSUnavailableError):
        await verifier.verify(_token(_payload(), private_key))


async def test_jwks_failure_is_rate_limited(private_key: rsa.RSAPrivateKey) -> None:
    calls = [0]

    async def fetch_keys() -> list[dict[str, Any]]:
        calls[0] += 1
        raise OSError("network unavailable")

    cache = JWKSCache(
        "https://tenant.example/.well-known/jwks.json",
        fetch_keys=fetch_keys,
        min_refresh_seconds=30,
    )
    verifier = _verifier(cache)
    token = _token(_payload(), private_key)

    with pytest.raises(JWKSUnavailableError):
        await verifier.verify(token)
    with pytest.raises(JWKSUnavailableError):
        await verifier.verify(token)

    assert calls == [1]


def test_parse_keys_ignores_non_rsa_entries(private_key: rsa.RSAPrivateKey) -> None:
    entries: list[dict[str, Any]] = [
        _jwks_entry(private_key),
        {"kty": "EC", "kid": "ec-key"},
        {"kty": "RSA", "kid": ""},
    ]

    keys = JWKSCache._parse_keys(entries)

    assert set(keys) == {KID}
