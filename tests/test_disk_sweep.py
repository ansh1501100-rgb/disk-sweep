"""Tests for DiskSweep storage scanner, duplicate detector, deleter, and API."""

from __future__ import annotations

import os
import time
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from disk_sweep.app import app
from disk_sweep.classifier import classify_file, is_protected_dir, is_protected_file
from disk_sweep.deleter import delete_files
from disk_sweep.drives import list_system_drives
from disk_sweep.scanner import ScanManager


def _make_photo(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (120, 120)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, color=color)
    # Draw a deterministic diagonal pattern so dHash has non-zero gradients
    for i in range(min(size)):
        img.putpixel((i, i), (255 - color[0], 255 - color[1], 255 - color[2]))
    img.save(path, format="PNG")


def test_classifier_rules():
    assert classify_file(r"C:\Users\Test\AppData\Local\Google\Chrome\Cache\data_1", 1024) == "cache"
    assert classify_file(r"C:\Users\Test\AppData\Local\Temp\installer.tmp", 512) == "temp"
    assert classify_file(r"C:\Users\Test\Pictures\vacation.jpg", 2048) == "photo"
    assert classify_file(r"C:\Users\Test\Documents\report.pdf", 4096) == "document"
    assert classify_file(r"C:\Windows\System32\kernel32.dll", 100000) is None
    assert is_protected_dir(r"C:\Windows\System32") is True
    assert is_protected_file(r"C:\pagefile.sys") is True


def test_list_system_drives():
    drives = list_system_drives()
    assert len(drives) >= 1
    assert all(d.total_bytes > 0 for d in drives)


def test_scan_and_dedup_and_delete():
    import shutil
    import tempfile

    sandbox = Path(tempfile.mkdtemp(prefix="disksweep_test_", dir=Path(__file__).resolve().parent))
    try:
        # Create cache, temp, duplicate photos, similar photos, duplicate docs, unique doc
        cache_file = sandbox / "App" / "Cache" / "f_0001"
        cache_file.parent.mkdir(parents=True)
        cache_file.write_bytes(b"c" * 1024)

        temp_file = sandbox / "scratch.tmp"
        temp_file.write_bytes(b"t" * 2048)

        photo_orig = sandbox / "Pictures" / "beach.png"
        photo_copy = sandbox / "Downloads" / "beach (1).png"
        _make_photo(photo_orig, (30, 120, 200), (160, 160))
        photo_copy.parent.mkdir(parents=True, exist_ok=True)
        photo_copy.write_bytes(photo_orig.read_bytes())

        photo_similar = sandbox / "Pictures" / "beach_resized.png"
        _make_photo(photo_similar, (30, 120, 200), (80, 80))

        doc_a = sandbox / "Documents" / "tax.pdf"
        doc_b = sandbox / "Downloads" / "tax - Copy.pdf"
        doc_unique = sandbox / "Documents" / "notes.txt"
        doc_a.parent.mkdir(parents=True, exist_ok=True)
        doc_a.write_bytes(b"%PDF-1.4 identical content" * 20)
        doc_b.write_bytes(doc_a.read_bytes())
        doc_unique.write_text("unique notes", encoding="utf-8")

        mgr = ScanManager()
        scan = mgr.start_scan(roots=[str(sandbox)], mode="full", include_similar_photos=True)

        deadline = time.time() + 10
        while scan.progress.status == "running" and time.time() < deadline:
            time.sleep(0.05)

        summary = scan.summary()
        assert summary["status"] == "done"
        assert summary["counts"]["cache"] == 1
        assert summary["counts"]["temp"] == 1
        assert summary["counts"]["duplicate_photos_groups"] >= 1
        assert summary["counts"]["documents"] == 3
        assert summary["counts"]["duplicate_documents_groups"] == 1

        # Keeper heuristic should keep Pictures/beach.png over Downloads/beach (1).png
        exact_photo_group = next(g for g in scan.photo_groups if g.match_type == "exact")
        keepers = [i for i in exact_photo_group.items if i.is_keeper]
        assert len(keepers) == 1
        assert os.path.normpath(keepers[0].path) == os.path.normpath(str(photo_orig))

        # Delete redundant photo copy and temp file permanently inside sandbox
        report = delete_files([str(photo_copy), str(temp_file), r"C:\Windows\System32\cmd.exe"], permanent=True)
        assert report.deleted_count == 2
        assert not photo_copy.exists()
        assert not temp_file.exists()
        assert len(report.failed) == 1
        assert "Protected" in report.failed[0].error

        scan.remove_paths(set(report.deleted_paths))
        updated = scan.summary()
        assert updated["counts"]["temp"] == 0
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


def test_fastapi_endpoints(tmp_path: Path):
    (tmp_path / "old.bak").write_bytes(b"backup" * 100)
    client = TestClient(app)

    drives_res = client.get("/api/drives")
    assert drives_res.status_code == 200
    assert len(drives_res.json()["drives"]) >= 1

    start_res = client.post("/api/scan/start", json={"roots": [str(tmp_path)], "mode": "full"})
    assert start_res.status_code == 200
    scan_id = start_res.json()["scan_id"]

    for _ in range(100):
        st = client.get(f"/api/scan/{scan_id}/status").json()
        if st["status"] != "running":
            break
        time.sleep(0.05)

    assert st["status"] == "done"
    assert st["counts"]["temp"] == 1

    items_res = client.get(f"/api/scan/{scan_id}/items?category=temp")
    assert items_res.status_code == 200
    assert items_res.json()["total_count"] == 1

    smart_res = client.post(f"/api/scan/{scan_id}/smart-select", json={"preset": "safe_junk"})
    assert smart_res.status_code == 200
    assert smart_res.json()["count"] == 1

    del_res = client.post(
        "/api/delete",
        json={"paths": [smart_res.json()["items"][0]["path"]], "permanent": True},
    )
    assert del_res.status_code == 200
    assert del_res.json()["deleted_count"] == 1
