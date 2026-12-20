"""AWS runtime configuration tests; injected session never contacts AWS."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from aws_config import AWSConfigurationError, AWSRuntimeConfig, create_aws_storage_adapters


class _Dynamo:
    def get_item(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        return {}

    def query(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        return {"Items": []}

    def transact_write_items(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        return {}


class _S3:
    def put_object(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        return {}

    def get_object(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        return {}

    def list_objects_v2(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        return {"Contents": [], "IsTruncated": False}


class _Session:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.dynamo = _Dynamo()
        self.s3 = _S3()

    def client(self, service_name: str, **kwargs: object) -> object:
        self.calls.append((service_name, dict(kwargs)))
        if service_name == "dynamodb":
            return self.dynamo
        if service_name == "s3":
            return self.s3
        raise AssertionError("unexpected AWS service")


def test_runtime_configuration_fails_closed_for_missing_or_invalid_values() -> None:
    with pytest.raises(AWSConfigurationError, match="AWS_REGION"):
        AWSRuntimeConfig.from_environment(
            {
                "SEATING_DDB_TABLE": "table",
                "SEATING_SNAPSHOT_BUCKET": "bucket",
            }
        )
    with pytest.raises(AWSConfigurationError, match="required"):
        AWSRuntimeConfig("ap-south-1", "", "bucket")
    with pytest.raises(AWSConfigurationError, match="invalid"):
        AWSRuntimeConfig("ap-south-1", "table", "bucket", "../private")


def test_factory_uses_only_explicit_config_and_injected_session() -> None:
    config = AWSRuntimeConfig("ap-south-1", "test-table", "test-private-bucket")
    session = _Session()
    adapters = create_aws_storage_adapters(config, session_factory=lambda region: session)

    assert adapters.repository.table_name == "test-table"
    assert adapters.snapshots.bucket_name == "test-private-bucket"
    assert [name for name, _ in session.calls] == ["dynamodb", "s3"]
    assert all(args == {"region_name": "ap-south-1"} for _, args in session.calls)


def test_factory_does_not_accept_malformed_session() -> None:
    config = AWSRuntimeConfig("ap-south-1", "test-table", "test-private-bucket")
    with pytest.raises(AWSConfigurationError, match="session factory"):
        create_aws_storage_adapters(config, session_factory=lambda _region: object())
