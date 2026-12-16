"""Tests for the access-token identity boundary."""

from dataclasses import asdict
from time import time

import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from auth_tokens import SignedTokens
from herbie.tenancy.auth import InvalidToken, JwtVerifier, TokenVerifier


@pytest.fixture
def verifier(signed_tokens: SignedTokens) -> TokenVerifier:
    return JwtVerifier(signed_tokens.issuer, signed_tokens.audience, signed_tokens.public_key)


def test_returns_only_identity(verifier: TokenVerifier, signed_tokens: SignedTokens) -> None:
    token = signed_tokens.issue(
        claims={"sub": "another-operator", "tenant_id": "other-tenant", "roles": ["admin"]}
    )
    assert asdict(verifier.verify(token)) == {
        "issuer": signed_tokens.issuer,
        "subject": "another-operator",
    }


def test_rejects_another_signing_key(verifier: TokenVerifier) -> None:
    token = SignedTokens().issue()
    with pytest.raises(InvalidToken):
        verifier.verify(token)


def test_rejects_alternate_algorithm(verifier: TokenVerifier, signed_tokens: SignedTokens) -> None:
    token = signed_tokens.issue(algorithm="RS384")
    with pytest.raises(InvalidToken):
        verifier.verify(token)


@pytest.mark.parametrize("token", ["not-a-token", "\ud800"])
def test_rejects_malformed_token(verifier: TokenVerifier, token: str) -> None:
    with pytest.raises(InvalidToken):
        verifier.verify(token)


@pytest.mark.parametrize("claim", ["iss", "aud", "exp", "iat", "sub"])
def test_requires_claims(verifier: TokenVerifier, signed_tokens: SignedTokens, claim: str) -> None:
    token = signed_tokens.issue(omit=(claim,))
    with pytest.raises(InvalidToken):
        verifier.verify(token)


@pytest.mark.parametrize(
    ("claim", "value"),
    [
        ("iss", "https://herbie.test"),
        ("aud", "another-api"),
        ("aud", ["another-api"]),
        ("sub", ""),
        ("sub", 42),
        ("sub", None),
        ("iat", []),
        ("iat", True),
        ("iat", 0.5),
        ("exp", "9999999999"),
        ("exp", float("inf")),
    ],
)
def test_rejects_invalid_claims(
    verifier: TokenVerifier, signed_tokens: SignedTokens, claim: str, value: object
) -> None:
    token = signed_tokens.issue(claims={claim: value})
    with pytest.raises(InvalidToken):
        verifier.verify(token)


def test_rejects_expired_token(verifier: TokenVerifier, signed_tokens: SignedTokens) -> None:
    token = signed_tokens.issue(claims={"iat": int(time()) - 120}, expires_in=-60)
    with pytest.raises(InvalidToken):
        verifier.verify(token)


def test_rejects_future_issued_at(verifier: TokenVerifier, signed_tokens: SignedTokens) -> None:
    token = signed_tokens.issue(claims={"iat": int(time()) + 120})
    with pytest.raises(InvalidToken):
        verifier.verify(token)


def test_rejects_empty_issuer_configuration(signed_tokens: SignedTokens) -> None:
    with pytest.raises(ValueError, match="issuer and audience"):
        JwtVerifier("", signed_tokens.audience, signed_tokens.public_key)


def test_rejects_malformed_public_key(signed_tokens: SignedTokens) -> None:
    with pytest.raises(ValueError):
        JwtVerifier(signed_tokens.issuer, signed_tokens.audience, "not a PEM public key")


def test_requires_strong_rsa_public_key(signed_tokens: SignedTokens) -> None:
    keys = (ec.generate_private_key(ec.SECP256R1()), rsa.generate_private_key(65537, 1024))
    for key in keys:
        public_key = (
            key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
        ).decode("ascii")
        with pytest.raises(ValueError, match="RSA public key of at least 2048 bits"):
            JwtVerifier(signed_tokens.issuer, signed_tokens.audience, public_key)
