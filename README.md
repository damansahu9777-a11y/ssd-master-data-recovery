# Partition Data Recovery — Advanced Professional Edition (`v3.0.0`)

**Professional, strictly read-only Windows 10/11 SSD & HDD Partition & File Recovery Software** built with Python 3, PySide6, SQLite, and an optional C++17 native block-scanning accelerator.

Engineered for complex real-world SSD scenarios — including **deleted, formatted, repartitioned, or Windows-reinstalled 256 GB external USB SSDs** — locating lost **NTFS, FAT32, and exFAT** partitions (via MBR/EBR/GPT + Backup GPT CRC32 headers, primary/backup NTFS boot sectors, orphaned `$MFT` carving, and `$I30` directory indexes), reconstructing original filenames and folder hierarchies wherever metadata survives, carving 25+ file signatures, and honestly flagging TRIM-erased (`0x00`) regions.

---

## ⚠️ Critical Safety Guarantees (Read First)

1. **NEVER format, initialize, or create a new partition** on your source SSD.
2. **NEVER run `CHKDSK`** or automatic Windows repair on the source SSD.
3. **ALWAYS recover files and disk images to a DIFFERENT physical drive** (`safety.py` blocks writing onto the same physical device).
4. **Source disks open strictly read-only** (`GENERIC_READ` only on Windows `\\.\PhysicalDriveN`, `"rb"` on raw disk images and Linux devices).
5. **Non-destructive recovery writer:** Existing recovered files at the destination are never overwritten (automatic unique suffix numbering when names collide), and path-traversal is blocked.
6. **SSD TRIM Reality:** If Windows or the SSD firmware controller has executed TRIM/DEALLOCATE on deleted space, those sectors read back as zeros (`0x00`) and **cannot be recovered by any software**. This tool detects zeroed blocks and labels them honestly as `TRIM-Zeroed` rather than fabricating recovery percentages.

---

## Software Overview (12-Page Suite)

The `v3.0.0` desktop interface provides a clean top window bar (`Partition Data Recovery — Advanced Professional Edition`, `STRICT READ-ONLY` safety pill, Settings gear, and window controls) paired with a consistent 12-page left navigation sidebar:

1. **Dashboard** — Clean action hub for source drive selection, Quick Scan, Lost Partitions, Deep Scan, Recovery Center, and backup disk imaging.
2. **Connected Drives** — Full physical drive inspection: model, capacity, serial/interface, logical & physical sector sizes, USB bridge notes, Windows `FSCTL_QUERY_ALLOCATED_RANGES` / TRIM diagnostics, and resumable SHA-256 sector-by-sector imaging.
3. **Partition Manager** — Active, deleted, formatted, and overlapping partition map (scheme, FS type, start/end LBA, capacity, health notes).
4. **Lost Partitions** — Dedicated historical partition recovery panel displaying **Previous Partition Name**, **Previous Drive Letter** (only when surviving Windows path evidence exists, else `"Unknown"`), **Previous File System**, **Previous Partition Size**, **Start/End Sectors**, **Estimated Deletion/Formatting History** (strictly evidence-based timestamps, else `"Unknown"`), **Detected Files**, and **Recoverable Files**.
5. **File Types** — Expandable category inventory across **Images, Videos, Documents, Audio, Archives, Databases, Executables, and Other Files**, with direct filtering into the workspace.
6. **File Paths** — Original folder hierarchy explorer displaying **Original Folder Name**, **File Name**, **Original Path**, **Parent Folder**, **Size**, **File Type**, **Modified Date**, and **Recovery Status**.
7. **Quick Scan** & 8. **Deep Scan** — Three-panel resizable workspace:
   - **Left Panel:** Partition filter, expandable File Types, Hide Windows OS filter (personal data priority), Hide Duplicates toggle, Min Probability slider, and Folder Tree.
   - **Center Panel:** Search, 6 sort modes, visible selection buttons, and found files table with path, status, probability %, and modified date.
   - **Right Panel:** Safe in-memory **Live File Preview** (`Media`, `Doc / Zip`, `Hex / Meta`).
   - **Real-Time Telemetry & Checkpoints:** Live Scan Type, Disk, Partition, Scanned Bytes/Sectors, Found Files/Folders, Recoverable count, Elapsed Time, ETA, MB/s speed, plus **Pause / Resume / Stop / Save Session** controls.
9. **Scan History** — Reopen any completed SQLite session without re-scanning the disk, or resume interrupted/stopped deep scans from their saved byte offset checkpoint.
10. **Recovery Center** — Five targeted recovery modes (**Recover Selected**, **Recover All Checked**, **Recover By File Type**, **Recover By Folder**, **Recover By Partition**) with HTML/JSON/CSV report export.
11. **Settings** — Dark / Light theme toggle, configurable sequential scan block size (1 MB – 16 MB), Windows OS file filtering, duplicate carving suppression, and interactive Hindi User Manual dialog.
12. **About Software** — Engine diagnostics (C++17 native accelerator status, FFmpeg availability, safety policy, and SSD recovery workflow).

