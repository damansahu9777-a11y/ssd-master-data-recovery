# Partition Data Recovery — EaseUS-Style Professional Edition (`v4.0.0`)

**Professional, strictly read-only Windows 10/11 SSD & HDD Partition & File Recovery Software** combining an **EaseUS-style streamlined workflow** with a deep Python 3 + PySide6 + SQLite + C++17 recovery engine.

Engineered for **deleted, formatted, repartitioned, or Windows-reinstalled 256 GB external USB SSDs** — featuring one-click device & location cards, unified auto scanning (`Quick → Lost Partitions → $Recycle.Bin → RAW Carving`), Windows `$Recycle.Bin` (`$I`/`$R`) name/folder restoration, thumbnail grid gallery browsing, safe destination-copy header repair, and honest SSD TRIM (`0x00`) reporting.

---

## ⚠️ Critical Safety Guarantees (Read First)

1. **NEVER format, initialize, or create a new partition** on your source SSD.
2. **NEVER run `CHKDSK`** or automatic Windows repair on the source SSD.
3. **ALWAYS recover files and disk images to a DIFFERENT physical drive** (`safety.py` blocks writing onto the same physical device).
4. **Source disks open strictly read-only** (`GENERIC_READ` only on Windows `\\.\PhysicalDriveN`, `"rb"` on raw disk images and Linux devices).
5. **Non-destructive recovery writer & safe header repair:** Existing destination files are never overwritten; header repair operates strictly on recovered destination copies (never touching the source SSD).
6. **SSD TRIM Reality:** If Windows or the SSD firmware controller has executed TRIM/DEALLOCATE on deleted space, those sectors read back as zeros (`0x00`) and **cannot be recovered by any software**. This tool labels them honestly as `TRIM-Zeroed`.

---

## EaseUS-Style Workflow & Key Capabilities (`v4.0.0`)

- **Devices & Drives Launcher (`Dashboard`):** Interactive visual drive cards with one-click **`🔍 Scan for Lost Data`** (`ScanMode.UNIFIED`) and **`💾 Image`**, plus quick Location Shortcut Cards (**Recycle Bin**, **Lost Partitions**, **Full Disk Deep Scan**, **Scan History**).
- **Unified Auto Scan (`Quick → Deep` Seamlessly):** Instantly parses existing/deleted NTFS (`$MFT` + `$I30` + `$Recycle.Bin` `$I`/`$R`), FAT32, and exFAT files first so results appear right away, then sweeps for Lost Partitions, Orphaned `$MFT`, and 35 RAW signatures in the background with live progress refresh, Pause/Resume/Stop, and SQLite checkpoints.
- **EaseUS 3-Pane Workspace:**
  - **Left Explorer Tabs (`📁 Path` | `🏷️ Type`):** Virtual buckets (`All Found Files`, `Deleted Files`, `Recycle Bin ($I/$R)`, `Lost Partitions`, `RAW Carved Files`, `Existing Files`), Folder Tree, and 9 File Type categories (`Images`, `Videos`, `Documents`, `Audio`, `Archives`, `Emails`, `Databases`, `Executables`, `Other Files`).
  - **Center Browser:** Search, 6 sort modes, **List / Thumbnail Grid View toggle**, quick Location Pills, Size (`<1MB`, `1–10MB`, `>10MB`) & Date (`Today`, `7d`, `30d`) filters, and async photo thumbnail gallery rendering.
  - **Right Live Preview & Header Repair:** Read-only preview (`Media`, `Doc / Zip`, `Hex / Meta`) plus **`🔧 Check / Repair Header`** for damaged `JPG`, `PNG`, `ZIP`/`DOCX`/`XLSX`/`PPTX` (rebuilding missing Central Directory & EOCD), and `MP4`/`MOV` box verification.
  - **Sticky Bottom Action Bar:** Live selected count + byte size, quick destination check, auto-repair option, and one-click **`⬇ Recover`** CTA.
- **12-Page Suite Preserved:** Dashboard, Connected Drives (TRIM, Sector Size, USB Bridge notes, Resumable SHA-256 Disk Imager), Partition Manager, Lost Partitions (Historical Name, Drive Letter, Boundaries, Evidence-Based History or `Unknown`), File Types, File Paths, Quick Scan, Deep Scan, Scan History (Reopen + Resume), Recovery Center (5 modes), Settings (Dark/Light mode, block size, OS filter, Hindi manual), and About Software.

