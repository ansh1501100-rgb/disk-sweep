"""FastAPI web server for DiskSweep."""

from __future__ import annotations

import io
import os
import subprocess
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel

from .classifier import PHOTO_EXTENSIONS
from .deleter import delete_files
from .drives import get_quick_scan_roots, list_system_drives
from .scanner import FileItem, ScanManager

BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="DiskSweep", version="1.0.0")
scan_manager = ScanManager()

# Bounded in-memory thumbnail cache
_THUMB_CACHE: OrderedDict[str, bytes] = OrderedDict()
_THUMB_MAX = 400


class StartScanRequest(BaseModel):
    roots: list[str] | None = None
    mode: Literal["quick", "full"] = "quick"
    include_similar_photos: bool = False


class DeleteRequest(BaseModel):
    paths: list[str]
    permanent: bool = False


class RevealRequest(BaseModel):
    path: str


class SmartSelectRequest(BaseModel):
    preset: Literal[
        "safe_junk",
        "cache_all",
        "temp_all",
        "duplicate_photos_redundant",
        "duplicate_documents_redundant",
    ]


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def index() -> FileResponse:
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="UI not found")
    return FileResponse(index_file)


@app.get("/api/drives")
def api_drives() -> dict:
    drives = [d.to_dict() for d in list_system_drives()]
    return {
        "drives": drives,
        "quick_roots": get_quick_scan_roots(),
    }


@app.post("/api/scan/start")
def api_scan_start(req: StartScanRequest) -> dict:
    scan = scan_manager.start_scan(
        roots=req.roots,
        mode=req.mode,
        include_similar_photos=req.include_similar_photos,
    )
    return scan.summary()


@app.get("/api/scan/{scan_id}/status")
def api_scan_status(scan_id: str) -> dict:
    scan = scan_manager.get_scan(scan_id)
    if not scan:
        raise HTTPException(status_code=404, detail="Scan not found")
    return scan.summary()


