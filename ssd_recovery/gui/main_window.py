"""Main PySide6 desktop GUI window for SSD MASTER DATA RECOVERY."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSlider,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..carving.native_accel import get_native_scanner
from ..database import RecoveryDatabase
from ..disk_io import check_trim_status, enumerate_disks, inspect_image_file
from ..engine import (
    PreviewData,
    export_csv_report,
    export_html_report,
    export_json_report,
)
from .. import APP_NAME, APP_VERSION
from ..logging_config import get_log_file_path, get_ui_log_handler
from ..models import (
    DiskInfo,
    LostPartition,
    RecoverableFile,
    RecoveryResult,
    ScanMode,
    ScanProgress,
    format_bytes,
)
from ..safety import is_admin, verify_safe_destination
from .dialogs import DiskImageDialog, HindiGuideDialog, show_safety_checklist_dialog
from .theme import get_stylesheet
from .workers import PreviewWorker, RecoveryWorker, ScanWorker

logger = logging.getLogger("ssd_recovery.gui")

PAGE_SIZE = 500


class MainWindow(QMainWindow):
    """Complete professional dark-mode desktop UI for SSD MASTER DATA RECOVERY."""

    def __init__(self, db_path: str | Path | None = None):
        super().__init__()
        self.db = RecoveryDatabase(db_path)
        self.disks: List[DiskInfo] = []
        self.selected_disk: Optional[DiskInfo] = None
        self.current_session_id: Optional[int] = None
        self.current_files: List[RecoverableFile] = []
        self.checked_file_ids: set[int] = set()
        self.current_category = "All"
        self.current_folder_filter = ""

        self.scan_worker: Optional[ScanWorker] = None
        self.recovery_worker: Optional[RecoveryWorker] = None
        self.preview_worker: Optional[PreviewWorker] = None

        self.current_theme = self.db.get_setting("theme", "dark") or "dark"
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION} — Read-Only Forensic Recovery")
        self.resize(1400, 880)
        self.setStyleSheet(get_stylesheet(self.current_theme))

        self._build_ui()
        self._connect_logs()
        self.refresh_disks()
        self._refresh_history_table()

        # Warn gently on Windows if not running as Administrator
        if sys.platform == "win32" and not is_admin():
            self._append_log("WARNING", "Not running as Administrator — PhysicalDrive access may fail.")

    # ── UI Construction ────────────────────────────────────────────────

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header Bar
        root.addWidget(self._build_header())

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(12, 8, 12, 8)
        body_layout.setSpacing(6)
        root.addWidget(body, 1)

        # Step-by-Step Guided Workflow Strip
        body_layout.addWidget(self._build_workflow_bar())

        # Safety Banner
        body_layout.addWidget(self._build_safety_banner())

        # KPI Dashboard Cards
        body_layout.addWidget(self._build_kpi_row())

        # Top Section: Connected Drives + Scan Controls
        top_split = QSplitter(Qt.Orientation.Vertical)
        drives_card = self._build_drives_section()
        top_split.addWidget(drives_card)

        # Middle Workspace: Left Sidebar | Center Tabs | Right Preview
        work_split = QSplitter(Qt.Orientation.Horizontal)
        work_split.addWidget(self._build_sidebar())
        work_split.addWidget(self._build_center_tabs())
        work_split.addWidget(self._build_preview_panel())
        work_split.setSizes([235, 885, 280])
        top_split.addWidget(work_split)
        top_split.setSizes([155, 555])

        body_layout.addWidget(top_split, 1)

        # Bottom Progress + Recovery Action Bar
        body_layout.addWidget(self._build_bottom_bar())

        self.statusBar().showMessage(
            f"Ready | Native C++ scanner: {'ACTIVE' if get_native_scanner().available else 'Python fallback'} | "
            f"Mode: STRICT READ-ONLY"
        )

    def _build_workflow_bar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("WorkflowBar")
        h = QHBoxLayout(bar)
        h.setContentsMargins(12, 4, 12, 4)
        lbl = QLabel(
            "WORKFLOW:   ① Select 256GB SSD   →   ② Create/Resume Backup Image (.img)   →   "
            "③ Lost Partition / Full Disk Scan   →   ④ Hide OS & Preview Personal Files   →   "
            "⑤ Recover to DIFFERENT Drive"
        )
        lbl.setObjectName("WorkflowText")
        h.addWidget(lbl)
        return bar

    def _build_header(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("HeaderBar")
        h = QHBoxLayout(bar)
        h.setContentsMargins(16, 10, 16, 10)

        title_box = QVBoxLayout()
        title_box.setSpacing(1)
        title = QLabel(f"🛡️ {APP_NAME}")
        title.setObjectName("AppTitle")
        sub = QLabel(f"Windows 10/11 SSD & HDD Recovery Suite • v{APP_VERSION} • Personal Data Priority • NTFS / FAT32 / exFAT / RAW")
        sub.setObjectName("AppSubtitle")
        title_box.addWidget(title)
        title_box.addWidget(sub)
        h.addLayout(title_box)
        h.addStretch()

        badge = QLabel("● STRICT READ-ONLY MODE")
        badge.setObjectName("ReadOnlyBadge")
        h.addWidget(badge)

        self.theme_btn = QPushButton("☀ Light" if self.current_theme == "dark" else "🌙 Dark")
        self.theme_btn.clicked.connect(self._toggle_theme)
        h.addWidget(self.theme_btn)

        hindi_btn = QPushButton("हिंदी गाइड")
        hindi_btn.clicked.connect(lambda: HindiGuideDialog(self).exec())
        h.addWidget(hindi_btn)

        report_btn = QPushButton("Export Report")
        report_btn.clicked.connect(self._export_report)
        h.addWidget(report_btn)
        return bar

    def _build_safety_banner(self) -> QWidget:
        banner = QFrame()
        banner.setObjectName("SafetyBanner")
        h = QHBoxLayout(banner)
        h.setContentsMargins(12, 6, 12, 6)
        lbl = QLabel(
            "⚠ SAFETY: Never format, initialize, or run CHKDSK on your deleted 256GB SSD. "
            "Always save recovered files to a DIFFERENT physical drive. TRIM-erased (0x00) blocks cannot be recovered."
        )
        lbl.setObjectName("SafetyBannerText")
        lbl.setWordWrap(True)
        h.addWidget(lbl)
        return banner

    def _build_kpi_row(self) -> QWidget:
        wrap = QWidget()
        h = QHBoxLayout(wrap)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        self.kpi_labels: Dict[str, QLabel] = {}
        cards = [
            ("drives", "Connected Drives", "0"),
            ("partitions", "Partitions Found", "0"),
            ("files", "Recoverable Files", "0"),
            ("good", "High Prob. (≥75%)", "0"),
            ("zeroed", "Zeroed / TRIM %", "0.0%"),
            ("bad", "Bad Sectors", "0"),
        ]
        for key, title, default in cards:
            card = QFrame()
            card.setObjectName("KpiCard")
            v = QVBoxLayout(card)
            v.setContentsMargins(12, 6, 12, 6)
            v.setSpacing(1)
            val = QLabel(default)
            val.setObjectName("KpiValue")
            lbl = QLabel(title)
            lbl.setObjectName("KpiLabel")
            v.addWidget(val)
            v.addWidget(lbl)
            h.addWidget(card, 1)
            self.kpi_labels[key] = val
        return wrap

    def _build_drives_section(self) -> QWidget:
        card = QFrame()
        card.setObjectName("Card")
        v = QVBoxLayout(card)
        v.setContentsMargins(10, 8, 10, 8)
        v.setSpacing(6)

        top = QHBoxLayout()
        hdr = QLabel("Connected Disks & Disk Images (Click to Select Source)")
        hdr.setStyleSheet("font-weight:700; color:#c9d1d9;")
        top.addWidget(hdr)
        top.addStretch()

        self.refresh_btn = QPushButton("↻ Refresh Drives")
        self.refresh_btn.clicked.connect(self.refresh_disks)
        self.open_img_btn = QPushButton("📂 Open Disk Image")
        self.open_img_btn.clicked.connect(self._open_disk_image)
        self.create_img_btn = QPushButton("💾 Create Backup Image")
        self.create_img_btn.clicked.connect(self._create_disk_image)
        top.addWidget(self.refresh_btn)
        top.addWidget(self.open_img_btn)
        top.addWidget(self.create_img_btn)
        v.addLayout(top)

        self.drives_table = QTableWidget(0, 8)
        self.drives_table.setHorizontalHeaderLabels([
            "Device Path", "Model", "Type", "Interface", "Capacity", "Scheme", "Mount / Partitions", "Safety"
        ])
        self.drives_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.drives_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.drives_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.drives_table.verticalHeader().setVisible(False)
        self.drives_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.drives_table.horizontalHeader().setStretchLastSection(True)
        self.drives_table.setColumnWidth(0, 175)
        self.drives_table.setColumnWidth(1, 240)
        self.drives_table.setColumnWidth(2, 90)
        self.drives_table.setColumnWidth(3, 85)
        self.drives_table.setColumnWidth(4, 110)
        self.drives_table.setColumnWidth(5, 95)
        self.drives_table.setColumnWidth(6, 200)
        self.drives_table.itemSelectionChanged.connect(self._on_disk_selected)
        v.addWidget(self.drives_table, 1)

        # Scan buttons row
        srow = QHBoxLayout()
        self.quick_scan_btn = QPushButton("⚡ Quick Scan")
        self.quick_scan_btn.clicked.connect(lambda: self._start_scan(ScanMode.QUICK))

        self.lost_part_btn = QPushButton("🔎 Lost Partition Scan")
        self.lost_part_btn.setObjectName("WarningBtn")
        self.lost_part_btn.clicked.connect(lambda: self._start_scan(ScanMode.LOST_PARTITION))

        self.deep_scan_btn = QPushButton("🧬 Deep Scan (FS + RAW Carving)")
        self.deep_scan_btn.setObjectName("PrimaryBtn")
        self.deep_scan_btn.clicked.connect(lambda: self._start_scan(ScanMode.DEEP))

        self.full_disk_btn = QPushButton("💽 Full Disk Scan")
        self.full_disk_btn.clicked.connect(lambda: self._start_scan(ScanMode.FULL_DISK))

        self.trim_btn = QPushButton("🔍 Check TRIM")
        self.trim_btn.clicked.connect(self._check_trim_clicked)

        self.cancel_scan_btn = QPushButton("■ Cancel")
        self.cancel_scan_btn.setObjectName("DangerBtn")
        self.cancel_scan_btn.setEnabled(False)
        self.cancel_scan_btn.clicked.connect(self._cancel_active_task)

        self.load_prev_btn = QPushButton("Load Last Scan")
        self.load_prev_btn.clicked.connect(self._load_latest_session)

        srow.addWidget(self.quick_scan_btn)
        srow.addWidget(self.lost_part_btn)
        srow.addWidget(self.deep_scan_btn)
        srow.addWidget(self.full_disk_btn)
        srow.addWidget(self.cancel_scan_btn)
        srow.addStretch()
        srow.addWidget(self.trim_btn)
        srow.addWidget(self.load_prev_btn)
        v.addLayout(srow)
        return card

    def _build_sidebar(self) -> QWidget:
        card = QFrame()
        card.setObjectName("Card")
        v = QVBoxLayout(card)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(6)

        lbl = QLabel("File Type Filters")
        lbl.setStyleSheet("font-weight:700; color:#c9d1d9;")
        v.addWidget(lbl)

        self.filter_group = QButtonGroup(self)
        self.filter_group.setExclusive(True)
        self.filter_buttons: Dict[str, QPushButton] = {}
        categories = [
            ("All", "📁 All Files"),
            ("Photos", "🖼️ Photos (JPG/PNG/RAW)"),
            ("Videos", "🎬 Videos (MP4/MOV/MKV)"),
            ("Documents", "📄 Documents (PDF/DOC/XLS)"),
            ("Audio", "🎵 Audio (MP3/WAV/AAC)"),
            ("Archives", "📦 Archives (ZIP/RAR/7Z)"),
            ("Other", "📎 Other Files"),
        ]
        for cat_key, cat_text in categories:
            btn = QPushButton(cat_text)
            btn.setObjectName("FilterBtn")
            btn.setCheckable(True)
            if cat_key == "All":
                btn.setChecked(True)
            btn.clicked.connect(lambda _chk, k=cat_key: self._set_category_filter(k))
            self.filter_group.addButton(btn)
            self.filter_buttons[cat_key] = btn
            v.addWidget(btn)

        self.hide_os_chk = QCheckBox("Hide Windows OS files")
        default_hide_os = self.db.get_setting("hide_os_files", "1") != "0"
        self.hide_os_chk.setChecked(default_hide_os)
        self.hide_os_chk.setToolTip("Excludes Windows/, Program Files/, .dll/.sys/.mui while keeping Users/<name>/ personal data.")
        self.hide_os_chk.stateChanged.connect(self._on_hide_os_changed)
        v.addWidget(self.hide_os_chk)

        self.deleted_only_chk = QCheckBox("Deleted files only")
        self.deleted_only_chk.stateChanged.connect(self._reload_files_table)
        v.addWidget(self.deleted_only_chk)

        prob_row = QHBoxLayout()
        self.prob_lbl = QLabel("Min Prob: 0%")
        self.prob_slider = QSlider(Qt.Orientation.Horizontal)
        self.prob_slider.setRange(0, 90)
        self.prob_slider.setSingleStep(10)
        self.prob_slider.valueChanged.connect(self._on_prob_slider)
        prob_row.addWidget(self.prob_lbl)
        prob_row.addWidget(self.prob_slider)
        v.addLayout(prob_row)

        flbl = QLabel("Recovered Folder Tree")
        flbl.setStyleSheet("font-weight:700; color:#c9d1d9; margin-top:6px;")
        v.addWidget(flbl)

        self.folder_tree = QTreeWidget()
        self.folder_tree.setHeaderLabels(["Folder", "Files"])
        self.folder_tree.setColumnWidth(0, 145)
        self.folder_tree.itemClicked.connect(self._on_folder_clicked)
        v.addWidget(self.folder_tree, 1)
        return card

    def _build_center_tabs(self) -> QWidget:
        self.center_tabs = QTabWidget()

        # Tab 1: Recoverable Files
        files_tab = QWidget()
        fv = QVBoxLayout(files_tab)
        fv.setContentsMargins(6, 6, 6, 6)
        fv.setSpacing(6)

        tools = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search filename, folder, or notes...")
        self.search_edit.textChanged.connect(self._reload_files_table)

        self.sort_combo = QComboBox()
        self.sort_combo.addItems([
            "Sort: Probability (High→Low)",
            "Sort: Size (Large→Small)",
            "Sort: Name (A→Z)",
            "Sort: Category",
            "Sort: Disk Offset",
        ])
        self.sort_combo.currentIndexChanged.connect(self._reload_files_table)

        sel_all_btn = QPushButton("Check Visible")
        sel_all_btn.clicked.connect(lambda: self._bulk_check_visible(True))
        clr_all_btn = QPushButton("Uncheck Visible")
        clr_all_btn.clicked.connect(lambda: self._bulk_check_visible(False))

        tools.addWidget(self.search_edit, 1)
        tools.addWidget(self.sort_combo)
        tools.addWidget(sel_all_btn)
        tools.addWidget(clr_all_btn)
        fv.addLayout(tools)

        self.files_table = QTableWidget(0, 8)
        self.files_table.setHorizontalHeaderLabels([
            "✓", "Filename", "Folder Path", "Category", "Size", "Source", "Status", "Prob."
        ])
        self.files_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.files_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.files_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.files_table.verticalHeader().setVisible(False)
        self.files_table.horizontalHeader().setStretchLastSection(True)
        self.files_table.setColumnWidth(0, 32)
        self.files_table.setColumnWidth(1, 180)
        self.files_table.setColumnWidth(2, 160)
        self.files_table.setColumnWidth(3, 76)
        self.files_table.setColumnWidth(4, 72)
        self.files_table.setColumnWidth(5, 118)
        self.files_table.setColumnWidth(6, 86)
        self.files_table.itemChanged.connect(self._on_file_check_changed)
        self.files_table.itemSelectionChanged.connect(self._on_file_selected)
        fv.addWidget(self.files_table, 1)

        self.table_info_lbl = QLabel("No scan results loaded yet.")
        self.table_info_lbl.setStyleSheet("color:#8b949e; font-size:11px;")
        fv.addWidget(self.table_info_lbl)
        self.center_tabs.addTab(files_tab, "Recoverable Files")

        # Tab 2: Lost & Active Partitions
        parts_tab = QWidget()
        pv = QVBoxLayout(parts_tab)
        pv.setContentsMargins(6, 6, 6, 6)
        self.parts_table = QTableWidget(0, 7)
        self.parts_table.setHorizontalHeaderLabels([
            "Filesystem", "Start Offset", "Size", "Label", "Cluster Size", "Confidence", "Evidence"
        ])
        self.parts_table.horizontalHeader().setStretchLastSection(True)
        self.parts_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        pv.addWidget(self.parts_table)
        self.center_tabs.addTab(parts_tab, "Detected Partitions")

        # Tab 3: Live Logs
        logs_tab = QWidget()
        lv = QVBoxLayout(logs_tab)
        lv.setContentsMargins(6, 6, 6, 6)
        self.logs_edit = QPlainTextEdit()
        self.logs_edit.setReadOnly(True)
        self.logs_edit.setFont(QFont("Consolas", 10))
        lv.addWidget(self.logs_edit)
        self.center_tabs.addTab(logs_tab, "Recovery Logs")

        # Tab 4: Recovery History (from SQLite recovery_log)
        hist_tab = QWidget()
        hv = QVBoxLayout(hist_tab)
        hv.setContentsMargins(6, 6, 6, 6)
        htop = QHBoxLayout()
        htop.addWidget(QLabel("Past Recovered Files (SQLite History)"))
        htop.addStretch()
        h_ref = QPushButton("↻ Refresh History")
        h_ref.clicked.connect(self._refresh_history_table)
        htop.addWidget(h_ref)
        hv.addLayout(htop)
        self.history_table = QTableWidget(0, 6)
        self.history_table.setHorizontalHeaderLabels([
            "Time (UTC)", "Source File", "Destination", "Status", "Size", "SHA-256"
        ])
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.horizontalHeader().setStretchLastSection(True)
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hv.addWidget(self.history_table)
        self.center_tabs.addTab(hist_tab, "Recovery History")

        # Tab 5: Settings & Diagnostics
        settings_tab = QWidget()
        sv = QVBoxLayout(settings_tab)
        sv.setContentsMargins(14, 14, 14, 14)
        sv.setSpacing(10)
        sv.addWidget(QLabel("<b>Appearance & Recovery Preferences</b>"))

        trow = QHBoxLayout()
        trow.addWidget(QLabel("Interface Theme:"))
        self.theme_combo = QComboBox()
        self.theme_combo.addItems(["Dark Mode", "Light Mode"])
        self.theme_combo.setCurrentIndex(1 if self.current_theme == "light" else 0)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_combo)
        trow.addWidget(self.theme_combo)
        trow.addStretch()
        sv.addLayout(trow)

        self.settings_hide_os_chk = QCheckBox("Default: Hide Windows OS / system files (prioritize personal data)")
        self.settings_hide_os_chk.setChecked(self.hide_os_chk.isChecked())
        self.settings_hide_os_chk.stateChanged.connect(
            lambda st: (
                self.db.set_setting("hide_os_files", "1" if st else "0"),
                self.hide_os_chk.setChecked(bool(st)),
            )
        )
        sv.addWidget(self.settings_hide_os_chk)

        info_lbl = QLabel(
            f"<b>Diagnostics & Safety Status</b><br>"
            f"• Version: {APP_NAME} v{APP_VERSION}<br>"
            f"• Access Mode: <b>STRICT READ-ONLY</b> (source SSD is never modified)<br>"
            f"• Native C++17 Scanner: <b>{'ACTIVE' if get_native_scanner().available else 'Python fallback'}</b><br>"
            f"• SQLite Database: <code>{self.db.db_path}</code><br>"
            f"• Log File: <code>{get_log_file_path()}</code>"
        )
        info_lbl.setWordWrap(True)
        sv.addWidget(info_lbl)
        sv.addStretch()
        self.center_tabs.addTab(settings_tab, "Settings")

        return self.center_tabs

    def _build_preview_panel(self) -> QWidget:
        card = QFrame()
        card.setObjectName("Card")
        v = QVBoxLayout(card)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(6)

        lbl = QLabel("File Preview & Inspector")
        lbl.setStyleSheet("font-weight:700; color:#c9d1d9;")
        v.addWidget(lbl)

        self.preview_tabs = QTabWidget()

        # Visual Preview tab
        vis = QWidget()
        vv = QVBoxLayout(vis)
        self.preview_img_lbl = QLabel("Select a photo or video\nto preview read-only.")
        self.preview_img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_img_lbl.setWordWrap(True)
        self.preview_img_lbl.setStyleSheet("color:#8b949e; border: 1px dashed #30363d; border-radius:6px; padding:12px;")
        vv.addWidget(self.preview_img_lbl, 1)
        self.preview_tabs.addTab(vis, "Preview")

        # Hex / Text tab
        self.hex_edit = QPlainTextEdit()
        self.hex_edit.setReadOnly(True)
        self.hex_edit.setFont(QFont("Consolas", 9))
        self.preview_tabs.addTab(self.hex_edit, "Hex / Text")

        v.addWidget(self.preview_tabs, 1)

        self.preview_meta = QLabel("Select a file to inspect metadata, disk offset, and recovery status.")
        self.preview_meta.setWordWrap(True)
        self.preview_meta.setStyleSheet("color:#c9d1d9; font-size:11px; background:#0d1117; border:1px solid #30363d; border-radius:6px; padding:8px;")
        v.addWidget(self.preview_meta)
        return card

    def _build_bottom_bar(self) -> QWidget:
        card = QFrame()
        card.setObjectName("Card")
        v = QVBoxLayout(card)
        v.setContentsMargins(10, 8, 10, 8)
        v.setSpacing(6)

        # Progress row
        prow = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_lbl = QLabel("Idle")
        self.progress_lbl.setStyleSheet("color:#8b949e; font-size:12px;")
        prow.addWidget(self.progress_bar, 1)
        prow.addWidget(self.progress_lbl, 1)
        v.addLayout(prow)

        # Destination + Recover buttons row
        drow = QHBoxLayout()
        drow.addWidget(QLabel("Recovery Destination (DIFFERENT Drive):"))
        self.dest_edit = QLineEdit()
        self.dest_edit.setPlaceholderText("Choose a folder on a DIFFERENT physical drive (e.g. D:\\Recovered_SSD)...")
        self.browse_dest_btn = QPushButton("Browse...")
        self.browse_dest_btn.clicked.connect(self._choose_destination)
        self.preserve_folders_chk = QCheckBox("Preserve original folders")
        self.preserve_folders_chk.setChecked(True)

        self.recover_sel_btn = QPushButton("⬇ Recover Selected")
        self.recover_sel_btn.setObjectName("SuccessBtn")
        self.recover_sel_btn.clicked.connect(lambda: self._start_recovery(all_files=False))

        self.recover_all_btn = QPushButton("⬇ Recover All")
        self.recover_all_btn.setObjectName("PrimaryBtn")
        self.recover_all_btn.clicked.connect(lambda: self._start_recovery(all_files=True))

        drow.addWidget(self.dest_edit, 1)
        drow.addWidget(self.browse_dest_btn)
        drow.addWidget(self.preserve_folders_chk)
        drow.addWidget(self.recover_sel_btn)
        drow.addWidget(self.recover_all_btn)
        v.addLayout(drow)
        return card

    # ── Logging ────────────────────────────────────────────────────────

    def _connect_logs(self) -> None:
        handler = get_ui_log_handler()
        for lvl, msg in handler.lines[-100:]:
            self._append_log(lvl, msg)
        handler.set_callback(lambda lvl, msg: QTimer.singleShot(0, lambda: self._append_log(lvl, msg)))

    def _append_log(self, level: str, message: str) -> None:
        if not hasattr(self, "logs_edit"):
            return
        self.logs_edit.appendPlainText(message)

    # ── Disk Enumeration & Selection ───────────────────────────────────

    def refresh_disks(self) -> None:
        self.disks = enumerate_disks()
        self._populate_drives_table()
        self.kpi_labels["drives"].setText(str(len(self.disks)))
        logger.info("Detected %d physical disk(s).", len(self.disks))

    def _open_disk_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Raw Disk Image (Read-Only)",
            "",
            "Disk Images (*.img *.dd *.raw *.bin);;All Files (*)",
        )
        if not path:
            return
        try:
            info = inspect_image_file(path)
            # Avoid duplicates
            self.disks = [d for d in self.disks if d.device_id != info.device_id]
            self.disks.insert(0, info)
            self._populate_drives_table()
            self.drives_table.selectRow(0)
            self.kpi_labels["drives"].setText(str(len(self.disks)))
            logger.info("Loaded disk image read-only: %s (%s)", info.model, format_bytes(info.size_bytes))
        except Exception as exc:
            QMessageBox.critical(self, "Open Image Error", str(exc))

    def _populate_drives_table(self) -> None:
        self.drives_table.setRowCount(len(self.disks))
        for row, d in enumerate(self.disks):
            mounts = ", ".join(d.mount_points) if d.mount_points else "No mounted volumes"
            safety = "System Disk" if d.is_system else ("Read-Only Image" if d.is_image else "Read-Only Ready")
            items = [
                d.device_id,
                d.model,
                d.media_type,
                d.interface,
                format_bytes(d.size_bytes),
                d.partition_scheme,
                mounts,
                safety,
            ]
            for col, text in enumerate(items):
                it = QTableWidgetItem(text)
                if col == 7:
                    it.setForeground(QColor("#3fb950" if not d.is_system else "#e3b341"))
                self.drives_table.setItem(row, col, it)

    def _on_disk_selected(self) -> None:
        rows = self.drives_table.selectionModel().selectedRows()
        if not rows:
            self.selected_disk = None
            return
        idx = rows[0].row()
        if 0 <= idx < len(self.disks):
            self.selected_disk = self.disks[idx]
            self.statusBar().showMessage(
                f"Selected: {self.selected_disk.model} ({format_bytes(self.selected_disk.size_bytes)}) — READ-ONLY"
            )

    def _create_disk_image(self) -> None:
        if not self.selected_disk:
            QMessageBox.information(self, "Select Disk", "Please select a source drive first.")
            return
        dlg = DiskImageDialog(self.selected_disk, self)
        dlg.exec()
        if dlg.created_image_path:
            info = inspect_image_file(dlg.created_image_path)
            self.disks.insert(0, info)
            self._populate_drives_table()
            self.drives_table.selectRow(0)

    def _toggle_theme(self) -> None:
        self._apply_theme("light" if self.current_theme == "dark" else "dark")

    def _on_theme_combo(self, idx: int) -> None:
        self._apply_theme("light" if idx == 1 else "dark")

    def _apply_theme(self, theme_name: str) -> None:
        self.current_theme = "light" if theme_name == "light" else "dark"
        self.setStyleSheet(get_stylesheet(self.current_theme))
        self.db.set_setting("theme", self.current_theme)
        if hasattr(self, "theme_btn"):
            self.theme_btn.setText("☀ Light" if self.current_theme == "dark" else "🌙 Dark")
        if hasattr(self, "theme_combo"):
            self.theme_combo.blockSignals(True)
            self.theme_combo.setCurrentIndex(1 if self.current_theme == "light" else 0)
            self.theme_combo.blockSignals(False)

    def _check_trim_clicked(self) -> None:
        report = check_trim_status(self.selected_disk)
        details = "\n".join(f"• {d}" for d in report.details)
        QMessageBox.information(
            self,
            f"TRIM Status — {report.disk_id}",
            f"{report.summary}\n\n{details}",
        )

    def _refresh_history_table(self) -> None:
        if not hasattr(self, "history_table"):
            return
        rows = self.db.get_recovery_history(limit=200)
        self.history_table.setRowCount(len(rows))
        for r_idx, item in enumerate(rows):
            vals = [
                str(item.get("created_at", ""))[:19].replace("T", " "),
                str(item.get("source_name", "")),
                str(item.get("destination_path", "")),
                str(item.get("status", "")),
                format_bytes(int(item.get("bytes_written") or 0)),
                str(item.get("sha256", ""))[:16],
            ]
            for c_idx, txt in enumerate(vals):
                self.history_table.setItem(r_idx, c_idx, QTableWidgetItem(txt))

    def _on_hide_os_changed(self) -> None:
        if hasattr(self, "settings_hide_os_chk"):
            self.settings_hide_os_chk.blockSignals(True)
            self.settings_hide_os_chk.setChecked(self.hide_os_chk.isChecked())
            self.settings_hide_os_chk.blockSignals(False)
        if self.current_session_id is not None:
            self._load_session_results(self.current_session_id)

    # ── Scanning ───────────────────────────────────────────────────────

    def _set_busy(self, busy: bool) -> None:
        for btn in (
            self.quick_scan_btn,
            self.lost_part_btn,
            self.deep_scan_btn,
            self.full_disk_btn,
            self.trim_btn,
            self.recover_sel_btn,
            self.recover_all_btn,
            self.open_img_btn,
            self.create_img_btn,
            self.refresh_btn,
        ):
            btn.setEnabled(not busy)
        self.cancel_scan_btn.setEnabled(busy)

    def _start_scan(self, mode: ScanMode) -> None:
        if not self.selected_disk:
            QMessageBox.warning(self, "No Drive Selected", "Select an SSD/HDD or open a disk image first.")
            return
        label = {
            ScanMode.QUICK: "Quick Scan (Partition Table & Active FS)",
            ScanMode.LOST_PARTITION: "Lost Partition Scan (Deleted NTFS/FAT32/exFAT + Orphaned $MFT)",
            ScanMode.DEEP: "Deep Scan (Partition Recovery + RAW Carving)",
            ScanMode.FULL_DISK: "Full Disk Scan (All Sectors, Lost Volumes, Orphaned $MFT + RAW Carving)",
        }[mode]
        if not show_safety_checklist_dialog(self, label):
            return

        self.checked_file_ids.clear()
        self.progress_bar.setValue(0)
        self.progress_lbl.setText(f"Starting {label}...")
        self._set_busy(True)

        self.scan_worker = ScanWorker(self.db, self.selected_disk, mode, self)
        self.scan_worker.progress.connect(self._on_scan_progress)
        self.scan_worker.finished_ok.connect(self._on_scan_finished)
        self.scan_worker.failed.connect(self._on_scan_failed)
        self.scan_worker.start()

    def _on_scan_progress(self, p: ScanProgress) -> None:
        self.progress_bar.setValue(int(p.percent))
        eta_str = f"ETA {int(p.eta_seconds)}s" if p.eta_seconds is not None else ""
        self.progress_lbl.setText(
            f"{p.phase} | {p.percent:.1f}% | {p.speed_mb_s:.1f} MB/s | "
            f"Files: {p.found_files:,} | Parts: {p.found_partitions} | Bad: {p.bad_sectors} {eta_str}"
        )

    def _on_scan_finished(self, session_id: int) -> None:
        self._set_busy(False)
        self.progress_bar.setValue(100)
        self.current_session_id = session_id
        self._load_session_results(session_id)
        summary = self.db.get_session_summary(session_id)
        personal_count = max(0, summary.total_files_found - summary.os_files_count)
        self.progress_lbl.setText(
            f"Scan complete — {personal_count:,} personal / {summary.total_files_found:,} total files "
            f"({summary.os_files_count:,} OS files flagged)."
        )
        msg = (
            f"Scan finished safely (read-only).\n\n"
            f"Partitions detected: {summary.lost_partitions_count}\n"
            f"Total files found: {summary.total_files_found:,}\n"
            f"Personal / non-OS files: {personal_count:,}\n"
            f"Windows OS files flagged: {summary.os_files_count:,}\n"
            f"High probability (≥75%): {summary.good_files_count:,}\n"
            f"Zeroed / TRIM ratio: {summary.zeroed_ratio * 100:.1f}%\n"
            f"Bad sector ranges: {summary.bad_sectors_count}"
        )
        if summary.zeroed_ratio > 0.70:
            msg += "\n\n⚠ WARNING: High percentage of zeroed (0x00) blocks detected — likely SSD TRIM."
        QMessageBox.information(self, "Scan Complete", msg)

    def _on_scan_failed(self, err: str) -> None:
        self._set_busy(False)
        self.progress_lbl.setText(f"Scan failed: {err}")
        QMessageBox.critical(self, "Scan Error", err)

    def _cancel_active_task(self) -> None:
        if self.scan_worker and self.scan_worker.isRunning():
            self.scan_worker.cancel()
            self.progress_lbl.setText("Cancelling scan safely...")
        if self.recovery_worker and self.recovery_worker.isRunning():
            self.recovery_worker.cancel()
            self.progress_lbl.setText("Cancelling recovery safely...")

    # ── Results Display & Filtering ────────────────────────────────────

    def _load_latest_session(self) -> None:
        sessions = self.db.list_sessions()
        if not sessions:
            QMessageBox.information(self, "No Saved Scans", "No previous scan sessions found in SQLite.")
            return
        sid = sessions[0]["id"]
        self.current_session_id = sid
        self._load_session_results(sid)

    def _load_session_results(self, session_id: int) -> None:
        summary = self.db.get_session_summary(session_id)
        self.kpi_labels["partitions"].setText(str(summary.lost_partitions_count))
        self.kpi_labels["files"].setText(f"{summary.total_files_found:,}")
        self.kpi_labels["good"].setText(f"{summary.good_files_count:,}")
        self.kpi_labels["zeroed"].setText(f"{summary.zeroed_ratio * 100:.1f}%")
        self.kpi_labels["bad"].setText(str(summary.bad_sectors_count))

        hide_os = self.hide_os_chk.isChecked() if hasattr(self, "hide_os_chk") else False
        # Update category button counts
        counts = self.db.get_category_counts(session_id, hide_os_files=hide_os)
        base_labels = {
            "All": "📁 All Files",
            "Photos": "🖼️ Photos",
            "Videos": "🎬 Videos",
            "Documents": "📄 Documents",
            "Audio": "🎵 Audio",
            "Archives": "📦 Archives",
            "Other": "📎 Other",
        }
        for k, btn in self.filter_buttons.items():
            btn.setText(f"{base_labels[k]}  ({counts.get(k, 0):,})")

        # Populate Lost Partitions table
        parts = self.db.get_lost_partitions(session_id)
        self.parts_table.setRowCount(len(parts))
        for row, p in enumerate(parts):
            vals = [
                p.filesystem,
                f"{p.start_offset:,} (LBA {p.start_lba:,})",
                format_bytes(p.size_bytes),
                p.label or "-",
                format_bytes(p.cluster_size) if p.cluster_size else "-",
                f"{p.confidence}%",
                p.evidence,
            ]
            for col, text in enumerate(vals):
                self.parts_table.setItem(row, col, QTableWidgetItem(text))

        # Populate Folder Tree
        self._populate_folder_tree(session_id)
        # Populate Files table
        self._reload_files_table()

    def _populate_folder_tree(self, session_id: int) -> None:
        hide_os = self.hide_os_chk.isChecked() if hasattr(self, "hide_os_chk") else False
        self.folder_tree.clear()
        root_item = QTreeWidgetItem(["All Folders", ""])
        root_item.setData(0, Qt.ItemDataRole.UserRole, "")
        self.folder_tree.addTopLevelItem(root_item)

        node_map: Dict[str, QTreeWidgetItem] = {"": root_item}
        for folder_path, cnt in self.db.get_folder_paths(session_id, hide_os_files=hide_os):
            if not folder_path:
                continue
            parts = folder_path.split("/")
            acc = ""
            parent = root_item
            for idx, part in enumerate(parts):
                acc = f"{acc}/{part}" if acc else part
                if acc not in node_map:
                    count_str = f"{cnt:,}" if idx == len(parts) - 1 else ""
                    item = QTreeWidgetItem([part, count_str])
                    item.setData(0, Qt.ItemDataRole.UserRole, acc)
                    parent.addChild(item)
                    node_map[acc] = item
                parent = node_map[acc]
        root_item.setExpanded(True)

    def _set_category_filter(self, category: str) -> None:
        self.current_category = category
        self._reload_files_table()

    def _on_folder_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        self.current_folder_filter = str(item.data(0, Qt.ItemDataRole.UserRole) or "")
        self._reload_files_table()

    def _on_prob_slider(self, value: int) -> None:
        self.prob_lbl.setText(f"Min Prob: {value}%")
        self._reload_files_table()

    def _reload_files_table(self) -> None:
        if self.current_session_id is None:
            return
        sort_map = {
            0: "probability DESC, size_bytes DESC",
            1: "size_bytes DESC",
            2: "name ASC",
            3: "category ASC, name ASC",
            4: "disk_offset ASC",
        }
        order = sort_map.get(self.sort_combo.currentIndex(), "probability DESC, size_bytes DESC")
        files = self.db.query_files(
            session_id=self.current_session_id,
            category=self.current_category,
            folder_prefix=self.current_folder_filter,
            search_text=self.search_edit.text().strip() or None,
            min_probability=self.prob_slider.value(),
            deleted_only=self.deleted_only_chk.isChecked(),
            hide_os_files=(self.hide_os_chk.isChecked() if hasattr(self, "hide_os_chk") else False),
            order_by=order,
            limit=PAGE_SIZE,
        )
        self.current_files = files

        self.files_table.blockSignals(True)
        self.files_table.setRowCount(len(files))
        for row, f in enumerate(files):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            chk.setCheckState(Qt.CheckState.Checked if f.id in self.checked_file_ids else Qt.CheckState.Unchecked)
            chk.setData(Qt.ItemDataRole.UserRole, f.id)
            self.files_table.setItem(row, 0, chk)

            self.files_table.setItem(row, 1, QTableWidgetItem(f.name))
            self.files_table.setItem(row, 2, QTableWidgetItem(f.folder_path))
            self.files_table.setItem(row, 3, QTableWidgetItem(f.category))
            self.files_table.setItem(row, 4, QTableWidgetItem(format_bytes(f.size_bytes)))
            self.files_table.setItem(row, 5, QTableWidgetItem(f.source))

            st_item = QTableWidgetItem(f.status)
            prob_item = QTableWidgetItem(f"{f.probability}%")
            color = "#3fb950" if f.probability >= 75 else ("#d29922" if f.probability >= 35 else "#f85149")
            st_item.setForeground(QColor(color))
            prob_item.setForeground(QColor(color))
            self.files_table.setItem(row, 6, st_item)
            self.files_table.setItem(row, 7, prob_item)
        self.files_table.blockSignals(False)

        self.table_info_lbl.setText(
            f"Showing {len(files):,} file(s) (capped at {PAGE_SIZE:,}/view; Recover All exports entire match) | "
            f"Checked: {len(self.checked_file_ids):,}"
        )

    def _on_file_check_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        fid = item.data(Qt.ItemDataRole.UserRole)
        if fid is None:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self.checked_file_ids.add(int(fid))
        else:
            self.checked_file_ids.discard(int(fid))
        self.table_info_lbl.setText(
            f"Showing {len(self.current_files):,} file(s) | Checked: {len(self.checked_file_ids):,}"
        )

    def _bulk_check_visible(self, checked: bool) -> None:
        self.files_table.blockSignals(True)
        for row in range(self.files_table.rowCount()):
            it = self.files_table.item(row, 0)
            if not it:
                continue
            fid = int(it.data(Qt.ItemDataRole.UserRole))
            if checked:
                it.setCheckState(Qt.CheckState.Checked)
                self.checked_file_ids.add(fid)
            else:
                it.setCheckState(Qt.CheckState.Unchecked)
                self.checked_file_ids.discard(fid)
        self.files_table.blockSignals(False)
        self.table_info_lbl.setText(
            f"Showing {len(self.current_files):,} file(s) | Checked: {len(self.checked_file_ids):,}"
        )

    # ── Preview ────────────────────────────────────────────────────────

    def _on_file_selected(self) -> None:
        rows = self.files_table.selectionModel().selectedRows()
        if not rows or not self.selected_disk:
            return
        idx = rows[0].row()
        if not (0 <= idx < len(self.current_files)):
            return
        rec = self.current_files[idx]
        self.preview_meta.setText(
            f"<b>{rec.name}</b><br>"
            f"Folder: {rec.folder_path}<br>"
            f"Size: {format_bytes(rec.size_bytes)} | Source: {rec.source}<br>"
            f"Status: {rec.status} ({rec.probability}%) | Offset: {rec.disk_offset:,}<br>"
            f"Notes: {rec.notes or '-'}"
        )
        self.preview_img_lbl.setText("Loading read-only preview...")
        self.preview_img_lbl.setPixmap(QPixmap())
        self.hex_edit.setPlainText("Loading...")

        self.preview_worker = PreviewWorker(self.selected_disk, rec, self)
        self.preview_worker.ready.connect(self._on_preview_ready)
        self.preview_worker.start()

    def _on_preview_ready(self, data: PreviewData) -> None:
        if data.kind in ("image", "video_frame") and data.image_bytes:
            pix = QPixmap()
            pix.loadFromData(data.image_bytes)
            scaled = pix.scaled(
                max(180, self.preview_img_lbl.width() - 16),
                max(140, self.preview_img_lbl.height() - 16),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.preview_img_lbl.setPixmap(scaled)
            self.hex_edit.setPlainText(f"{data.summary}\n\n{data.hex_dump}")
            self.preview_tabs.setCurrentIndex(0)
        elif data.kind == "text":
            self.preview_img_lbl.setText(data.summary)
            self.hex_edit.setPlainText(data.text_content)
            self.preview_tabs.setCurrentIndex(1)
        else:
            self.preview_img_lbl.setText(data.summary)
            self.hex_edit.setPlainText(data.hex_dump or data.summary)

    # ── Recovery ───────────────────────────────────────────────────────

    def _choose_destination(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Select Recovery Destination (MUST be a DIFFERENT physical drive)"
        )
        if folder:
            self.dest_edit.setText(folder)

    def _start_recovery(self, all_files: bool) -> None:
        if self.current_session_id is None or self.selected_disk is None:
            QMessageBox.warning(self, "No Scan Results", "Run a scan or load a previous scan first.")
            return
        dest = self.dest_edit.text().strip()
        if not dest:
            QMessageBox.warning(
                self, "Destination Required", "Please choose a recovery destination folder on a DIFFERENT physical drive."
            )
            return

        safe, reason = verify_safe_destination(self.selected_disk, dest)
        if not safe:
            QMessageBox.critical(self, "SAFETY BLOCK — Same Drive Detected", reason)
            return

        if all_files:
            files = self.db.query_files(
                session_id=self.current_session_id,
                category=self.current_category,
                folder_prefix=self.current_folder_filter,
                min_probability=self.prob_slider.value(),
                deleted_only=self.deleted_only_chk.isChecked(),
                hide_os_files=(self.hide_os_chk.isChecked() if hasattr(self, "hide_os_chk") else False),
            )
        else:
            if not self.checked_file_ids:
                QMessageBox.information(self, "No Files Selected", "Check one or more files first, or click 'Recover All'.")
                return
            files = self.db.get_files_by_ids(self.current_session_id, list(self.checked_file_ids))

        if not files:
            QMessageBox.information(self, "Nothing to Recover", "No matching files found for recovery.")
            return

        confirm = QMessageBox.question(
            self,
            "Confirm Safe Recovery",
            f"Recover {len(files):,} file(s) to:\n{dest}\n\n"
            f"Safety check: {reason}\nExisting files will NOT be overwritten. Continue?",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return

        self._set_busy(True)
        self.progress_bar.setValue(0)
        self.recovery_worker = RecoveryWorker(
            db=self.db,
            session_id=self.current_session_id,
            disk=self.selected_disk,
            files=files,
            destination=dest,
            preserve_folders=self.preserve_folders_chk.isChecked(),
            parent=self,
        )
        self.recovery_worker.progress.connect(self._on_recovery_progress)
        self.recovery_worker.finished_ok.connect(self._on_recovery_done)
        self.recovery_worker.failed.connect(self._on_recovery_failed)
        self.recovery_worker.start()

    def _on_recovery_progress(self, done: int, total: int, name: str, bytes_written: int) -> None:
        pct = int((done / max(1, total)) * 100)
        self.progress_bar.setValue(pct)
        self.progress_lbl.setText(
            f"Recovering ({done:,}/{total:,}): {name} | Written: {format_bytes(bytes_written)}"
        )

    def _on_recovery_done(self, res: RecoveryResult) -> None:
        self._set_busy(False)
        self._refresh_history_table()
        self.progress_bar.setValue(100)
        self.progress_lbl.setText(
            f"Recovery complete: {res.recovered_ok:,} OK, {res.recovered_partial:,} partial/zeroed, {res.skipped_or_failed:,} failed."
        )
        QMessageBox.information(
            self,
            "Recovery Complete",
            f"Requested: {res.total_requested:,}\n"
            f"Recovered OK: {res.recovered_ok:,}\n"
            f"Partial / TRIM-Zeroed warnings: {res.recovered_partial:,} ({res.zeroed_warnings:,} all-zero)\n"
            f"Failed/Skipped: {res.skipped_or_failed:,}\n"
            f"Total written: {format_bytes(res.bytes_written)}",
        )

    def _on_recovery_failed(self, err: str) -> None:
        self._set_busy(False)
        self.progress_lbl.setText(f"Recovery failed: {err}")
        QMessageBox.critical(self, "Recovery Error", err)

    # ── Reports ────────────────────────────────────────────────────────

    def _export_report(self) -> None:
        if self.current_session_id is None:
            QMessageBox.information(self, "No Scan", "Run a scan or load a previous scan before exporting a report.")
            return
        path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Export Recovery Scan Report",
            f"ssd_recovery_report_{self.current_session_id}.html",
            "HTML Report (*.html);;JSON Report (*.json);;CSV Spreadsheet (*.csv)",
        )
        if not path:
            return
        try:
            if selected_filter.startswith("JSON") or path.lower().endswith(".json"):
                out = export_json_report(self.db, self.current_session_id, path)
            elif selected_filter.startswith("CSV") or path.lower().endswith(".csv"):
                out = export_csv_report(self.db, self.current_session_id, path)
            else:
                out = export_html_report(self.db, self.current_session_id, path)
            QMessageBox.information(self, "Report Saved", f"Scan report exported to:\n{out}")
        except Exception as exc:
            QMessageBox.critical(self, "Report Error", str(exc))

    def closeEvent(self, event) -> None:
        self._cancel_active_task()
        self.db.close()
        super().closeEvent(event)
