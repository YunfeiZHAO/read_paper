"""Storage interface for sync, plus in-memory and local-folder implementations.

A *storage* is one scope's root (a workspace's shared Drive folder, or the user's private
area for that workspace). The engine only needs dumb path-addressed files plus a blob store
addressed by content hash; it never needs transactions, because every device writes only its
own files (``.sync/devices/<device_id>/...``).

Blobs carry a human display name so that backends with a visible UI (Google Drive) can show
``Attention Is All You Need.pdf`` instead of a hash. Backends without one may ignore it.
"""
from __future__ import annotations

import threading
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Protocol


class StorageError(Exception):
    """Transient storage failure (network, quota, 5xx): retry later."""


class AccessRevoked(StorageError):
    """The scope's root is gone or no longer accessible (unshared, deleted)."""


class ReadOnly(StorageError):
    """This device may read the scope but not write to it (viewer role)."""


class Storage(Protocol):
    def read(self, path: str) -> Optional[bytes]: ...
    def write(self, path: str, data: bytes) -> None: ...
    def list(self, prefix: str) -> List[str]: ...           # child names directly under prefix
    def delete(self, path: str) -> None: ...
    def has_blob(self, sha: str) -> bool: ...
    def put_blob(self, sha: str, data: bytes, display_name: str) -> None: ...
    def get_blob(self, sha: str) -> Optional[bytes]: ...
    def rename_blob(self, sha: str, display_name: str) -> None: ...
    def delete_blob(self, sha: str) -> None: ...
    def list_blobs(self) -> List[str]: ...


class MemoryStorage:
    """Dict-backed storage for tests. ``writable=False`` simulates a viewer."""

    def __init__(self, writable: bool = True) -> None:
        self.files: Dict[str, bytes] = {}
        self.blobs: Dict[str, bytes] = {}
        self.names: Dict[str, str] = {}
        self.writable = writable
        self.revoked = False
        self._lock = threading.Lock()

    def _check(self, write: bool = False) -> None:
        if self.revoked:
            raise AccessRevoked("revoked")
        if write and not self.writable:
            raise ReadOnly("read-only")

    def read(self, path: str) -> Optional[bytes]:
        self._check()
        return self.files.get(path)

    def write(self, path: str, data: bytes) -> None:
        self._check(write=True)
        with self._lock:
            self.files[path] = bytes(data)

    def list(self, prefix: str) -> List[str]:
        self._check()
        prefix = prefix.rstrip("/") + "/"
        out = set()
        for key in list(self.files):
            if key.startswith(prefix):
                out.add(key[len(prefix):].split("/", 1)[0])
        return sorted(out)

    def delete(self, path: str) -> None:
        self._check(write=True)
        self.files.pop(path, None)

    def has_blob(self, sha: str) -> bool:
        self._check()
        return sha in self.blobs

    def put_blob(self, sha: str, data: bytes, display_name: str) -> None:
        self._check(write=True)
        self.blobs[sha] = bytes(data)
        self.names[sha] = display_name

    def get_blob(self, sha: str) -> Optional[bytes]:
        self._check()
        return self.blobs.get(sha)

    def rename_blob(self, sha: str, display_name: str) -> None:
        self._check(write=True)
        if sha in self.blobs:
            self.names[sha] = display_name

    def delete_blob(self, sha: str) -> None:
        self._check(write=True)
        self.blobs.pop(sha, None)
        self.names.pop(sha, None)

    def list_blobs(self) -> List[str]:
        self._check()
        return sorted(self.blobs)


def _safe_join(root: Path, rel: str) -> Path:
    parts = PurePosixPath(rel).parts
    if not parts or any(p in ("..", "") or p.startswith("/") for p in parts):
        raise ValueError(f"unsafe storage path: {rel!r}")
    return root.joinpath(*parts)


class FolderStorage:
    """A plain directory as storage (tests; also works on any folder a sync client mirrors)."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def read(self, path: str) -> Optional[bytes]:
        p = _safe_join(self.root, path)
        return p.read_bytes() if p.is_file() else None

    def write(self, path: str, data: bytes) -> None:
        p = _safe_join(self.root, path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(p)

    def list(self, prefix: str) -> List[str]:
        p = _safe_join(self.root, prefix.rstrip("/")) if prefix.strip("/") else self.root
        if not p.is_dir():
            return []
        return sorted(c.name for c in p.iterdir() if not c.name.endswith(".tmp"))

    def delete(self, path: str) -> None:
        _safe_join(self.root, path).unlink(missing_ok=True)

    def _blob(self, sha: str) -> Path:
        if not sha.isalnum():
            raise ValueError("bad blob id")
        return self.root / "blobs" / sha

    def has_blob(self, sha: str) -> bool:
        return self._blob(sha).is_file()

    def put_blob(self, sha: str, data: bytes, display_name: str) -> None:
        self.write(f"blobs/{sha}", data)

    def get_blob(self, sha: str) -> Optional[bytes]:
        p = self._blob(sha)
        return p.read_bytes() if p.is_file() else None

    def rename_blob(self, sha: str, display_name: str) -> None:
        return None

    def delete_blob(self, sha: str) -> None:
        self._blob(sha).unlink(missing_ok=True)

    def list_blobs(self) -> List[str]:
        return self.list("blobs")
