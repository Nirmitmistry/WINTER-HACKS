"""Explicit AWS composition for the future authenticated Lambda runtime.

No clients or credentials are loaded at import time. Application bootstrap must
provide a credential verifier and an execution starter; the verifier is the
only component allowed to turn a bearer credential into verified claims.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from aws_config import (
    AWSConfigurationError,
    AWSRuntimeConfig,
    AWSStorageAdapters,
    create_aws_storage_adapters,
)
from cloud_http import CloudHttpApplication
from identity import CredentialVerifier, TrustedIdentityBoundary
from service import CloudApplicationService
from workflow_engine import DurableWorkflowEngine, ExecutionStarter


class AWSRuntimeError(RuntimeError):
    """Safe failure raised when trusted AWS runtime composition is incomplete."""


@dataclass(frozen=True, slots=True)
class AWSRuntime:
    """Warm-runtime objects shared by the API and worker entry points."""

    storage: AWSStorageAdapters
    identity: TrustedIdentityBoundary
    service: CloudApplicationService
    http_application: CloudHttpApplication
    workflow_engine: DurableWorkflowEngine


def create_aws_runtime(
    config: AWSRuntimeConfig,
    credential_verifier: CredentialVerifier,
    execution_starter: ExecutionStarter,
    *,
    session_factory: Callable[[str], object] | None = None,
    allowed_origins: tuple[str, ...] = (),
    max_request_bytes: int = 1024 * 1024,
) -> AWSRuntime:
    """Construct one explicitly configured application runtime.

    A JWT/JWKS verifier and workflow starter are intentionally injected. This
    package does not guess Cognito issuer/client configuration or accept claims
    from API Gateway event fields. The AWS SDK is loaded only when the storage
    factory is explicitly called here.
    """
    if not callable(getattr(credential_verifier, "verify_credential", None)):
        raise AWSRuntimeError("A trusted credential verifier is required.")
    if not callable(getattr(execution_starter, "start", None)) or not callable(
        getattr(execution_starter, "observe", None)
    ):
        raise AWSRuntimeError("A trusted workflow execution adapter is required.")
    try:
        storage = create_aws_storage_adapters(config, session_factory=session_factory)
        identity = TrustedIdentityBoundary(credential_verifier)
        service = CloudApplicationService(
            storage.repository, storage.repository, storage.repository, storage.repository
        )
        http_application = CloudHttpApplication(
            service, identity, allowed_origins=allowed_origins, max_request_bytes=max_request_bytes
        )
        workflow_engine = DurableWorkflowEngine(storage.repository, execution_starter)
    except AWSConfigurationError as error:
        raise AWSRuntimeError(str(error)) from None
    except Exception:
        # Do not leak SDK details, credentials, or injected dependency contents.
        raise AWSRuntimeError("The AWS runtime could not be configured.") from None
    return AWSRuntime(storage, identity, service, http_application, workflow_engine)


def create_aws_runtime_from_environment(
    values: Mapping[str, str],
    credential_verifier: CredentialVerifier,
    execution_starter: ExecutionStarter,
    *,
    session_factory: Callable[[str], object] | None = None,
    allowed_origins: tuple[str, ...] = (),
    max_request_bytes: int = 1024 * 1024,
) -> AWSRuntime:
    """Validate named environment configuration before constructing clients."""
    try:
        config = AWSRuntimeConfig.from_environment(values)
    except AWSConfigurationError as error:
        raise AWSRuntimeError(str(error)) from None
    return create_aws_runtime(
        config,
        credential_verifier,
        execution_starter,
        session_factory=session_factory,
        allowed_origins=allowed_origins,
        max_request_bytes=max_request_bytes,
    )


_configured_runtime: AWSRuntime | None = None


def configure_lambda_runtime(runtime: AWSRuntime | None) -> None:
    """Install a fully constructed runtime once during trusted cold-start setup.

    Passing ``None`` clears configuration for isolated tests. No event or
    request field can configure this process-level value.
    """
    global _configured_runtime
    if runtime is not None and (
        not isinstance(runtime, AWSRuntime)
        or not isinstance(runtime.storage, AWSStorageAdapters)
        or not isinstance(runtime.identity, TrustedIdentityBoundary)
        or not isinstance(runtime.service, CloudApplicationService)
        or not isinstance(runtime.http_application, CloudHttpApplication)
        or not isinstance(runtime.workflow_engine, DurableWorkflowEngine)
    ):
        raise AWSRuntimeError("The configured runtime is invalid.")
    _configured_runtime = runtime


def get_lambda_runtime() -> AWSRuntime | None:
    """Return the process runtime; never construct clients as a side effect."""
    return _configured_runtime
