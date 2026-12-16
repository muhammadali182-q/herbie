"""Fixtures shared by backend unit and system tests."""

import pytest

from auth_tokens import SignedTokens


@pytest.fixture(scope="session")
def signed_tokens() -> SignedTokens:
    """Share a test key for the session; issue fresh tokens as needed."""
    return SignedTokens()
