# SSD MASTER DATA RECOVERY

**Professional, strictly read-only Windows 10/11 SSD & HDD Data Recovery Software** built with Python 3, PySide6, SQLite, and an optional C++17 native block-scanning accelerator.

Designed specifically for scenarios such as an **accidentally deleted 256GB external SSD volume/partition** — searching for lost NTFS, FAT32, and exFAT partitions (including backup GPT headers and NTFS backup boot sectors), reconstructing original folder trees and deleted `$MFT`/directory entries, performing signature-based RAW file carving, and honestly flagging TRIM-erased (`0x00`) regions.

---

## ⚠️ Critical Safety Rules (Read First)

1. **NEVER format, initialize, or create a new partition** on your deleted 256GB SSD.
2. **NEVER run `CHKDSK`** or automatic Windows repair on the source SSD.
3. **ALWAYS recover files to a DIFFERENT physical drive** (the app blocks saving onto the same physical device).
4. **Source disks are opened strictly read-only** (`GENERIC_READ` only on Windows `\\.\PhysicalDriveN`, `"rb"` on images/Linux).
5. **Create a raw backup image (`.img`)** onto another drive before prolonged analysis when possible.
6. **SSD TRIM Reality:** If Windows or the SSD controller already executed TRIM/DEALLOCATE on deleted space, those sectors return all zeros (`0x00`) and **cannot be recovered by any software**. This tool honestly labels such files as `TRIM-Zeroed` (≤10% probability).

---

## Project Architecture

```text
ssd_master_recovery/
├── main.py                              # Entry point (PySide6 GUI + headless CLI)
├── requirements.txt                     # Python dependencies
├── ssd_master_recovery.spec             # PyInstaller spec (uac_admin=True)
├── build_windows.bat                    # One-click Windows .exe build script
├── build_native.sh                      # Native C++ library build script (Linux)
├── .github/workflows/build-windows.yml  # Automated Windows EXE build via CI
├── MANUAL_HINDI.md                      # Detailed Hindi User Manual (उपयोगकर्ता पुस्तिका)
├── native/
│   └── fast_scanner.cpp                 # C++17 multi-signature & zero/TRIM block scanner
├── ssd_recovery/
│   ├── models.py                        # Disk, Partition, File, DataRun, Scan models
│   ├── safety.py                        # Read-only lock, physical-disk check, non-overwrite
│   ├── database.py                      # Thread-safe SQLite store (WAL mode, indexed)
│   ├── logging_config.py                # Rotating file log + GUI log feed
│   ├── disk_io/
│   │   ├── base.py                      # Sector-aligned reader + bad-sector bisection
│   │   ├── image_reader.py              # Raw .img/.dd/.raw/.bin reader
│   │   ├── windows_disk.py              # Win32 CreateFileW GENERIC_READ + IOCTL + PowerShell
│   │   └── linux_disk.py                # Linux lsblk + /dev/* read-only reader
│   ├── imaging/
│   │   └── imager.py                    # Sector-by-sector backup imager + bad-sector map + SHA-256
│   ├── parsers/
│   │   ├── partition_table.py           # MBR / EBR / GPT + Backup GPT CRC32 recovery
│   │   ├── boot_sectors.py              # NTFS / FAT32 / exFAT primary & backup VBR validators
│   │   ├── ntfs_parser.py               # $MFT USA fixup, data runs, deleted records, folder trees
│   │   ├── fat32_parser.py              # BPB, FAT chains, LFN names, deleted (0xE5) entries
│   │   └── exfat_parser.py              # VBR, NoFatChain & chained, deleted (0x05) entries
│   ├── carving/
│   │   ├── native_accel.py              # ctypes loader for C++ DLL/SO + pure-Python fallback
│   │   ├── signatures.py                # Container-aware size finders (18+ formats)
│   │   └── carver.py                    # Chunked RAW carving + TRIM/zero ratio + dedup
│   ├── engine/
│   │   ├── scanner.py                   # Quick / Lost Partition / Deep Scan orchestrator
│   │   ├── recovery.py                  # Safe destination recovery + SHA-256 + folder restore
│   │   ├── preview.py                   # Photo (Pillow), video (optional ffmpeg), text, hex
│   │   └── reporter.py                  # HTML / JSON / CSV report exporter
│   └── gui/
│       ├── theme.py                     # Modern dark-mode QSS stylesheet
│       ├── workers.py                   # Non-blocking QThread workers
│       ├── dialogs.py                   # Safety notice, Disk Imaging wizard, Hindi guide
│       └── main_window.py               # Full dashboard, filters, tree, table, preview
├── scripts/
│   └── create_test_images.py            # Synthetic deleted-partition + mkfs test image builder
└── tests/                               # Automated pytest suite (11 tests)
```

