"""Fast storage scanner and exact/perceptual duplicate detector."""

from __future__ import annotations

import hashlib
import os
import stat
import threading
import time
import uuid
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from PIL import Image, ImageOps

from .classifier import COPY_NAME_RE, classify_file, is_protected_dir
from .drives import get_quick_scan_roots, list_system_drives

PARTIAL_CHUNK_BYTES = 16 * 1024
HASH_READ_BYTES = 256 * 1024
REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


@dataclass(slots=True)
class FileItem:
    path: str
    name: str
    size: int
    mtime: float
    category: str  # "cache" | "temp" | "photo" | "document"
    ext: str
    duplicate_group_id: str | None = None
    is_keeper: bool = False
    match_type: str | None = None  # "exact" | "similar" | None
    width: int | None = None
    height: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class DuplicateGroup:
    group_id: str
    kind: str  # "photo" | "document"
    match_type: str  # "exact" | "similar"
    items: list[FileItem]
    reclaimable_bytes: int


@dataclass
class ScanProgress:
    scan_id: str
    status: str = "running"  # "running" | "done" | "cancelled" | "error"
    phase: str = "walking"  # "walking" | "hashing_photos" | "similar_photos" | "hashing_docs" | "done"
    scanned_files: int = 0
    scanned_dirs: int = 0
    bytes_scanned: int = 0
    current_path: str = ""
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    error: str | None = None
    roots: list[str] = field(default_factory=list)
    mode: str = "quick"
    include_similar_photos: bool = False


class ScanResult:
    """Thread-safe container for one scan's results and live progress."""

    def __init__(self, progress: ScanProgress) -> None:
        self.progress = progress
        self.cancel_event = threading.Event()
        self.lock = threading.Lock()
        self.cache_items: list[FileItem] = []
        self.temp_items: list[FileItem] = []
        self.photo_items: list[FileItem] = []
        self.document_items: list[FileItem] = []
        self.photo_groups: list[DuplicateGroup] = []
        self.doc_groups: list[DuplicateGroup] = []

    def summary(self) -> dict:
        with self.lock:
            cache_bytes = sum(i.size for i in self.cache_items)
            temp_bytes = sum(i.size for i in self.temp_items)
            dup_photo_files = sum(max(0, len(g.items) - 1) for g in self.photo_groups)
            dup_photo_total_files = sum(len(g.items) for g in self.photo_groups)
            dup_photo_bytes = sum(g.reclaimable_bytes for g in self.photo_groups)
            doc_bytes = sum(i.size for i in self.document_items)
            dup_doc_files = sum(max(0, len(g.items) - 1) for g in self.doc_groups)
            dup_doc_bytes = sum(g.reclaimable_bytes for g in self.doc_groups)
            reclaimable_bytes = cache_bytes + temp_bytes + dup_photo_bytes + dup_doc_bytes

            elapsed = (self.progress.finished_at or time.time()) - self.progress.started_at
            return {
                "scan_id": self.progress.scan_id,
                "status": self.progress.status,
                "phase": self.progress.phase,
                "scanned_files": self.progress.scanned_files,
                "scanned_dirs": self.progress.scanned_dirs,
                "bytes_scanned": self.progress.bytes_scanned,
                "current_path": self.progress.current_path,
                "elapsed_seconds": round(elapsed, 2),
                "error": self.progress.error,
                "roots": list(self.progress.roots),
                "mode": self.progress.mode,
                "include_similar_photos": self.progress.include_similar_photos,
                "counts": {
                    "cache": len(self.cache_items),
                    "temp": len(self.temp_items),
                    "duplicate_photos_groups": len(self.photo_groups),
                    "duplicate_photos_files": dup_photo_total_files,
                    "duplicate_photos_redundant": dup_photo_files,
                    "documents": len(self.document_items),
                    "duplicate_documents_groups": len(self.doc_groups),
                    "duplicate_documents_redundant": dup_doc_files,
                },
                "sizes": {
                    "cache": cache_bytes,
                    "temp": temp_bytes,
                    "duplicate_photos_reclaimable": dup_photo_bytes,
                    "documents": doc_bytes,
                    "duplicate_documents_reclaimable": dup_doc_bytes,
                    "total_reclaimable": reclaimable_bytes,
                },
            }

    def remove_paths(self, deleted_paths: set[str]) -> None:
        """Remove deleted paths from cached results and recompute duplicate groups."""
        norm_deleted = {os.path.normcase(os.path.normpath(p)) for p in deleted_paths}

        def keep(item: FileItem) -> bool:
            return os.path.normcase(os.path.normpath(item.path)) not in norm_deleted

        with self.lock:
            self.cache_items = [i for i in self.cache_items if keep(i)]
            self.temp_items = [i for i in self.temp_items if keep(i)]
            self.photo_items = [i for i in self.photo_items if keep(i)]
            self.document_items = [i for i in self.document_items if keep(i)]

            new_photo_groups: list[DuplicateGroup] = []
            for grp in self.photo_groups:
                rem = [i for i in grp.items if keep(i)]
                if len(rem) >= 2:
                    _assign_keeper(rem)
                    grp.items = rem
                    grp.reclaimable_bytes = sum(i.size for i in rem if not i.is_keeper)
                    new_photo_groups.append(grp)
                else:
                    for item in rem:
                        item.duplicate_group_id = None
                        item.is_keeper = False
                        item.match_type = None
            self.photo_groups = new_photo_groups

            new_doc_groups: list[DuplicateGroup] = []
            for grp in self.doc_groups:
                rem = [i for i in grp.items if keep(i)]
                if len(rem) >= 2:
                    _assign_keeper(rem)
                    grp.items = rem
                    grp.reclaimable_bytes = sum(i.size for i in rem if not i.is_keeper)
                    new_doc_groups.append(grp)
                else:
                    for item in rem:
                        item.duplicate_group_id = None
                        item.is_keeper = False
                        item.match_type = None
            self.doc_groups = new_doc_groups


