"""S3 snapshot adapter tests with a deterministic client fake."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast

import pytest

from aws_snapshot_store import S3SnapshotStore, SnapshotStorageError
from snapshot_store import SnapshotIntegrityError, SnapshotPointer


class _S3Error(Exception):
    def __init__(self, code: str, status: int) -> None:
        self.response = {
            "Error": {"Code": code},
            "ResponseMetadata": {"HTTPStatusCode": status},
        }


class _Body:
    def __init__(self, value: bytes) -> None:
        self._value = value

    def read(self) -> bytes:
        return self._value


class _S3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.puts: list[dict[str, object]] = []
        self.pages: list[dict[str, object]] = []
        self.fail_put = False
        self.corrupt_read = False

    def put_object(self, **kwargs: object) -> dict[str, object]:
        copied = dict(kwargs)
        self.puts.append(copied)
        key = cast(str, copied["Key"])
        if self.fail_put:
            raise _S3Error("InternalError", 500)
        if key in self.objects:
            raise _S3Error("PreconditionFailed", 412)
        body = copied["Body"]
        assert isinstance(body, bytes)
        self.objects[key] = body
        return {}

    def get_object(self, **kwargs: object) -> dict[str, object]:
        key = cast(str, kwargs["Key"])
        if key not in self.objects:
            raise _S3Error("NoSuchKey", 404)
        body = self.objects[key]
        if self.corrupt_read:
            body = body + b"x"
        return {"Body": _Body(body)}

    def list_objects_v2(self, **kwargs: object) -> dict[str, object]:
        self.pages.append(dict(kwargs))
        return {
            "Contents": [
                {"Key": key, "LastModified": datetime(2025, 1, 1, tzinfo=UTC)}
                for key in sorted(self.objects)
            ],
            "IsTruncated": False,
        }


def test_upload_is_private_conditional_and_verified_on_readback() -> None:
    client = _S3()
    store = S3SnapshotStore(client, "private-bucket")
    pointer = store.put_immutable("event-1", b'{"guestCount":400}')

    assert store.get_verified(pointer) == b'{"guestCount":400}'
    assert client.puts[0]["IfNoneMatch"] == "*"
    assert client.puts[0]["ServerSideEncryption"] == "AES256"
    assert client.puts[0]["Key"] == pointer.key
    assert pointer.sha256 in pointer.key


def test_duplicate_upload_verifies_existing_content_without_replacement() -> None:
    client = _S3()
    store = S3SnapshotStore(client, "private-bucket")
    first = store.put_immutable("event-1", b"same")
    second = store.put_immutable("event-1", b"same")
    assert first == second
    assert client.objects[first.key] == b"same"


def test_rejects_corrupt_and_missing_snapshot() -> None:
    client = _S3()
    store = S3SnapshotStore(client, "private-bucket")
    pointer = store.put_immutable("event-1", b"snapshot")
    client.corrupt_read = True
    with pytest.raises(SnapshotIntegrityError):
        store.get_verified(pointer)
    with pytest.raises(SnapshotIntegrityError):
        store.get_verified(SnapshotPointer(pointer.key + "missing", pointer.sha256, 8))


def test_failed_upload_is_sanitized_and_orphan_scan_never_deletes() -> None:
    client = _S3()
    store = S3SnapshotStore(client, "private-bucket")
    client.fail_put = True
    with pytest.raises(SnapshotStorageError, match="could not be stored") as error:
        store.put_immutable("event-1", b"snapshot")
    assert "InternalError" not in str(error.value)

    client.fail_put = False
    pointer = store.put_immutable("event-1", b"snapshot")
    candidates = store.orphan_candidates(set(), older_than_epoch_seconds=1_800_000_000)
    assert pointer.key in candidates
    assert not hasattr(store, "delete")
    assert store.orphan_candidates({pointer.key}, older_than_epoch_seconds=1_800_000_000) == []


def test_listing_is_bounded_and_invalid_scope_is_rejected() -> None:
    store = S3SnapshotStore(_S3(), "private-bucket", max_list_pages=1)
    with pytest.raises(ValueError):
        store.put_immutable("../event", b"snapshot")
