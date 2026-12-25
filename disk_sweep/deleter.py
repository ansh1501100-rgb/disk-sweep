"""Safe file deletion (Recycle Bin by default, optional permanent delete)."""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from pathlib import Path

from send2trash import send2trash

from .classifier import is_protected_file


@dataclass(slots=True)
class DeleteFailure:
    path: str
    error: str


@dataclass(slots=True)
class DeleteReport:
    deleted_paths: list[str]
    deleted_count: int
    freed_bytes: int
    permanent: bool
    failed: list[DeleteFailure]

    def to_dict(self) -> dict:
        return {
            "deleted_paths": self.deleted_paths,
            "deleted_count": self.deleted_count,
            "freed_bytes": self.freed_bytes,
            "permanent": self.permanent,
            "failed": [asdict(f) for f in self.failed],
        }


def delete_files(paths: list[str], permanent: bool = False) -> DeleteReport:
    """Safely delete a batch of files after validating they are non-protected files."""
    deleted_paths: list[str] = []
    failed: list[DeleteFailure] = []
    freed_bytes = 0
    seen: set[str] = set()

    for raw_path in paths:
        norm = os.path.normpath(raw_path)
        key = os.path.normcase(norm)
        if key in seen:
            continue
        seen.add(key)

        if is_protected_file(norm):
            failed.append(DeleteFailure(path=norm, error="Protected system file cannot be deleted"))
            continue

        p = Path(norm)
        if not p.exists():
            failed.append(DeleteFailure(path=norm, error="File not found"))
            continue
        if p.is_dir() or p.is_symlink():
            failed.append(DeleteFailure(path=norm, error="Only regular files can be deleted"))
            continue

        try:
            size = p.stat().st_size
        except OSError:
            size = 0

        try:
            if permanent:
                os.remove(norm)
            else:
                send2trash(norm)
            deleted_paths.append(norm)
            freed_bytes += size
        except Exception as exc:
            failed.append(DeleteFailure(path=norm, error=str(exc)))

    return DeleteReport(
        deleted_paths=deleted_paths,
        deleted_count=len(deleted_paths),
        freed_bytes=freed_bytes,
        permanent=permanent,
        failed=failed,
    )
