"""SSD MASTER DATA RECOVERY - Main application entry point (GUI + CLI helpers)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ssd_recovery import APP_NAME, APP_ORG, APP_VERSION
from ssd_recovery.database import RecoveryDatabase
from ssd_recovery.disk_io import enumerate_disks, inspect_image_file
from ssd_recovery.engine import (
    RecoveryScanner,
    RecoveryWriter,
    export_html_report,
    export_json_report,
)
from ssd_recovery.logging_config import setup_logging
from ssd_recovery.models import ScanMode, format_bytes


def check_environment() -> int:
    import platform
    import shutil
    import sqlite3
    from ssd_recovery.carving.native_accel import get_native_scanner
    from ssd_recovery.safety import is_admin

    print(f"=== {APP_NAME} v{APP_VERSION} — Environment Check ===")
    print(f"OS           : {platform.platform()}")
    print(f"Python       : {sys.version.split()[0]} ({sys.executable})")
    print(f"SQLite       : {sqlite3.sqlite_version}")
    print(f"Admin / Root : {'YES' if is_admin() else 'NO (Run as Administrator on Windows for PhysicalDrive access)'}")

    for mod in ("PySide6", "PIL"):
        try:
            __import__(mod)
            print(f"{mod:<13}: OK")
        except ImportError:
            print(f"{mod:<13}: MISSING (pip install -r requirements.txt)")

    ns = get_native_scanner()
    print(f"C++ Scanner  : {'ACTIVE (' + ns.library_path + ')' if ns.available else 'Python fallback (optional DLL/SO not found)'}")
    ffmpeg_path = shutil.which("ffmpeg")
    print(f"FFmpeg       : {'OK (' + ffmpeg_path + ')' if ffmpeg_path else 'Not installed (optional, for video frame previews)'}")

    disks = enumerate_disks()
    print(f"Disks Found  : {len(disks)}")
    for d in disks:
        print(f"  - {d.device_id} | {d.model} | {d.media_type} | {d.interface} | {format_bytes(d.size_bytes)}")
    return 0


def run_cli(args: argparse.Namespace) -> int:
    setup_logging()
    if args.check_env:
        return check_environment()
    if args.list_disks:
        disks = enumerate_disks()
        if not disks:
            print("No physical disks detected (run as Administrator on Windows).")
            return 0
        for d in disks:
            print(f"{d.device_id} | {d.model} | {d.media_type} | {d.interface} | {format_bytes(d.size_bytes)}")
        return 0

    if args.scan_image:
        img = inspect_image_file(args.scan_image)
        mode = ScanMode(args.mode)
        db = RecoveryDatabase(args.db)
        try:
            scanner = RecoveryScanner(db)
            sid = scanner.scan(
                img,
                mode,
                progress_cb=lambda p: print(
                    f"\r[{p.phase}] {p.percent:5.1f}% | {p.found_files} files | {p.found_partitions} parts",
                    end="",
                    flush=True,
                ),
            )
            print()
            summary = db.get_session_summary(sid)
            print(f"Session #{sid} complete: {summary.total_files_found} files, {summary.lost_partitions_count} partition(s), zeroed={summary.zeroed_ratio*100:.1f}%")
            if args.report:
                out = export_json_report(db, sid, args.report) if args.report.lower().endswith(".json") else export_html_report(db, sid, args.report)
                print(f"Report written: {out}")
            if args.recover_to:
                files = db.query_files(sid, min_probability=args.min_prob, hide_os_files=args.hide_os)
                writer = RecoveryWriter(db)
                res = writer.recover_files(sid, img, files, args.recover_to)
                print(f"Recovered OK: {res.recovered_ok}, partial/zeroed: {res.recovered_partial}, failed: {res.skipped_or_failed}")
            return 0
        finally:
            db.close()
    return 0


def run_gui(db_path: str | None = None) -> int:
    setup_logging()
    from PySide6.QtWidgets import QApplication
    from ssd_recovery.gui import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setOrganizationName(APP_ORG)

    win = MainWindow(db_path=db_path)
    win.show()
    return app.exec()


def main() -> int:
    parser = argparse.ArgumentParser(description=f"{APP_NAME} v{APP_VERSION}")
    parser.add_argument("--check-env", action="store_true", help="Check Python, GUI, C++ scanner, Admin status, and disks")
    parser.add_argument("--list-disks", action="store_true", help="List detected physical disks and exit")
    parser.add_argument("--scan-image", type=str, help="Headless read-only scan of a raw disk image (.img/.dd)")
    parser.add_argument("--mode", choices=["unified", "quick", "lost_partition", "deep", "full_disk"], default="deep")
    parser.add_argument("--hide-os", action="store_true", help="Exclude Windows OS/system files during CLI recovery")
    parser.add_argument("--db", type=str, default=None, help="Custom SQLite database path")
    parser.add_argument("--report", type=str, default=None, help="Export scan report (.html or .json)")
    parser.add_argument("--recover-to", type=str, default=None, help="Recover found files to target folder")
    parser.add_argument("--min-prob", type=int, default=0, help="Minimum recovery probability for CLI recovery")
    args = parser.parse_args()

    if args.check_env or args.list_disks or args.scan_image:
        return run_cli(args)
    return run_gui(db_path=args.db)


if __name__ == "__main__":
    raise SystemExit(main())