def _is_reparse_or_symlink(entry: os.DirEntry) -> bool:
    try:
        if entry.is_symlink():
            return True
        st = entry.stat(follow_symlinks=False)
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(attrs & REPARSE_ATTR)
    except OSError:
        return True


def _partial_signature(path: str, size: int) -> bytes | None:
    try:
        with open(path, "rb") as fh:
            head = fh.read(PARTIAL_CHUNK_BYTES)
            if size <= PARTIAL_CHUNK_BYTES:
                return head
            tail_offset = max(0, size - PARTIAL_CHUNK_BYTES)
            fh.seek(tail_offset)
            tail = fh.read(PARTIAL_CHUNK_BYTES)
            return head + b"|" + tail
    except OSError:
        return None


def _full_sha256(path: str, cancel_event: threading.Event | None = None) -> str | None:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            while True:
                if cancel_event and cancel_event.is_set():
                    return None
                chunk = fh.read(HASH_READ_BYTES)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _compute_dhash_and_dims(path: str) -> tuple[int, int, int] | None:
    """Return (64-bit dhash, width, height) for an image, or None if unreadable."""
    try:
        with Image.open(path) as img:
            img = ImageOps.exif_transpose(img)
            w, h = img.size
            gray = img.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
            pixels = list(gray.getdata())
        bits = 0
        for row in range(8):
            row_start = row * 9
            for col in range(8):
                bits = (bits << 1) | (1 if pixels[row_start + col] > pixels[row_start + col + 1] else 0)
        return bits, w, h
    except Exception:
        return None


def _read_image_dims(path: str) -> tuple[int | None, int | None]:
    try:
        with Image.open(path) as img:
            return img.size
    except Exception:
        return None, None


def _keeper_sort_key(item: FileItem) -> tuple:
    norm = item.path.lower()
    is_copy_name = 1 if COPY_NAME_RE.search(item.name) else 0
    in_junk_folder = 1 if ("\\downloads\\" in norm or "\\temp\\" in norm or "\\tmp\\" in norm) else 0
    pixels = -((item.width or 0) * (item.height or 0))
    return (is_copy_name, in_junk_folder, pixels, item.mtime, len(item.path))


def _assign_keeper(items: list[FileItem]) -> None:
    items.sort(key=_keeper_sort_key)
    for idx, item in enumerate(items):
        item.is_keeper = idx == 0