---

## Installation & Running from Source (Windows 10/11)

```powershell
# 1. Install Python 3.10+ (64-bit) from https://www.python.org/downloads/
# 2. Open PowerShell as Administrator inside ssd_master_recovery/
python -m pip install --upgrade pip
pip install -r requirements.txt

# 3. Run the GUI (Administrator required to read \\.\PhysicalDriveN)
python main.py
```

Optional: Install **FFmpeg** on `PATH` to enable video frame thumbnail previews inside the Preview panel.

### Headless CLI Mode (Advanced / Disk Images)

```bash
# List connected disks
python main.py --list-disks

# Scan a raw disk image and export HTML report + recover files
python main.py --scan-image path/to/ssd.img --mode deep --report report.html --recover-to /other/drive/out
```

---

## Building the Windows `.exe`

> **Note:** PyInstaller cannot cross-compile a native Windows `.exe` directly from Linux. Build it on a Windows 10/11 machine (or via the included GitHub Actions workflow `.github/workflows/build-windows.yml`).

### Option A: Build on Windows 10/11

1. Double-click or run `build_windows.bat` inside the project folder.
2. It will install dependencies, compile `native\fast_scanner.dll` (if MinGW-w64 `g++` is installed — otherwise pure-Python fallback is used automatically), and run `pyinstaller --clean ssd_master_recovery.spec`.
3. Your standalone executable will be generated at:
   ```text
   dist\SSD_MASTER_DATA_RECOVERY.exe
   ```
4. Right-click `SSD_MASTER_DATA_RECOVERY.exe` → **Run as Administrator**.

### Option B: Build automatically with GitHub Actions

Push this folder to a GitHub repository; `.github/workflows/build-windows.yml` runs on `windows-latest`, compiles `fast_scanner.dll`, runs `pytest`, and publishes `SSD_MASTER_DATA_RECOVERY.exe` as a downloadable artifact.

---

## Supported File Types (Filesystem + RAW Carving)

- **Photos:** JPG, JPEG, PNG, GIF, BMP, TIFF, WebP, RAW/DNG/CR2/NEF/ARW (plus any extension via filesystem parsing)
- **Videos:** MP4, MOV, AVI, MKV (plus M4V/WebM/3GP/WMV via filesystem parsing)
- **Documents:** PDF, DOC, DOCX, XLS, XLSX, PPT, PPTX (OOXML ZIP containers automatically identified as `.docx`/`.xlsx`/`.pptx` rather than `.zip`!)
- **Audio:** MP3 (ID3v2 + MPEG frame sync), WAV, AAC (ADTS frame walk), FLAC
- **Archives:** ZIP, RAR (v4 & v5), 7Z
- **Folders:** Full original folder hierarchy recovered via NTFS `$MFT` parent chains, FAT32 directories/LFN, and exFAT directory entry sets.

---

## Verification Status (Honest Engineering Notes)

Verified on this Linux build environment (Python 3.12.16, PySide6 6.12.1, `g++` C++17):
- `python3 -m pytest -v`: **11/11 tests passed** (safety guardrails, real `mkfs.ntfs`/`mkfs.vfat`/`mkfs.exfat` boot sectors, deleted GPT + backup NTFS boot sector deduplication, C++ `libfast_scanner.so` zero-block & signature acceleration, all 18 carved file formats, exact byte-for-byte recovery, honest `TRIM-Zeroed` flagging, non-overwrite guarantee, bad-sector disk imaging + SHA-256 + map file, HTML/JSON/CSV report generation, and headless PySide6 GUI render).
- CLI pipeline verified end-to-end against `test_artifacts/deleted_ntfs_ssd.img`: 1 NTFS lost partition detected (no phantom backup duplicate), 22 files discovered, 21 recovered OK, 1 flagged `TRIM-Zeroed`, 0 failed.

Requires testing on a physical Windows 10/11 machine (cannot run inside a Linux VM):
- Live `\\.\PhysicalDriveN` Win32 `CreateFileW` / `DeviceIoControl` enumeration & reading against your actual 256GB external SSD.
- Compiling `native\fast_scanner.dll` and `dist\SSD_MASTER_DATA_RECOVERY.exe` via `build_windows.bat` or GitHub Actions.
- Live video frame extraction via `ffmpeg` (gracefully falls back to hex/container metadata when `ffmpeg` is absent).

See [MANUAL_HINDI.md](MANUAL_HINDI.md) for the complete Hindi user manual.
