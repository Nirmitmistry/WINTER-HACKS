"""Immutable private snapshot object-store contract and filesystem adapter."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

_SAFE_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


@dataclass(frozen=True, slots=True)
class SnapshotPointer:
    key: str
    sha256: str
    byte_length: int


class SnapshotIntegrityError(Exception):
    """An immutable object is missing, malformed, or does not match its digest."""


class SnapshotObjectStore(Protocol):
    """Private immutable object storage; metadata publication is a separate step."""

    def put_immutable(self, scope_id: str, content: bytes) -> SnapshotPointer: ...

    def get_verified(self, pointer: SnapshotPointer) -> bytes: ...

    def list_keys(self) -> list[str]: ...

    def orphan_candidates(
        self, referenced_keys: set[str], *, older_than_epoch_seconds: float
    ) -> list[str]: ...


class FilesystemSnapshotStore:
    """Content-addressed local object store for deterministic repository tests.

    Files are private to the local account (0700 directory, 0600 objects) and
    installed atomically. The adapter never exposes a public URL or overwrites
    different bytes at an existing content-addressed key.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root.chmod(0o700)

    def put_immutable(self, scope_id: str, content: bytes) -> SnapshotPointer:
        if not isinstance(scope_id, str) or not _SAFE_COMPONENT.fullmatch(scope_id):
            raise ValueError("snapshot scope ID is invalid")
        if not isinstance(content, bytes):
            raise TypeError("snapshot content must be bytes")
        digest = hashlib.sha256(content).hexdigest()
        key = f"events/{scope_id}/sha256/{digest}.json"
        destination = self._path_for_key(key)
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        destination.parent.chmod(0o700)
        if destination.exists():
            existing = destination.read_bytes()
            if hashlib.sha256(existing).hexdigest() != digest or existing != content:
                raise SnapshotIntegrityError("content-addressed object does not match its key")
            return SnapshotPointer(key, digest, len(content))

        descriptor, temporary_name = tempfile.mkstemp(prefix=".snapshot-", dir=destination.parent)
        temporary = Path(temporary_name)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            if destination.exists():
                existing = destination.read_bytes()
                if existing != content:
                    raise SnapshotIntegrityError("content-addressed object collision")
                temporary.unlink(missing_ok=True)
            else:
                os.replace(temporary, destination)
                directory_fd = os.open(destination.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        finally:
            temporary.unlink(missing_ok=True)
        return SnapshotPointer(key, digest, len(content))

    def get_verified(self, pointer: SnapshotPointer) -> bytes:
        path = self._path_for_key(pointer.key)
        try:
            content = path.read_bytes()
        except OSError as error:
            raise SnapshotIntegrityError("snapshot object is unavailable") from error
        digest = hashlib.sha256(content).hexdigest()
        if (
            digest != pointer.sha256
            or len(content) != pointer.byte_length
            or not pointer.key.endswith(f"/{digest}.json")
        ):
            raise SnapshotIntegrityError("snapshot checksum or length did not match")
        return content

    def list_keys(self) -> list[str]:
        return sorted(path.relative_to(self.root).as_posix() for path in self.root.rglob("*.json"))

    def orphan_candidates(
        self, referenced_keys: set[str], *, older_than_epoch_seconds: float
    ) -> list[str]:
        """List only old unreferenced objects; deletion remains a separate reviewed action."""
        candidates: list[str] = []
        for key in self.list_keys():
            if key in referenced_keys:
                continue
            path = self._path_for_key(key)
            if path.stat().st_mtime <= older_than_epoch_seconds:
                candidates.append(key)
        return candidates

    def _path_for_key(self, key: str) -> Path:
        candidate = (self.root / key).resolve()
        if candidate == self.root or self.root not in candidate.parents:
            raise ValueError("snapshot key is outside the private object root")
        return candidate