def _find_exact_duplicates(
    items: list[FileItem],
    kind: str,
    cancel_event: threading.Event,
    progress: ScanProgress,
    populate_dims: bool = False,
) -> list[DuplicateGroup]:
    by_size: dict[int, list[FileItem]] = defaultdict(list)
    for item in items:
        if item.size > 0:
            by_size[item.size].append(item)

    size_candidates = [grp for grp in by_size.values() if len(grp) >= 2]
    if not size_candidates:
        return []

    by_partial: dict[tuple[int, bytes], list[FileItem]] = defaultdict(list)
    for grp in size_candidates:
        if cancel_event.is_set():
            return []
        for item in grp:
            progress.current_path = item.path
            sig = _partial_signature(item.path, item.size)
            if sig is not None:
                by_partial[(item.size, sig)].append(item)

    partial_candidates = [grp for grp in by_partial.values() if len(grp) >= 2]
    by_hash: dict[str, list[FileItem]] = defaultdict(list)
    for grp in partial_candidates:
        if cancel_event.is_set():
            return []
        for item in grp:
            progress.current_path = item.path
            digest = _full_sha256(item.path, cancel_event)
            if digest:
                by_hash[digest].append(item)

    groups: list[DuplicateGroup] = []
    for idx, grp in enumerate(by_hash.values(), start=1):
        if len(grp) < 2:
            continue
        group_id = f"{kind}-exact-{idx}"
        if populate_dims:
            for item in grp:
                if item.width is None:
                    item.width, item.height = _read_image_dims(item.path)
        for item in grp:
            item.duplicate_group_id = group_id
            item.match_type = "exact"
        _assign_keeper(grp)
        reclaimable = sum(i.size for i in grp if not i.is_keeper)
        groups.append(
            DuplicateGroup(
                group_id=group_id,
                kind=kind,
                match_type="exact",
                items=grp,
                reclaimable_bytes=reclaimable,
            )
        )
    groups.sort(key=lambda g: g.reclaimable_bytes, reverse=True)
    return groups


def _find_similar_photos(
    photos: list[FileItem],
    existing_groups: list[DuplicateGroup],
    cancel_event: threading.Event,
    progress: ScanProgress,
    max_hamming: int = 5,
) -> list[DuplicateGroup]:
    """Find visually similar photos not already grouped as exact duplicates."""
    ungrouped = [p for p in photos if p.duplicate_group_id is None and p.size >= 5 * 1024]
    if len(ungrouped) < 2:
        return existing_groups

    hashed: list[tuple[FileItem, int, float]] = []
    for item in ungrouped:
        if cancel_event.is_set():
            return existing_groups
        progress.current_path = item.path
        res = _compute_dhash_and_dims(item.path)
        if res is None:
            continue
        dhash, w, h = res
        item.width = w
        item.height = h
        if w < 64 or h < 64:
            continue
        aspect = round(w / max(1, h), 2)
        hashed.append((item, dhash, aspect))

    # Bucket by coarse aspect ratio to keep comparisons fast
    buckets: dict[int, list[tuple[FileItem, int]]] = defaultdict(list)
    for item, dhash, aspect in hashed:
        buckets[round(aspect * 10)].append((item, dhash))

    used: set[str] = set()
    similar_groups: list[DuplicateGroup] = []
    group_counter = len(existing_groups)

    for bucket in buckets.values():
        n = len(bucket)
        if n < 2 or n > 1500:
            # Guard huge homogenous icon/screenshot buckets from O(n^2) spikes
            continue
        for i in range(n):
            if cancel_event.is_set():
                break
            item_a, hash_a = bucket[i]
            if item_a.path in used:
                continue
            cluster = [item_a]
            for j in range(i + 1, n):
                item_b, hash_b = bucket[j]
                if item_b.path in used:
                    continue
                if (hash_a ^ hash_b).bit_count() <= max_hamming:
                    cluster.append(item_b)
            if len(cluster) >= 2:
                group_counter += 1
                gid = f"photo-similar-{group_counter}"
                for item in cluster:
                    used.add(item.path)
                    item.duplicate_group_id = gid
                    item.match_type = "similar"
                _assign_keeper(cluster)
                reclaimable = sum(i.size for i in cluster if not i.is_keeper)
                similar_groups.append(
                    DuplicateGroup(
                        group_id=gid,
                        kind="photo",
                        match_type="similar",
                        items=cluster,
                        reclaimable_bytes=reclaimable,
                    )
                )

    combined = existing_groups + similar_groups
    combined.sort(key=lambda g: g.reclaimable_bytes, reverse=True)
    return combined


