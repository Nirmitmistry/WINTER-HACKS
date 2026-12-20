"""Provider-independent trusted identity boundary for cloud application calls.

This module deliberately does not parse JWTs or verify provider credentials.
The injected verifier is a trusted adapter and must validate the credential's
signature, issuer, audience, expiry, and required token purpose/permissions
before returning a principal.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

_PRINCIPAL_SEAL = object()


@dataclass(frozen=True, slots=True)
class VerifiedClaims:
    """Claims returned only after the injected verifier accepts a credential."""

    subject: str
    issuer: str


@dataclass(frozen=True, slots=True, init=False)
class VerifiedPrincipal:
    """Identity established by a trusted credential verifier.

    Construct this value only from a successful ``CredentialVerifier`` result.
    It is a trusted in-process value, not a cryptographic token or proof that can
    be accepted directly from request JSON.
    """

    subject: str
    issuer: str

    def __init__(self, subject: str, issuer: str, *, _seal: object = None) -> None:
        if _seal is not _PRINCIPAL_SEAL:
            raise ValueError("verified principals must come from TrustedIdentityBoundary")
        if not isinstance(subject, str) or not subject.strip():
            raise ValueError("verified principal subject is invalid")
        if not isinstance(issuer, str) or not issuer.strip():
            raise ValueError("verified principal issuer is invalid")
        object.__setattr__(self, "subject", subject)
        object.__setattr__(self, "issuer", issuer)


class CredentialVerifier(Protocol):
    """Trusted adapter that validates a credential and returns verified claims."""

    def verify_credential(self, credential: str) -> VerifiedClaims | None: ...


class AuthenticationError(Exception):
    """Safe failure raised when credentials cannot establish a principal."""

    code = "unauthenticated"

    def __init__(self) -> None:
        super().__init__("An authenticated caller is required.")


class TrustedIdentityBoundary:
    """Convert an untrusted credential into a verifier-established principal."""

    def __init__(self, verifier: CredentialVerifier) -> None:
        self._verifier = verifier

    def authenticate(self, credential: object) -> VerifiedPrincipal:
        """Return a verified principal or fail closed without exposing verifier errors."""
        if not isinstance(credential, str) or not credential.strip():
            raise AuthenticationError()
        try:
            claims = self._verifier.verify_credential(credential)
        except Exception:
            raise AuthenticationError() from None
        if not isinstance(claims, VerifiedClaims):
            raise AuthenticationError()
        try:
            return VerifiedPrincipal(claims.subject, claims.issuer, _seal=_PRINCIPAL_SEAL)
        except (TypeError, ValueError):
            raise AuthenticationError() from None
