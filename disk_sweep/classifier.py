"""File classification and OS safety rules for DiskSweep."""

from __future__ import annotations

import os
import re

# Critical OS/system directories that must never be scanned for deletion or deleted.
PROTECTED_DIR_FRAGMENTS = (
    "\\windows\\system32",
    "\\windows\\syswow64",
    "\\windows\\winsxs",
    "\\windows\\servicing",
    "\\windows\\boot",
    "\\windows\\assembly",
    "\\windows\\installer",
    "\\program files\\windowsapps",
    "\\$recycle.bin",
    "\\system volume information",
    "\\$sysreset",
    "\\recovery",
    "/proc",
    "/sys",
    "/dev",
)

PROTECTED_FILENAMES = {
    "pagefile.sys",
    "hiberfil.sys",
    "swapfile.sys",
    "dumpstack.log.tmp",
    "bootmgr",
    "bootnxt",
    "ntuser.dat",
    "ntuser.dat.log",
    "ntuser.dat.log1",
    "ntuser.dat.log2",
    "usrclass.dat",
    "desktop.ini",
}

CACHE_DIR_MARKERS = (
    "\\cache\\",
    "\\caches\\",
    "\\code cache\\",
    "\\gpucache\\",
    "\\dawncache\\",
    "\\shadercache\\",
    "\\d3dscache\\",
    "\\inetcache\\",
    "\\pip\\cache\\",
    "\\npm-cache\\",
    "\\_cacache\\",
    "\\uv\\cache\\",
    "\\nuget\\packages\\",
    "\\nuget\\v3-cache\\",
    "\\.gradle\\caches\\",
    "\\.cargo\\registry\\cache\\",
    "\\crashdumps\\",
    "\\softwaredistribution\\download\\",
    "\\microsoft\\windows\\explorer\\thumbcache",
    "\\service worker\\cachestorage\\",
    "\\indexeddb\\",
    "\\.cache\\",
    "/cache/",
    "/caches/",
    "/.cache/",
)

TEMP_DIR_MARKERS = (
    "\\temp\\",
    "\\tmp\\",
    "\\appdata\\local\\temp\\",
    "\\windows\\temp\\",
    "/tmp/",
)

CACHE_EXTENSIONS = {
    ".cache",
    ".etl",
}

CACHE_FILENAMES = {
    "thumbs.db",
    "ehthumbs.db",
    "ehthumbs_vista.db",
}

TEMP_EXTENSIONS = {
    ".tmp",
    ".temp",
    ".bak",
    ".old",
    ".dmp",
    ".mdmp",
    ".chk",
    ".crdownload",
    ".part",
    ".partial",
}

PHOTO_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".heic",
    ".heif",
    ".bmp",
    ".gif",
    ".tiff",
    ".tif",
    ".avif",
    ".raw",
    ".cr2",
    ".nef",
    ".arw",
    ".dng",
}

DOCUMENT_EXTENSIONS = {
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".txt",
    ".csv",
    ".odt",
    ".ods",
    ".odp",
    ".rtf",
    ".md",
    ".epub",
}

# Patterns indicating a file is likely a duplicate copy when choosing which copy to keep.
COPY_NAME_RE = re.compile(
    r"(?:\(\d+\)|[-_\s]copy\b|^copy\s+of\s+|\bduplicate\b)",
    re.IGNORECASE,
)


def normalize_lower(path: str) -> str:
    return os.path.normpath(path).lower()


def is_protected_dir(dir_path: str) -> bool:
    norm = normalize_lower(dir_path)
    # Match exact protected directory or any child inside it
    for frag in PROTECTED_DIR_FRAGMENTS:
        if norm.endswith(frag) or f"{frag}\\" in norm or f"{frag}/" in norm:
            return True
    # Also skip .git internals to avoid corrupting repositories
    base = os.path.basename(norm)
    if base == ".git":
        return True
    return False


def is_protected_file(file_path: str) -> bool:
    norm = normalize_lower(file_path)
    name = os.path.basename(norm)
    if name in PROTECTED_FILENAMES:
        return True
    parent = os.path.dirname(norm)
    return is_protected_dir(parent)


def classify_file(file_path: str, size_bytes: int) -> str | None:
    """Classify a file into 'cache', 'temp', 'photo', 'document', or None."""
    norm = normalize_lower(file_path)
    name = os.path.basename(norm)
    _, ext = os.path.splitext(name)

    if name in PROTECTED_FILENAMES:
        return None

    # Explicit temp extensions/prefixes first
    if name.startswith("~$") or ext in TEMP_EXTENSIONS:
        return "temp"

    # Cache files check (takes precedence over parent temp dir if explicitly a cache dir)
    if name in CACHE_FILENAMES or name.startswith("thumbcache_") or name.startswith("iconcache_"):
        return "cache"
    if ext in CACHE_EXTENSIONS:
        return "cache"
    if any(marker in norm for marker in CACHE_DIR_MARKERS):
        return "cache"

    # Files inside OS/user Temp directories
    if any(marker in norm for marker in TEMP_DIR_MARKERS):
        return "temp"

    # Large log files (> 1 MB) outside protected dirs can be treated as temp/log junk
    if ext == ".log" and size_bytes >= 1024 * 1024:
        return "temp"

    # Photos and Documents (skip tiny icon assets inside Program Files / AppData unless user-facing)
    if ext in PHOTO_EXTENSIONS:
        if "\\program files" in norm or "\\appdata\\local\\packages\\" in norm or "\\node_modules\\" in norm:
            return None
        return "photo"

    if ext in DOCUMENT_EXTENSIONS:
        if "\\program files" in norm or "\\windows\\" in norm or "\\node_modules\\" in norm:
            return None
        return "document"

    return None