@app.post("/api/scan/{scan_id}/cancel")
def api_scan_cancel(scan_id: str) -> dict:
    ok = scan_manager.cancel_scan(scan_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Scan not found")
    return {"cancelled": True}


def _sort_items(items: list[FileItem], sort: str) -> list[FileItem]:
    if sort == "size_asc":
        return sorted(items, key=lambda x: x.size)
    if sort == "name_asc":
        return sorted(items, key=lambda x: x.name.lower())
    if sort == "mtime_desc":
        return sorted(items, key=lambda x: x.mtime, reverse=True)
    return sorted(items, key=lambda x: x.size, reverse=True)


@app.get("/api/scan/{scan_id}/items")
def api_scan_items(
    scan_id: str,
    category: Literal["cache", "temp", "duplicate_photos", "documents", "duplicate_documents"] = "cache",
    search: str = "",
    sort: Literal["size_desc", "size_asc", "name_asc", "mtime_desc"] = "size_desc",
    ext_filter: str = "",
    only_duplicates: bool = False,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
) -> dict:
    scan = scan_manager.get_scan(scan_id)
    if not scan:
        raise HTTPException(status_code=404, detail="Scan not found")

    q = search.strip().lower()
    ext_q = ext_filter.strip().lower()

    with scan.lock:
        if category in ("duplicate_photos", "duplicate_documents"):
            groups = scan.photo_groups if category == "duplicate_photos" else scan.doc_groups
            filtered_groups = []
            for grp in groups:
                if q and not any(q in i.name.lower() or q in i.path.lower() for i in grp.items):
                    continue
                if ext_q and not any(i.ext == ext_q for i in grp.items):
                    continue
                filtered_groups.append(
                    {
                        "group_id": grp.group_id,
                        "kind": grp.kind,
                        "match_type": grp.match_type,
                        "reclaimable_bytes": grp.reclaimable_bytes,
                        "items": [i.to_dict() for i in grp.items],
                    }
                )
            total_groups = len(filtered_groups)
            total_reclaimable = sum(g["reclaimable_bytes"] for g in filtered_groups)
            page_groups = filtered_groups[offset : offset + limit]
            return {
                "category": category,
                "total_groups": total_groups,
                "total_reclaimable_bytes": total_reclaimable,
                "offset": offset,
                "limit": limit,
                "groups": page_groups,
            }

        if category == "cache":
            source = list(scan.cache_items)
        elif category == "temp":
            source = list(scan.temp_items)
        else:
            source = list(scan.document_items)
            if only_duplicates:
                source = [i for i in source if i.duplicate_group_id is not None]

    if q:
        source = [i for i in source if q in i.name.lower() or q in i.path.lower()]
    if ext_q:
        source = [i for i in source if i.ext == ext_q]

    sorted_items = _sort_items(source, sort)
    total_count = len(sorted_items)
    total_bytes = sum(i.size for i in sorted_items)
    page = [i.to_dict() for i in sorted_items[offset : offset + limit]]

    return {
        "category": category,
        "total_count": total_count,
        "total_bytes": total_bytes,
        "offset": offset,
        "limit": limit,
        "items": page,
    }


@app.post("/api/scan/{scan_id}/smart-select")
def api_smart_select(scan_id: str, req: SmartSelectRequest) -> dict:
    scan = scan_manager.get_scan(scan_id)
    if not scan:
        raise HTTPException(status_code=404, detail="Scan not found")

    selected: list[FileItem] = []
    with scan.lock:
        if req.preset == "safe_junk":
            selected.extend(scan.cache_items)
            selected.extend(scan.temp_items)
        elif req.preset == "cache_all":
            selected.extend(scan.cache_items)
        elif req.preset == "temp_all":
            selected.extend(scan.temp_items)
        elif req.preset == "duplicate_photos_redundant":
            for grp in scan.photo_groups:
                selected.extend(i for i in grp.items if not i.is_keeper)
        elif req.preset == "duplicate_documents_redundant":
            for grp in scan.doc_groups:
                selected.extend(i for i in grp.items if not i.is_keeper)

    # Deduplicate by normalized path
    seen: set[str] = set()
    items: list[dict] = []
    total_bytes = 0
    for item in selected:
        key = os.path.normcase(os.path.normpath(item.path))
        if key not in seen:
            seen.add(key)
            items.append({"path": item.path, "size": item.size})
            total_bytes += item.size

    return {
        "preset": req.preset,
        "items": items,
        "count": len(items),
        "total_bytes": total_bytes,
    }


@app.get("/api/thumbnail")
def api_thumbnail(path: str = Query(...)) -> Response:
    norm = os.path.normpath(path)
    _, ext = os.path.splitext(norm.lower())
    if ext not in PHOTO_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Unsupported image extension")
    if not os.path.isfile(norm):
        raise HTTPException(status_code=404, detail="File not found")

    if norm in _THUMB_CACHE:
        _THUMB_CACHE.move_to_end(norm)
        return Response(content=_THUMB_CACHE[norm], media_type="image/jpeg")

    try:
        with Image.open(norm) as img:
            img = ImageOps.exif_transpose(img)
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            elif img.mode == "L":
                img = img.convert("RGB")
            img.thumbnail((280, 280), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=80)
            data = buf.getvalue()
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Cannot render thumbnail: {exc}") from exc

    _THUMB_CACHE[norm] = data
    if len(_THUMB_CACHE) > _THUMB_MAX:
        _THUMB_CACHE.popitem(last=False)

    return Response(content=data, media_type="image/jpeg")


@app.post("/api/reveal")
def api_reveal(req: RevealRequest) -> dict:
    norm = os.path.normpath(req.path)
    if not os.path.exists(norm):
        raise HTTPException(status_code=404, detail="File not found")
    if os.name == "nt":
        subprocess.Popen(["explorer", f"/select,{norm}"])
    return {"opened": True}


@app.post("/api/delete")
def api_delete(req: DeleteRequest) -> dict:
    if not req.paths:
        raise HTTPException(status_code=400, detail="No paths provided")
    report = delete_files(req.paths, permanent=req.permanent)
    if report.deleted_paths:
        scan_manager.remove_deleted_paths(set(report.deleted_paths))
    return report.to_dict()