---

## Recovery Engine Architecture

```text
ssd_master_recovery/
├── main.py                              # Entry point (PySide6 GUI + headless CLI)
├── requirements.txt                     # Python dependencies (PySide6, Pillow, pytest)
├── ssd_master_recovery.spec             # PyInstaller spec -> Partition_Data_Recovery.exe (uac_admin=True)
├── build_windows.bat                    # One-click Windows .exe build script
├── build_native.sh                      # Native C++17 shared library build script (Linux)
├── installer/
│   └── setup.iss                        # Inno Setup 6 script -> Partition_Data_Recovery_Setup.exe
├── .github/workflows/build-windows.yml  # Automated Windows test + EXE + Setup.exe + GitHub Release CI
├── MANUAL_HINDI.md                      # Complete Hindi User Manual (उपयोगकर्ता पुस्तिका)
├── native/
│   └── fast_scanner.cpp                 # C++17 multi-signature & zero/TRIM block scanner
├── ssd_recovery/
│   ├── __init__.py                      # APP_NAME, APP_EDITION, APP_VERSION (3.0.0)
│   ├── models.py                        # DiskInfo, LostPartition, RecoverableFile, ScanProgress, Checkpoints
│   ├── safety.py                        # Read-only open enforcement, physical-disk guard, non-overwrite paths
│   ├── database.py                      # Thread-safe SQLite store (WAL mode, schema migrations, checkpoints)
│   ├── logging_config.py                # Rotating file logs
│   ├── disk_io/
│   │   ├── base.py                      # Sector-aligned reader + recursive bad-sector bisection
│   │   ├── image_reader.py              # Raw .img / .dd / .raw / .bin reader
│   │   ├── windows_disk.py              # Win32 CreateFileW GENERIC_READ + IOCTL + TRIM query + sector sizes
│   │   └── linux_disk.py                # Linux lsblk + /dev/* read-only reader
│   ├── imaging/
│   │   └── imager.py                    # Resumable sector-by-sector imager + bad-sector map + SHA-256
│   ├── parsers/
│   │   ├── partition_table.py           # MBR / EBR / GPT + Backup GPT CRC32 recovery
│   │   ├── boot_sectors.py              # NTFS / FAT32 / exFAT primary & backup VBR validators
│   │   ├── ntfs_parser.py               # $MFT USA fixup, multi-run Data Runs, deleted MFT, $I30 INDX indexes
│   │   ├── fat32_parser.py              # BPB, FAT chains, LFN names, deleted (0xE5) entries
│   │   └── exfat_parser.py              # VBR, NoFatChain & FAT-chained, deleted (0x05) entries
│   ├── carving/
│   │   ├── native_accel.py              # ctypes loader for C++ fast_scanner DLL/SO + pure-Python fallback
│   │   ├── signatures.py                # 25+ format signatures & container-aware end-offset validators
│   │   └── carver.py                    # Offset chunk carver + zero/TRIM detection + 64KB SHA-256 dedup
│   ├── engine/
│   │   ├── scanner.py                   # Quick / Lost Partition / Deep / Full Disk scan + pause/resume checkpoints
│   │   ├── recovery.py                  # Safe destination writer + SHA-256 + folder/type/partition restore
│   │   ├── preview.py                   # Read-only Media/PDF/DOCX/XLSX/PPTX/CSV/Audio/Archive/Hex preview
│   │   └── reporter.py                  # HTML / JSON / CSV report exporter
│   └── gui/
│       ├── logo.py                      # Crisp vector application logo renderer
│       ├── theme.py                     # Dark & Light QSS themes + top-bar & sidebar styling
│       ├── workers.py                   # Background QThread workers with pause/resume/cancel events
│       ├── dialogs.py                   # Safety notice, Resumable Disk Imager, Partition & Hindi Manual dialogs
│       └── main_window.py               # 12-page Partition Data Recovery desktop UI & 3-panel workspace
├── scripts/
│   └── create_test_images.py            # Synthetic deleted/formatted/repartitioned/fragmented image builder
└── tests/                               # Comprehensive automated pytest suite (28 tests)
```

---

## Live Preview Format Support

All previews operate strictly in memory on bounded sample buffers (`preview.py`). Potentially unsafe files such as Windows `.exe`/`.dll` binaries or scripts are **never executed** and display `"Preview Not Available - File Can Still Be Recovered"` alongside optional hex metadata.

