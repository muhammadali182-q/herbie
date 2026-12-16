"""Local JWT signing support for tests, with ephemeral keys and stable identities."""

from collections.abc import Collection, Mapping
from time import time

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


class SignedTokens:
    issuer = "https://herbie.test/issuer"
    audience = "herbie-api-test"
    subject = "test-operator"

    def __init__(self) -> None:
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    @property
    def public_key(self) -> str:
        return (
            self._key.public_key()
            .public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
            .decode("ascii")
        )

    def issue(
        self,
        *,
        claims: Mapping[str, object] | None = None,
        omit: Collection[str] = (),
        expires_in: int = 300,
        algorithm: str = "RS256",
    ) -> str:
        """Set expiry in seconds from now, apply claim overrides, then omit named claims."""
        now = int(time())
        payload: dict[str, object] = {
            "iss": self.issuer,
            "aud": self.audience,
            "sub": self.subject,
            "iat": now,
            "exp": now + expires_in,
        }
        if claims is not None:
            payload.update(claims)
        for claim in omit:
            payload.pop(claim, None)
        return jwt.encode(payload, self._key, algorithm=algorithm)
