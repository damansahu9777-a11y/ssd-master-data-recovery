"""Headless GUI smoke test: launches MainWindow, loads scan results, and saves screenshot."""

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from scripts.create_test_images import build_deleted_ntfs_gpt_image
from ssd_recovery.disk_io import inspect_image_file
from ssd_recovery.engine import RecoveryScanner
from ssd_recovery.gui import MainWindow
from ssd_recovery.models import ScanMode


def test_gui_loads_results_and_renders(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "gui_test.db"
    img_path = build_deleted_ntfs_gpt_image(tmp_path / "gui_sim.img")

    win = MainWindow(db_path=db_path)
    disk = inspect_image_file(img_path)
    win.disks.insert(0, disk)
    win._populate_drives_table()
    win.drives_table.selectRow(0)

    scanner = RecoveryScanner(win.db)
    sid = scanner.scan(disk, ScanMode.DEEP)
    win.current_session_id = sid
    win._load_session_results(sid)
    win.show()
    app.processEvents()

    assert win.files_table.rowCount() >= 4
    assert win.parts_table.rowCount() >= 1
    assert win.kpi_labels["files"].text() != "0"

    # Save screenshot for visual verification
    shot = Path("/home/antigravity/ssd_master_recovery/test_artifacts/gui_screenshot.png")
    shot.parent.mkdir(parents=True, exist_ok=True)
    win.grab().save(str(shot))
    assert shot.is_file() and shot.stat().st_size > 10_000
    win.close()