- **Images:** JPG, JPEG, PNG, BMP, GIF, TIFF, WebP (plus RAW headers)
- **Documents:** PDF (text extraction via `pdftotext` when present + built-in zlib/literal PDF stream extractor fallback), DOCX, XLSX, PPTX (OOXML ZIP parser with resilient XML fallback for damaged documents), TXT, CSV, RTF, XML
- **Videos:** MP4, MOV, AVI, MKV, WMV, 3GP (frame thumbnail via `ffmpeg` if installed on `PATH`; otherwise container/hex metadata)
- **Audio:** MP3 (ID3/frame metadata), WAV (RIFF chunk/sample-rate inspector), FLAC, AAC
- **Archives:** ZIP, TAR, 7Z, RAR (in-memory member listing without extracting anything to disk)

---

## Windows 10/11 Installation

### Option 1: Install Using `Partition_Data_Recovery_Setup.exe` (Recommended)
1. Download `Partition_Data_Recovery_Setup.exe` from the **GitHub Releases** page (`v3.0.0`).
2. Right-click `Partition_Data_Recovery_Setup.exe` → **Run as Administrator**.
3. Follow the installer wizard (installs to `Program Files\Partition Data Recovery`, creates a Desktop shortcut, includes Hindi Manual, and adds a standard Windows Uninstaller).
4. Launch **Partition Data Recovery** as Administrator so Windows allows read-only `\\.\PhysicalDriveN` access.

### Option 2: Portable Bundle (`Partition_Data_Recovery.exe`)
Download `Partition_Data_Recovery_v3.0.0_Win64.zip` (or `Partition_Data_Recovery.exe`), extract it to a **different drive from your damaged SSD**, right-click `Partition_Data_Recovery.exe` → **Run as Administrator**.

### Option 3: Run or Build from Source (Windows 10/11)
```powershell
python -m pip install --upgrade pip
pip install -r requirements.txt
python main.py
```
Or run `build_windows.bat` to compile `native\fast_scanner.dll` (if MinGW-w64 `g++` is installed) and build `dist\Partition_Data_Recovery.exe` via `pyinstaller --clean ssd_master_recovery.spec`.

### Headless CLI Usage (Disk Images)
```bash
python main.py --check-env
python main.py --list-disks
python main.py --scan-image path/to/ssd.img --mode deep --report report.html --recover-to /other/drive/out
```

---

## Test Results & Verification

Verified with `QT_QPA_PLATFORM=offscreen python3 -m pytest -v`: **28/28 tests passed** across 8 test modules:
- `tests/test_safety.py` — read-only mode enforcement, same-physical-device recovery block, non-overwrite unique filenames, path-traversal prevention.
- `tests/test_parsers.py` — real `mkfs.ntfs` / `mkfs.vfat` / `mkfs.exfat` filesystem parsing + deleted NTFS backup boot sector recovery.
- `tests/test_carving.py` — native C++ `libfast_scanner.so` zero/TRIM detection & signature carving across requested media/doc/archive types.
- `tests/test_end_to_end.py` — deleted partition pipeline & bad-sector disk imaging.
- `tests/test_advanced_recovery.py` — Backup GPT CRC32 recovery, orphaned `$MFT` carving without boot sectors, fragmented multi-run NTFS files, FAT32 LFN + `0xE5`, exFAT `NoFatChain` + `0x05`, bad-sector partial recovery flagging.
- `tests/test_v2_features.py` — Windows OS filter (`Hide Windows OS files`), repartitioned 256 GB SSD test scenario, resumable SHA-256 disk imaging, `.wmv`/`.3gp`/`.ogg` carving, TRIM check & theme toggle.
- `tests/test_gui_smoke.py` & `tests/test_v3_edition.py` — `.sqlite`/`.exe`/`.rtf`/`.xml`/`.tar` carving + 64KB SHA-256 deduplication, 9-format read-only live preview safety, NTFS `$I30` `INDX` deleted directory index recovery, stop/checkpoint/resume scan with SHA-256 byte-exact hash comparison, and 12-page/3-panel GUI rendering.

---

## Known Limitations

- **Hardware / Firmware TRIM & Overwrites:** No software can recover SSD sectors erased by hardware TRIM (`0x00`) or overwritten by subsequent partition creation / Windows installation.
- **Physical Disk Testing Scope:** Live Windows `\\.\PhysicalDriveN` access, `FSCTL_QUERY_ALLOCATED_RANGES` TRIM queries, and USB-to-SATA bridge quirks require execution as Administrator on real Windows 10/11 hardware (synthetic raw images + Linux `mkfs` volumes were verified in CI/VM).
- **RAW Carved Files & Heavy Fragmentation:** When filesystem metadata (`$MFT`, `$I30`, FAT, exFAT) is wiped, RAW carving recovers contiguous files under `RAW_Carved/` with reconstructed filenames rather than original names/timestamps; heavily fragmented RAW files without surviving Data Runs cannot be reassembled sequentially by signature alone.
- **Video Thumbnails:** Video preview frame thumbnails depend on `ffmpeg` being available on `PATH`; if absent, container/hex preview and full video recovery still work normally.

See [MANUAL_HINDI.md](MANUAL_HINDI.md) for the complete Hindi User Manual (उपयोगकर्ता पुस्तिका).
