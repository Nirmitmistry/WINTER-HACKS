"""Explicit, fail-closed construction of cloud persistence adapters.

The default path lazily imports boto3 and relies on its standard credential
provider chain. Tests can inject a session factory. Importing this module never
obtains credentials or creates an AWS client.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol, cast

from aws_repository import DynamoDBClient, DynamoDBRepository
from aws_snapshot_store import S3Client, S3SnapshotStore


class AWSConfigurationError(ValueError):
    """Required cloud storage configuration is absent or malformed."""


class _Session(Protocol):
    def client(self, service_name: str, **kwargs: object) -> object: ...


@dataclass(frozen=True, slots=True)
class AWSRuntimeConfig:
    region_name: str
    table_name: str
    snapshot_bucket: str
    snapshot_prefix: str = "shaadi-snapshots"

    def __post_init__(self) -> None:
        for value, name in (
            (self.region_name, "AWS_REGION"),
            (self.table_name, "SEATING_DDB_TABLE"),
            (self.snapshot_bucket, "SEATING_SNAPSHOT_BUCKET"),
            (self.snapshot_prefix, "SEATING_SNAPSHOT_PREFIX"),
        ):
            if not isinstance(value, str) or not value.strip():
                raise AWSConfigurationError(f"{name} is required.")
        if self.snapshot_prefix.startswith("/") or ".." in self.snapshot_prefix.split("/"):
            raise AWSConfigurationError("SEATING_SNAPSHOT_PREFIX is invalid.")

    @classmethod
    def from_environment(cls, values: Mapping[str, str]) -> AWSRuntimeConfig:
        """Read only named configuration values; never accept credential values."""
        try:
            return cls(
                region_name=values["AWS_REGION"],
                table_name=values["SEATING_DDB_TABLE"],
                snapshot_bucket=values["SEATING_SNAPSHOT_BUCKET"],
                snapshot_prefix=values.get("SEATING_SNAPSHOT_PREFIX", "shaadi-snapshots"),
            )
        except KeyError as error:
            name = str(error).strip("'")
            raise AWSConfigurationError(f"{name} is required.") from None


@dataclass(frozen=True, slots=True)
class AWSStorageAdapters:
    repository: DynamoDBRepository
    snapshots: S3SnapshotStore


def create_aws_storage_adapters(
    config: AWSRuntimeConfig,
    *,
    session_factory: Callable[[str], object] | None = None,
) -> AWSStorageAdapters:
    """Build adapters from explicit config and the standard credential chain.

    `session_factory` is an injection seam for tests, shaped like
    `boto3.Session(region_name=...).`; production callers should omit it. This
    function constructs clients only when explicitly called by trusted runtime
    bootstrap code, never from the worker event or request body.
    """
    factory = session_factory
    if factory is None:
        try:
            import boto3  # type: ignore[import-not-found]
        except ImportError:
            raise AWSConfigurationError("The AWS SDK is unavailable in this runtime.") from None
        session = boto3.Session(region_name=config.region_name)
    else:
        session = factory(config.region_name)
    if not callable(getattr(session, "client", None)):
        raise AWSConfigurationError("The AWS session factory is invalid.")
    typed_session = cast(_Session, session)
    dynamodb = typed_session.client("dynamodb", region_name=config.region_name)
    s3 = typed_session.client("s3", region_name=config.region_name)
    snapshots = S3SnapshotStore(
        cast(S3Client, s3), config.snapshot_bucket, prefix=config.snapshot_prefix
    )
    return AWSStorageAdapters(
        repository=DynamoDBRepository(
            cast(DynamoDBClient, dynamodb),
            snapshots,
            config.table_name,
        ),
        snapshots=snapshots,
    )
