# DiskSweep

A local system storage scanner & cleaner for Windows that scans your drives and lets you review and delete **cache**, **temporary files**, **duplicate photos** (with live thumbnails), and **documents** (including duplicate documents) from one place in a few clicks.

## Download (Windows)

Get the ready-to-run standalone executable — no Python required:

1. Go to the **[Latest Release](https://github.com/ansh1501100-rgb/disk-sweep/releases/latest)** (or click **[Direct Download: `DiskSweep.exe`](https://github.com/ansh1501100-rgb/disk-sweep/releases/latest/download/DiskSweep.exe)**, ~27 MB).
2. Double-click **`DiskSweep.exe`** to launch.
3. If Windows SmartScreen warns about an unrecognized app, click **More info** → **Run anyway**.

## Features
- **All-Drive Discovery**: Detects all accessible drives (`C:\`, `D:\`, removable drives) with live disk usage bars, plus optional custom folder targeting.
- **Quick Scan & Full System Scan**: Quick Scan targets user folders, AppData caches, Windows Temp, Pictures, Documents, Downloads, and secondary drives; Full System Scan walks all selected drives while protecting OS-critical folders.
- **Smart Categorization**:
  - **Cache**: Browser, GPU/shader, package manager (`pip`, `npm`, `uv`, `NuGet`, `Gradle`), Windows Update downloads, and thumbnail caches.
  - **Temporary Files**: `.tmp`, `.temp`, `.bak`, `.old`, `.dmp`, partial downloads, Office lock files (`~$*`), and large logs.
  - **Duplicate Photos**: Fast 3-stage exact hashing (size -> partial head/tail -> SHA-256) plus optional perceptual similarity (`dHash`), grouped with thumbnails and smart "Keep Original" suggestions.
  - **Documents**: Lists all documents with size/name/date sorting, search, and a "Duplicates Only" filter + smart duplicate selection.
- **Safe Cleanup in Few Clicks**: One-click presets ("All Safe Junk", "Smart-Select Duplicate Photos", "Smart-Select Duplicate Docs"), Recycle Bin deletion by default (recoverable), and optional permanent delete.

## Run
```powershell
git clone https://github.com/ansh1501100-rgb/disk-sweep.git
cd disk-sweep
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py
```
