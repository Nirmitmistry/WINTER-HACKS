"""Private, immutable S3 snapshot adapter with checksum verification.

The S3 client is injected so importing the solver does not require boto3 and
tests can use deterministic fakes. No delete operation is exposed: orphan scans
only identify old candidates for a separately reviewed cleanup process.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Protocol, cast

from snapshot_store import SnapshotIntegrityError, SnapshotObjectStore, SnapshotPointer

_SAFE_SCOPE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")


class _ReadableBody(Protocol):
    def read(self) -> bytes: ...


class S3Client(Protocol):
    """Small subset of the boto3 S3 client used by this adapter."""

    def put_object(self, **kwargs: object) -> Mapping[str, object]: ...

    def get_object(self, **kwargs: object) -> Mapping[str, object]: ...

    def list_objects_v2(self, **kwargs: object) -> Mapping[str, object]: ...


class SnapshotStorageError(Exception):
    """Sanitized S3 availability or configuration failure."""


class S3SnapshotStore(SnapshotObjectStore):
    """Store content-addressed objects privately under one configured bucket."""

    def __init__(
        self,
        client: S3Client,
        bucket_name: str,
        *,
        prefix: str = "shaadi-snapshots",
        max_list_pages: int = 20,
    ) -> None:
        if not isinstance(bucket_name, str) or not bucket_name.strip():
            raise ValueError("A snapshot bucket is required.")
        if not isinstance(prefix, str) or not prefix.strip("/"):
            raise ValueError("A snapshot prefix is required.")
        if (
            isinstance(max_list_pages, bool)
            or not isinstance(max_list_pages, int)
            or max_list_pages < 1
        ):
            raise ValueError("The snapshot listing page limit is invalid.")
        self._client = client
        self.bucket_name = bucket_name
        self.prefix = prefix.strip("/")
        self._max_list_pages = max_list_pages

    def put_immutable(self, scope_id: str, content: bytes) -> SnapshotPointer:
        if not isinstance(scope_id, str) or _SAFE_SCOPE.fullmatch(scope_id) is None:
            raise ValueError("snapshot scope ID is invalid")
        if not isinstance(content, bytes):
            raise TypeError("snapshot content must be bytes")
        digest = hashlib.sha256(content).hexdigest()
        key = f"{self.prefix}/events/{scope_id}/sha256/{digest}.json"
        try:
            self._client.put_object(
                Bucket=self.bucket_name,
                Key=key,
                Body=content,
                ContentType="application/json",
                Metadata={"sha256": digest, "byte-length": str(len(content))},
                ServerSideEncryption="AES256",
                IfNoneMatch="*",
            )
        except Exception as error:
            code = _error_code(error)
            if code not in {"PreconditionFailed", "ConditionalRequestConflict", "412", "409"}:
                raise SnapshotStorageError("The snapshot object could not be stored.") from None
            pointer = SnapshotPointer(key, digest, len(content))
            existing = self.get_verified(pointer)
            if existing != content:
                raise SnapshotIntegrityError(
                    "The immutable snapshot key contains different data."
                ) from None
            return pointer

        pointer = SnapshotPointer(key, digest, len(content))
        if self.get_verified(pointer) != content:
            raise SnapshotIntegrityError("The uploaded snapshot failed read-back verification.")
        return pointer

    def get_verified(self, pointer: SnapshotPointer) -> bytes:
        digest = hashlib.sha256  # Keep the digest implementation explicit at the boundary.
        if (
            not isinstance(pointer, SnapshotPointer)
            or _SHA256.fullmatch(pointer.sha256) is None
            or not pointer.key.endswith(f"/{pointer.sha256}.json")
            or not pointer.key.startswith(f"{self.prefix}/events/")
            or isinstance(pointer.byte_length, bool)
            or not isinstance(pointer.byte_length, int)
            or pointer.byte_length < 0
        ):
            raise SnapshotIntegrityError("The snapshot pointer is invalid.")
        try:
            response = self._client.get_object(Bucket=self.bucket_name, Key=pointer.key)
            body = response.get("Body")
            if not hasattr(body, "read"):
                raise SnapshotIntegrityError("The snapshot body is unavailable.")
            content = cast(_ReadableBody, body).read()
        except SnapshotIntegrityError:
            raise
        except Exception as error:
            if _error_code(error) in {"NoSuchKey", "NotFound", "404"}:
                raise SnapshotIntegrityError("The snapshot object is unavailable.") from None
            raise SnapshotStorageError("The snapshot object could not be read.") from None
        if not isinstance(content, bytes):
            raise SnapshotIntegrityError("The snapshot object is malformed.")
        if len(content) != pointer.byte_length or digest(content).hexdigest() != pointer.sha256:
            raise SnapshotIntegrityError("The snapshot checksum or length did not match.")
        return content

    def list_keys(self) -> list[str]:
        keys: list[str] = []
        continuation: str | None = None
        for _ in range(self._max_list_pages):
            request: dict[str, object] = {
                "Bucket": self.bucket_name,
                "Prefix": f"{self.prefix}/events/",
                "MaxKeys": 1000,
            }
            if continuation is not None:
                request["ContinuationToken"] = continuation
            try:
                response = self._client.list_objects_v2(**request)
            except Exception:
                raise SnapshotStorageError("Snapshot objects could not be listed.") from None
            contents = response.get("Contents", [])
            if not isinstance(contents, list):
                raise SnapshotStorageError("The snapshot listing response is malformed.")
            for raw in contents:
                if isinstance(raw, Mapping) and isinstance(raw.get("Key"), str):
                    keys.append(cast(str, raw["Key"]))
            if response.get("IsTruncated") is not True:
                return keys
            next_token = response.get("NextContinuationToken")
            if not isinstance(next_token, str) or not next_token:
                raise SnapshotStorageError("The snapshot listing cursor is unavailable.")
            continuation = next_token
        raise SnapshotStorageError("Snapshot listing exceeded its configured page limit.")

    def orphan_candidates(
        self, referenced_keys: set[str], *, older_than_epoch_seconds: float
    ) -> list[str]:
        if not isinstance(referenced_keys, set) or any(
            not isinstance(key, str) for key in referenced_keys
        ):
            raise ValueError("snapshot references are invalid")
        candidates: list[str] = []
        continuation: str | None = None
        for _ in range(self._max_list_pages):
            request: dict[str, object] = {
                "Bucket": self.bucket_name,
                "Prefix": f"{self.prefix}/events/",
                "MaxKeys": 1000,
            }
            if continuation is not None:
                request["ContinuationToken"] = continuation
            try:
                response = self._client.list_objects_v2(**request)
            except Exception:
                raise SnapshotStorageError("Snapshot objects could not be listed.") from None
            contents = response.get("Contents", [])
            if not isinstance(contents, list):
                raise SnapshotStorageError("The snapshot listing response is malformed.")
            for raw in contents:
                if not isinstance(raw, Mapping):
                    continue
                key = raw.get("Key")
                modified = raw.get("LastModified")
                if not isinstance(key, str) or key in referenced_keys:
                    continue
                if isinstance(modified, datetime):
                    timestamp = modified.astimezone(UTC).timestamp()
                    if timestamp <= older_than_epoch_seconds:
                        candidates.append(key)
            if response.get("IsTruncated") is not True:
                return candidates
            next_token = response.get("NextContinuationToken")
            if not isinstance(next_token, str) or not next_token:
                raise SnapshotStorageError("The snapshot listing cursor is unavailable.")
            continuation = next_token
        raise SnapshotStorageError("Orphan scan exceeded its configured page limit.")


def _error_code(error: Exception) -> str | None:
    response = getattr(error, "response", None)
    if not isinstance(response, Mapping):
        return None
    metadata = response.get("ResponseMetadata")
    if isinstance(metadata, Mapping):
        status = metadata.get("HTTPStatusCode")
        if status in {409, 412, 404}:
            return str(status)
    detail = response.get("Error")
    if isinstance(detail, Mapping):
        code = detail.get("Code")
        if isinstance(code, str):
            return code
    return None