---

## Recovery Formats (Filesystem + 35 RAW Carving Rules)

- **Photos / Camera RAW / Design:** `JPG`, `JPEG`, `PNG`, `GIF`, `BMP`, `TIFF`, `WEBP`, `CR2`, `CR3`, `NEF`, `ARW`, `DNG`, `PSD`, `SVG`, `HEIC`
- **Videos:** `MP4`, `MOV`, `AVI`, `MKV`, `WEBM`, `WMV`, `3GP`, `M4V`, `MPG`
- **Documents:** `PDF`, `DOC`, `XLS`, `PPT`, `DOCX`, `XLSX`, `PPTX`, `RTF`, `TXT`, `CSV`, `XML`
- **Audio:** `MP3`, `WAV`, `AAC`, `FLAC`, `OGG`, `WMA`, `M4A`
- **Archives:** `ZIP`, `RAR` (v4/v5), `7Z`, `TAR`, `GZ`
- **Emails:** Outlook `PST`/`OST`, `EML` (MIME/Return-Path), `MBOX`, `VCF`
- **Databases & Executables:** `SQLite`, `DB`, `EXE`, `DLL` (strictly non-executed in preview)

---

## Windows 10/11 Installation

### Option 1: Setup Installer (`Partition_Data_Recovery_Setup.exe`)
1. Download `Partition_Data_Recovery_Setup.exe` from GitHub Releases (`v4.0.0`) onto a drive **other than your damaged SSD**.
2. Right-click `Partition_Data_Recovery_Setup.exe` → **Run as Administrator**.
3. Installs cleanly with a Desktop shortcut, Hindi User Manual, and Windows Uninstaller.

### Option 2: Portable Bundle / Source
- Run `Partition_Data_Recovery.exe` from `Partition_Data_Recovery_v4.0.0_Win64.zip` as Administrator, OR build locally using `build_windows.bat`.
- CLI check & unified scan: `python main.py --check-env` / `python main.py --scan-image path/to/ssd.img --mode unified`

---

## Verification Status & Test Results

Verified with `QT_QPA_PLATFORM=offscreen python3 -m pytest -v`: **32/32 tests passed** across 9 modules (`test_safety.py`, `test_parsers.py`, `test_carving.py`, `test_end_to_end.py`, `test_advanced_recovery.py`, `test_v2_features.py`, `test_gui_smoke.py`, `test_v3_edition.py`, `test_v4_easeus.py`), covering:
- Windows `$Recycle.Bin` `$I` (v1/v2) + `$R` reconstruction & `ScanMode.UNIFIED`
- Outlook `PST`, `EML`, `PSD`, `SVG`, `CR3`, `SQLite`, `PE`, `DOCX`/`XLSX`/`PPTX` carving + 64 KB SHA-256 deduplication
- Real header/container repair (missing JPEG `FF D9`, missing PNG `IEND`, stripped DOCX/ZIP Central Directory + EOCD rebuilt cleanly & verified with `zipfile.ZipFile` without touching source image SHA-256)
- EaseUS Dashboard drive cards, Path/Type tabs, Pill/Size/Date filters, Thumbnail Grid Gallery rendering, 12-page navigation, Pause/Stop/Resume checkpoints, and safety guards.

---

## Known Limitations

- **Hardware TRIM & Overwrites:** No software can recover SSD sectors zeroed by TRIM (`0x00`) or overwritten by subsequent OS/file writes.
- **Physical Disk Testing:** Real Windows `\\.\PhysicalDriveN` IOCTLs, USB bridge quirks, and hardware TRIM status require Administrator execution on physical Windows 10/11 hardware.
- **Video/RAW Header Repair Boundaries:** Truncated MP4 files missing their `moov` index atom are reported honestly as unrepairable without a reference stream; heavily fragmented RAW files without surviving Data Runs cannot be reconstructed by signature carving alone.

See [MANUAL_HINDI.md](MANUAL_HINDI.md) for the complete Hindi User Manual (उपयोगकर्ता पुस्तिका).
