"""System drive and common folder discovery for Windows (with cross-platform fallback)."""

from __future__ import annotations

import ctypes
import os
import shutil
import string
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(slots=True)
class DriveInfo:
    path: str
    label: str
    drive_type: str
    total_bytes: int
    used_bytes: int
    free_bytes: int
    used_percent: float

    def to_dict(self) -> dict:
        return asdict(self)


def _win_drive_type_name(drive_type_code: int) -> str:
    return {
        0: "Unknown",
        1: "No Root",
        2: "Removable",
        3: "Fixed",
        4: "Network",
        5: "CD-ROM",
        6: "RAM Disk",
    }.get(drive_type_code, "Unknown")


def _win_volume_label(root: str) -> str:
    try:
        buf = ctypes.create_unicode_buffer(261)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(root),
            buf,
            len(buf),
            None,
            None,
            None,
            None,
            0,
        )
        if ok and buf.value:
            return buf.value
    except Exception:
        pass
    return "Local Disk"


def list_system_drives() -> list[DriveInfo]:
    """Return all accessible storage drives on the system."""
    drives: list[DriveInfo] = []

    if os.name == "nt":
        try:
            bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        except Exception:
            bitmask = 0

        for idx, letter in enumerate(string.ascii_uppercase):
            if not (bitmask & (1 << idx)):
                continue
            root = f"{letter}:\\"
            try:
                dtype_code = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
            except Exception:
                dtype_code = 3
            dtype = _win_drive_type_name(dtype_code)
            # Skip optical drives with no media or unmounted roots; include Fixed, Removable, RAM Disk
            if dtype_code not in (2, 3, 6):
                continue
            try:
                usage = shutil.disk_usage(root)
            except OSError:
                continue
            label = _win_volume_label(root)
            pct = round((usage.used / usage.total) * 100, 1) if usage.total else 0.0
            drives.append(
                DriveInfo(
                    path=root,
                    label=f"{label} ({letter}:)",
                    drive_type=dtype,
                    total_bytes=usage.total,
                    used_bytes=usage.used,
                    free_bytes=usage.free,
                    used_percent=pct,
                )
            )
    else:
        usage = shutil.disk_usage("/")
        pct = round((usage.used / usage.total) * 100, 1) if usage.total else 0.0
        drives.append(
            DriveInfo(
                path="/",
                label="Root (/)",
                drive_type="Fixed",
                total_bytes=usage.total,
                used_bytes=usage.used,
                free_bytes=usage.free,
                used_percent=pct,
            )
        )

    return drives


def get_quick_scan_roots() -> list[str]:
    """Return high-signal user, cache, temp, and media roots for fast scans."""
    candidates: list[Path] = []
    home = Path.home()
    candidates.extend(
        [
            home / "Downloads",
            home / "Documents",
            home / "Pictures",
            home / "Desktop",
            home / "Videos",
            home / "OneDrive",
        ]
    )

    for env_var in ("TEMP", "TMP", "LOCALAPPDATA", "APPDATA"):
        val = os.environ.get(env_var)
        if val:
            candidates.append(Path(val))

    win_dir = os.environ.get("WINDIR", r"C:\Windows")
    candidates.extend(
        [
            Path(win_dir) / "Temp",
            Path(win_dir) / "SoftwareDistribution" / "Download",
        ]
    )

    # Include non-system drives fully in quick scan if they exist
    sys_drive = os.path.splitdrive(win_dir)[0].upper()
    for drv in list_system_drives():
        if os.path.splitdrive(drv.path)[0].upper() != sys_drive:
            candidates.append(Path(drv.path))

    # Deduplicate and drop nested children if parent is already included
    existing: list[Path] = []
    for p in candidates:
        try:
            resolved = p.resolve()
        except OSError:
            continue
        if resolved.exists() and resolved.is_dir():
            existing.append(resolved)

    unique_sorted = sorted(set(existing), key=lambda x: len(str(x)))
    roots: list[Path] = []
    for path in unique_sorted:
        if any(parent == path or parent in path.parents for parent in roots):
            continue
        roots.append(path)

    return [str(r) for r in roots]
