"""Tests for the provider-independent trusted identity boundary."""

from __future__ import annotations

import pytest

from identity import (
    AuthenticationError,
    TrustedIdentityBoundary,
    VerifiedClaims,
    VerifiedPrincipal,
)


class FakeVerifier:
    def __init__(self, result: VerifiedClaims | None = None, error: Exception | None = None):
        self.result = result
        self.error = error
        self.credentials: list[str] = []

    def verify_credential(self, credential: str) -> VerifiedClaims | None:
        self.credentials.append(credential)
        if self.error is not None:
            raise self.error
        return self.result


def test_boundary_propagates_only_verifier_established_principal() -> None:
    claims = VerifiedClaims("subject-123", "https://issuer.example")
    verifier = FakeVerifier(result=claims)
    boundary = TrustedIdentityBoundary(verifier)

    authenticated = boundary.authenticate("test-credential")

    assert authenticated.subject == claims.subject
    assert authenticated.issuer == claims.issuer
    assert verifier.credentials == ["test-credential"]


@pytest.mark.parametrize("credential", [None, "", "   ", 7, {"sub": "forged"}])
def test_missing_or_malformed_credential_fails_closed(credential: object) -> None:
    verifier = FakeVerifier(result=VerifiedClaims("subject-123", "https://issuer.example"))
    boundary = TrustedIdentityBoundary(verifier)

    with pytest.raises(AuthenticationError):
        boundary.authenticate(credential)

    assert verifier.credentials == []


@pytest.mark.parametrize("result", [None, object(), "unverified subject"])
def test_unverified_or_wrong_verifier_result_fails_closed(result: object) -> None:
    verifier = FakeVerifier(result=result)  # type: ignore[arg-type]
    boundary = TrustedIdentityBoundary(verifier)

    with pytest.raises(AuthenticationError):
        boundary.authenticate("credential")


@pytest.mark.parametrize("claims", [VerifiedClaims("", "issuer"), VerifiedClaims("owner", " ")])
def test_invalid_verified_claim_values_fail_closed(claims: VerifiedClaims) -> None:
    boundary = TrustedIdentityBoundary(FakeVerifier(result=claims))

    with pytest.raises(AuthenticationError):
        boundary.authenticate("credential")


def test_verifier_failure_is_sanitized() -> None:
    verifier = FakeVerifier(error=RuntimeError("private token and guest details"))
    boundary = TrustedIdentityBoundary(verifier)

    with pytest.raises(AuthenticationError) as caught:
        boundary.authenticate("credential")

    assert str(caught.value) == "An authenticated caller is required."
    assert "private token" not in str(caught.value)
    assert caught.value.__cause__ is None


@pytest.mark.parametrize("subject,issuer", [("", "issuer"), ("subject", "  ")])
def test_verified_principal_rejects_invalid_required_claims(subject: str, issuer: str) -> None:
    with pytest.raises(ValueError):
        VerifiedPrincipal(subject, issuer)