class ScanManager:
    """Manages active and completed scans in memory."""

    def __init__(self) -> None:
        self._scans: dict[str, ScanResult] = {}
        self._lock = threading.Lock()
        self._latest_scan_id: str | None = None

    def start_scan(
        self,
        roots: list[str] | None = None,
        mode: str = "quick",
        include_similar_photos: bool = False,
        on_done: Callable[[ScanResult], None] | None = None,
    ) -> ScanResult:
        resolved_roots = self._resolve_roots(roots, mode)
        scan_id = uuid.uuid4().hex[:12]
        progress = ScanProgress(
            scan_id=scan_id,
            roots=resolved_roots,
            mode=mode,
            include_similar_photos=include_similar_photos,
        )
        result = ScanResult(progress)
        with self._lock:
            self._scans[scan_id] = result
            self._latest_scan_id = scan_id

        t = threading.Thread(
            target=self._run_scan,
            args=(result, on_done),
            daemon=True,
            name=f"disksweep-scan-{scan_id}",
        )
        t.start()
        return result

    def _resolve_roots(self, roots: list[str] | None, mode: str) -> list[str]:
        if roots:
            cleaned: list[str] = []
            for r in roots:
                p = Path(r.strip())
                if p.exists() and p.is_dir():
                    cleaned.append(str(p))
            if cleaned:
                return cleaned
        if mode == "quick":
            quick = get_quick_scan_roots()
            if quick:
                return quick
        return [d.path for d in list_system_drives()]

    def get_scan(self, scan_id: str) -> ScanResult | None:
        with self._lock:
            if scan_id == "latest" and self._latest_scan_id:
                return self._scans.get(self._latest_scan_id)
            return self._scans.get(scan_id)

    def cancel_scan(self, scan_id: str) -> bool:
        scan = self.get_scan(scan_id)
        if not scan:
            return False
        scan.cancel_event.set()
        return True

    def remove_deleted_paths(self, deleted_paths: set[str]) -> None:
        with self._lock:
            scans = list(self._scans.values())
        for scan in scans:
            scan.remove_paths(deleted_paths)

    def _run_scan(self, result: ScanResult, on_done: Callable[[ScanResult], None] | None) -> None:
        prog = result.progress
        cancel = result.cancel_event
        seen_paths: set[str] = set()

        try:
            stack: list[str] = list(reversed(prog.roots))
            while stack and not cancel.is_set():
                current_dir = stack.pop()
                if is_protected_dir(current_dir):
                    continue
                prog.scanned_dirs += 1
                prog.current_path = current_dir

                try:
                    with os.scandir(current_dir) as it:
                        entries = list(it)
                except (PermissionError, FileNotFoundError, OSError):
                    continue

                for entry in entries:
                    if cancel.is_set():
                        break
                    try:
                        if _is_reparse_or_symlink(entry):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if not is_protected_dir(entry.path):
                                stack.append(entry.path)
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        norm_key = os.path.normcase(os.path.normpath(entry.path))
                        if norm_key in seen_paths:
                            continue
                        seen_paths.add(norm_key)

                        st = entry.stat(follow_symlinks=False)
                        size = st.st_size
                        prog.scanned_files += 1
                        prog.bytes_scanned += size

                        cat = classify_file(entry.path, size)
                        if not cat:
                            continue

                        _, ext = os.path.splitext(entry.name.lower())
                        item = FileItem(
                            path=entry.path,
                            name=entry.name,
                            size=size,
                            mtime=st.st_mtime,
                            category=cat,
                            ext=ext,
                        )
                        with result.lock:
                            if cat == "cache":
                                result.cache_items.append(item)
                            elif cat == "temp":
                                result.temp_items.append(item)
                            elif cat == "photo":
                                result.photo_items.append(item)
                            elif cat == "document":
                                result.document_items.append(item)
                    except (PermissionError, FileNotFoundError, OSError):
                        continue

            if not cancel.is_set():
                prog.phase = "hashing_photos"
                photo_groups = _find_exact_duplicates(
                    list(result.photo_items),
                    kind="photo",
                    cancel_event=cancel,
                    progress=prog,
                    populate_dims=True,
                )
                if prog.include_similar_photos and not cancel.is_set():
                    prog.phase = "similar_photos"
                    photo_groups = _find_similar_photos(
                        list(result.photo_items),
                        photo_groups,
                        cancel_event=cancel,
                        progress=prog,
                    )
                with result.lock:
                    result.photo_groups = photo_groups

            if not cancel.is_set():
                prog.phase = "hashing_docs"
                doc_groups = _find_exact_duplicates(
                    list(result.document_items),
                    kind="document",
                    cancel_event=cancel,
                    progress=prog,
                    populate_dims=False,
                )
                with result.lock:
                    result.doc_groups = doc_groups

            # Sort cache, temp, and documents largest-first for quick cleanup
            with result.lock:
                result.cache_items.sort(key=lambda x: x.size, reverse=True)
                result.temp_items.sort(key=lambda x: x.size, reverse=True)
                result.document_items.sort(key=lambda x: x.size, reverse=True)

            prog.phase = "done"
            prog.status = "cancelled" if cancel.is_set() else "done"
        except Exception as exc:
            prog.status = "error"
            prog.error = str(exc)
        finally:
            prog.finished_at = time.time()
            if on_done:
                on_done(result)
