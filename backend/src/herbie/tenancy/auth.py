"""Verify access tokens without deriving tenant authority from their claims."""

from dataclasses import dataclass
from typing import Protocol

import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key


@dataclass(frozen=True, slots=True)
class Principal:
    """Authenticated identity, independent of tenant membership."""

    issuer: str
    subject: str


class InvalidToken(ValueError):  # noqa: N818
    """The token could not be authenticated."""


class TokenVerifier(Protocol):
    def verify(self, token: str) -> Principal:
        """Return the authenticated identity or raise InvalidToken."""
        ...


class JwtVerifier:
    """Verify RS256 tokens against a configured issuer, audience, and PEM public key."""

    def __init__(self, issuer: str, audience: str, public_key: str) -> None:
        if (
            not isinstance(issuer, str)
            or not issuer
            or not isinstance(audience, str)
            or not audience
        ):
            raise ValueError("JWT issuer and audience must be nonempty strings")
        key = load_pem_public_key(public_key.encode("utf-8"))
        if not isinstance(key, RSAPublicKey) or key.key_size < 2048:
            raise ValueError("JWT verification requires an RSA public key of at least 2048 bits")
        self._issuer = issuer
        self._audience = audience
        self._public_key = key

    def verify(self, token: str) -> Principal:
        try:
            claims = jwt.decode(
                token,
                self._public_key,
                algorithms=["RS256"],
                issuer=self._issuer,
                audience=self._audience,
                options={"require": ["iss", "aud", "exp", "iat", "sub"]},
            )
        except (jwt.InvalidTokenError, TypeError, OverflowError, RecursionError, UnicodeError):
            # PyJWT 2.11 can propagate parser errors for malformed tokens and time claims.
            raise InvalidToken("invalid access token") from None

        subject = claims["sub"]
        if not isinstance(subject, str) or not subject:
            raise InvalidToken("invalid access token")
        # Require integer seconds rather than PyJWT's coercion of strings, bools, and floats.
        if type(claims["iat"]) is not int or type(claims["exp"]) is not int:
            raise InvalidToken("invalid access token")
        return Principal(issuer=self._issuer, subject=subject)
