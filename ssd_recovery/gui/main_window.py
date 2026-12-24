"""Partition Data Recovery — EaseUS-Style Professional Edition PySide6 Desktop UI."""

from __future__ import annotations

import logging
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QMouseEvent, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSlider,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import APP_EDITION, APP_NAME, APP_VERSION
from ..carving.native_accel import get_native_scanner
from ..database import RecoveryDatabase
from ..disk_io import check_trim_status, enumerate_disks, inspect_image_file, open_disk_readonly
from ..engine import (
    PreviewData,
    attempt_file_repair,
    export_csv_report,
    export_html_report,
    export_json_report,
    read_file_sample,
)
from ..imaging import verify_image_sha256
from ..logging_config import get_log_file_path, get_ui_log_handler
from ..models import (
    DiskInfo,
    FileCategory,
    LostPartition,
    RecoverableFile,
    RecoveryResult,
    ScanMode,
    ScanProgress,
    format_bytes,
    format_duration,
)
from ..parsers import parse_partition_table
from ..safety import is_admin, verify_safe_destination
from .dialogs import DiskImageDialog, HindiGuideDialog, show_safety_checklist_dialog
from .logo import create_app_icon, create_app_pixmap
from .theme import get_stylesheet
from .workers import PreviewWorker, RecoveryWorker, ScanWorker, ThumbBatchWorker

logger = logging.getLogger("ssd_recovery.gui")

PAGE_SIZE = 500

NAV_ITEMS = [
    ("dashboard", "🏠  Dashboard"),
    ("drives", "💽  Connected Drives"),
    ("partitions", "🗂️  Partition Manager"),
    ("lost_partitions", "🔎  Lost Partitions"),
    ("file_types", "📊  File Types"),
    ("file_paths", "📁  File Paths"),
    ("quick_scan", "⚡  Quick Scan"),
    ("deep_scan", "🧬  Deep Scan"),
    ("scan_history", "🕘  Scan History"),
    ("recovery_center", "⬇️  Recovery Center"),
    ("settings", "⚙️  Settings"),
    ("about", "ℹ️  About Software"),
]

CATEGORY_ORDER = [
    FileCategory.IMAGES.value,
    FileCategory.VIDEOS.value,
    FileCategory.DOCUMENTS.value,
    FileCategory.AUDIO.value,
    FileCategory.ARCHIVES.value,
    FileCategory.EMAILS.value,
    FileCategory.DATABASES.value,
    FileCategory.EXECUTABLES.value,
    FileCategory.OTHER.value,
]


class _TopTitleBar(QFrame):
    """Custom top navigation bar with logo, app name, Settings, Minimize, Max/Restore, Close."""

    def __init__(self, parent_win: "MainWindow"):
        super().__init__(parent_win)
        self._win = parent_win
        self._drag_pos: Optional[QPoint] = None
        self.setObjectName("TopBar")
        self.setFixedHeight(44)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self._win.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if not self._win.isMaximized():
                self._win.move(event.globalPosition().toPoint() - self._drag_pos)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._win._toggle_maximize_restore()
        super().mouseDoubleClickEvent(event)


class MainWindow(QMainWindow):
    """Partition Data Recovery — 12-page desktop workspace with EaseUS-style 3-panel scan & live preview."""

    def __init__(self, db_path: str | Path | None = None):
        super().__init__()
        self.db = RecoveryDatabase(db_path)
        self.disks: List[DiskInfo] = []
        self.selected_disk: Optional[DiskInfo] = None
        self.current_session_id: Optional[int] = None
        self.current_files: List[RecoverableFile] = []
        self.current_partitions: List[LostPartition] = []
        self.checked_file_ids: set[int] = set()
        self.checked_file_sizes: Dict[int, int] = {}

        self.current_category = "All"
        self.current_extension: Optional[str] = None
        self.current_folder_filter = ""
        self.current_partition_filter: Optional[int] = None
        self.current_bucket_filter = "all"
        self.current_size_filter = "all"
        self.current_date_filter = "all"
        self.view_mode = "list"
        self.last_scan_progress: Optional[ScanProgress] = None

        self.scan_worker: Optional[ScanWorker] = None
        self.recovery_worker: Optional[RecoveryWorker] = None
        self.preview_worker: Optional[PreviewWorker] = None
        self.thumb_worker: Optional[ThumbBatchWorker] = None
        self.live_refresh_timer = QTimer(self)
        self.live_refresh_timer.timeout.connect(self._on_live_scan_tick)

        self.current_theme = self.db.get_setting("theme", "dark") or "dark"
        self.default_block_size = int(self.db.get_setting("block_size", str(4 * 1024 * 1024)) or (4 * 1024 * 1024))

        self.setWindowTitle(f"{APP_NAME} — {APP_EDITION}")
        self.setWindowIcon(create_app_icon())
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.resize(1420, 880)
        self.setStyleSheet(get_stylesheet(self.current_theme))

        # Keep compatibility dictionary for tests & quick dashboard stats
        self.kpi_labels: Dict[str, QLabel] = {}

        self._build_ui()
        self._connect_logs()
        self.refresh_disks()
        self._refresh_scan_history_table()
        self._refresh_recovery_history_table()

        if sys.platform == "win32" and not is_admin():
            self._append_log("WARNING", "Not running as Administrator — PhysicalDrive access may fail.")

    # ── Top-Level Shell ────────────────────────────────────────────────

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_top_bar())

        main_row = QHBoxLayout()
        main_row.setContentsMargins(0, 0, 0, 0)
        main_row.setSpacing(0)

        main_row.addWidget(self._build_left_nav_sidebar())

        self.pages = QStackedWidget()
        self.page_indices: Dict[str, int] = {}

        page_builders = [
            ("dashboard", self._build_page_dashboard),
            ("drives", self._build_page_drives),
            ("partitions", self._build_page_partitions),
            ("lost_partitions", self._build_page_lost_partitions),
            ("file_types", self._build_page_file_types),
            ("file_paths", self._build_page_file_paths),
            ("quick_scan", lambda: self._build_page_scan_workspace(is_deep=False)),
            ("deep_scan", lambda: self._build_page_scan_workspace(is_deep=True)),
            ("scan_history", self._build_page_scan_history),
            ("recovery_center", self._build_page_recovery_center),
            ("settings", self._build_page_settings),
            ("about", self._build_page_about),
        ]
        # Build shared 3-panel scan workspace once, hosted dynamically when switching Quick/Deep Scan
        self._shared_workspace = self._create_three_panel_workspace()
        self._quick_scan_host: Optional[QVBoxLayout] = None
        self._deep_scan_host: Optional[QVBoxLayout] = None

        for key, builder in page_builders:
            widget = builder()
            idx = self.pages.addWidget(widget)
            self.page_indices[key] = idx

        # Attach shared 3-panel workspace to deep_scan initially
        if self._deep_scan_host is not None:
            self._deep_scan_host.addWidget(self._shared_workspace, 1)

        main_row.addWidget(self.pages, 1)
        root.addLayout(main_row, 1)

        # Bottom status bar with corner resize grip for frameless window
        sb = self.statusBar()
        sb.showMessage(
            f"{APP_NAME} v{APP_VERSION} | Read-Only Mode | "
            f"C++ Engine: {'ACTIVE' if get_native_scanner().available else 'Python fallback'}"
        )
        sb.addPermanentWidget(QSizeGrip(self))

        self._navigate_to("dashboard")

    def _build_top_bar(self) -> QWidget:
        bar = _TopTitleBar(self)
        h = QHBoxLayout(bar)
        h.setContentsMargins(14, 4, 8, 4)
        h.setSpacing(10)

        logo_lbl = QLabel()
        logo_lbl.setPixmap(create_app_pixmap(24))
        h.addWidget(logo_lbl)

        title = QLabel(APP_NAME)
        title.setObjectName("AppTitle")
        h.addWidget(title)

        edition = QLabel(APP_EDITION)
        edition.setObjectName("AppEdition")
        h.addWidget(edition)

        h.addStretch()

        ro_badge = QLabel("● STRICT READ-ONLY")
        ro_badge.setObjectName("ReadOnlyBadge")
        h.addWidget(ro_badge)

        settings_btn = QPushButton("⚙")
        settings_btn.setObjectName("WinBtn")
        settings_btn.setToolTip("Settings")
        settings_btn.clicked.connect(lambda: self._navigate_to("settings"))
        h.addWidget(settings_btn)

        min_btn = QPushButton("—")
        min_btn.setObjectName("WinBtn")
        min_btn.setToolTip("Minimize")
        min_btn.clicked.connect(self.showMinimized)
        h.addWidget(min_btn)

        self.max_btn = QPushButton("□")
        self.max_btn.setObjectName("WinBtn")
        self.max_btn.setToolTip("Maximize / Restore")
        self.max_btn.clicked.connect(self._toggle_maximize_restore)
        h.addWidget(self.max_btn)

        close_btn = QPushButton("✕")
        close_btn.setObjectName("WinCloseBtn")
        close_btn.setToolTip("Close")
        close_btn.clicked.connect(self.close)
        h.addWidget(close_btn)
        return bar

    def _toggle_maximize_restore(self) -> None:
        if self.isMaximized():
            self.showNormal()
            self.max_btn.setText("□")
        else:
            self.showMaximized()
            self.max_btn.setText("❐")

    def _build_left_nav_sidebar(self) -> QWidget:
        nav = QFrame()
        nav.setObjectName("NavSidebar")
        nav.setFixedWidth(198)
        v = QVBoxLayout(nav)
        v.setContentsMargins(0, 8, 0, 8)
        v.setSpacing(2)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: Dict[str, QPushButton] = {}

        for key, text in NAV_ITEMS:
            btn = QPushButton(text)
            btn.setObjectName("NavBtn")
            btn.setCheckable(True)
            btn.clicked.connect(lambda _chk, k=key: self._navigate_to(k))
            self.nav_group.addButton(btn)
            self.nav_buttons[key] = btn
            v.addWidget(btn)

        v.addStretch()

        ver_lbl = QLabel(f"  v{APP_VERSION} • 64-bit Ready")
        ver_lbl.setObjectName("MutedText")
        v.addWidget(ver_lbl)
        return nav

    def _navigate_to(self, page_key: str) -> None:
        if page_key not in self.page_indices:
            return
        if page_key in self.nav_buttons:
            self.nav_buttons[page_key].setChecked(True)

        # Re-parent shared 3-panel scan workspace when entering Quick Scan or Deep Scan
        if page_key == "quick_scan" and self._quick_scan_host is not None:
            self._quick_scan_host.addWidget(self._shared_workspace, 1)
        elif page_key == "deep_scan" and self._deep_scan_host is not None:
            self._deep_scan_host.addWidget(self._shared_workspace, 1)

        if page_key == "scan_history":
            self._refresh_scan_history_table()
        elif page_key == "recovery_center":
            self._refresh_recovery_history_table()
            self._sync_recovery_selectors()

        self.pages.setCurrentIndex(self.page_indices[page_key])

    # ── Page 1: Clean EaseUS-Style Home Dashboard ──────────────────────

    def _build_page_dashboard(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(12)

        hdr = QLabel("Select a Location to Start Data Recovery")
        hdr.setObjectName("SectionTitle")
        sub = QLabel(
            "One-click strictly read-only recovery across SSDs, HDDs, External USB drives, $Recycle.Bin, and Lost Partitions."
        )
        sub.setObjectName("MutedText")
        v.addWidget(hdr)
        v.addWidget(sub)

        # Safety banner
        sb = QFrame()
        sb.setObjectName("SafetyBanner")
        sh = QHBoxLayout(sb)
        sh.setContentsMargins(12, 7, 12, 7)
        sl = QLabel(
            "⚠ SAFETY: Source SSDs remain strictly READ-ONLY. Never format, initialize, or save recovered files back onto the source SSD."
        )
        sl.setObjectName("SafetyBannerText")
        sl.setWordWrap(True)
        sh.addWidget(sl)
        v.addWidget(sb)

        # Quick device switcher + disk image toolbar (keeps dash_disk_combo synced!)
        src_card = QFrame()
        src_card.setObjectName("DashCard")
        sr = QHBoxLayout(src_card)
        sr.setContentsMargins(14, 9, 14, 9)
        sr.setSpacing(8)

        sr.addWidget(QLabel("<b>Active Device:</b>"))
        self.dash_disk_combo = QComboBox()
        self.dash_disk_combo.currentIndexChanged.connect(self._on_dash_disk_combo)
        sr.addWidget(self.dash_disk_combo, 1)

        ref_btn = QPushButton("↻ Refresh")
        ref_btn.clicked.connect(self.refresh_disks)
        img_btn = QPushButton("📂 Open .img")
        img_btn.clicked.connect(self._open_disk_image)
        bkp_btn = QPushButton("💾 Backup Image")
        bkp_btn.clicked.connect(self._create_disk_image)
        auto_btn = QPushButton("⚡ Scan Selected Device")
        auto_btn.setObjectName("PrimaryBtn")
        auto_btn.clicked.connect(lambda: self._navigate_and_scan(ScanMode.UNIFIED, "deep_scan"))
        sr.addWidget(ref_btn)
        sr.addWidget(img_btn)
        sr.addWidget(bkp_btn)
        sr.addWidget(auto_btn)
        v.addWidget(src_card)

        # Section 1: Visual Connected Drives Grid (EaseUS Devices and Drives)
        v.addWidget(QLabel("<b>Devices and Drives</b>"))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        drives_host = QWidget()
        self.dash_drives_layout = QGridLayout(drives_host)
        self.dash_drives_layout.setContentsMargins(0, 0, 0, 0)
        self.dash_drives_layout.setSpacing(10)
        scroll.setWidget(drives_host)
        v.addWidget(scroll, 1)

        # Section 2: Specify a Location (EaseUS Shortcut Cards)
        v.addWidget(QLabel("<b>Specify a Recovery Location</b>"))
        loc_row = QHBoxLayout()
        loc_row.setSpacing(10)
        loc_items = [
            ("♻️ Recycle Bin ($I/$R)", "Restore Windows deleted files with original names & folders.", "PrimaryBtn", self._start_recycle_bin_scan),
            ("🔎 Lost Partitions", "Find deleted/formatted NTFS/FAT32/exFAT & Backup GPT volumes.", "WarningBtn", lambda: self._navigate_and_scan(ScanMode.LOST_PARTITION, "lost_partitions")),
            ("🧬 Full Disk Deep Scan", "Sequential block scan + RAW signature carving across all sectors.", "PrimaryBtn", lambda: self._navigate_and_scan(ScanMode.FULL_DISK, "deep_scan")),
            ("🕘 Scan History / Resume", "Reopen previous scans instantly without re-scanning your SSD.", "SuccessBtn", lambda: self._navigate_to("scan_history")),
        ]
        for l_title, l_desc, btn_style, cb in loc_items:
            lc = QFrame()
            lc.setObjectName("LocationCard")
            lv = QVBoxLayout(lc)
            lv.setContentsMargins(12, 10, 12, 10)
            lv.setSpacing(5)
            lt = QLabel(f"<b>{l_title}</b>")
            ld = QLabel(l_desc)
            ld.setObjectName("MutedText")
            ld.setWordWrap(True)
            lb = QPushButton("Open / Scan →")
            lb.setObjectName(btn_style)
            lb.clicked.connect(cb)
            lv.addWidget(lt)
            lv.addWidget(ld, 1)
            lv.addWidget(lb)
            loc_row.addWidget(lc, 1)
        v.addLayout(loc_row)

        # Minimal Session Status Strip (keeps kpi_labels synced cleanly)
        stat_card = QFrame()
        stat_card.setObjectName("DashCard")
        st_l = QHBoxLayout(stat_card)
        st_l.setContentsMargins(14, 8, 14, 8)
        for key, label, init_val in [
            ("drives", "Drives", "0"),
            ("partitions", "Partitions", "0"),
            ("files", "Detected Files", "0"),
            ("good", "Recoverable (≥75%)", "0"),
            ("zeroed", "Zeroed/TRIM", "0.0%"),
            ("bad", "Bad Sectors", "0"),
        ]:
            box = QVBoxLayout()
            val_lbl = QLabel(init_val)
            val_lbl.setObjectName("StatBig")
            txt_lbl = QLabel(label)
            txt_lbl.setObjectName("MutedText")
            box.addWidget(val_lbl)
            box.addWidget(txt_lbl)
            st_l.addLayout(box, 1)
            self.kpi_labels[key] = val_lbl
        v.addWidget(stat_card)
        return page

    # ── Page 2: Connected Drives ───────────────────────────────────────

    def _build_page_drives(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)

        top = QHBoxLayout()
        t = QLabel("Connected Storage Devices & Disk Images")
        t.setObjectName("SectionTitle")
        top.addWidget(t)
        top.addStretch()
        self.refresh_btn = QPushButton("↻ Refresh Drives")
        self.refresh_btn.clicked.connect(self.refresh_disks)
        self.open_img_btn = QPushButton("📂 Open Disk Image")
        self.open_img_btn.clicked.connect(self._open_disk_image)
        self.create_img_btn = QPushButton("💾 Create / Resume Image")
        self.create_img_btn.setObjectName("PrimaryBtn")
        self.create_img_btn.clicked.connect(self._create_disk_image)
        ver_btn = QPushButton("✓ Verify Image SHA-256")
        ver_btn.clicked.connect(self._verify_selected_image)
        self.trim_btn = QPushButton("🔍 Check TRIM Status")
        self.trim_btn.clicked.connect(self._check_trim_clicked)
        for b in (self.refresh_btn, self.open_img_btn, self.create_img_btn, ver_btn, self.trim_btn):
            top.addWidget(b)
        v.addLayout(top)

        self.drives_table = QTableWidget(0, 9)
        self.drives_table.setHorizontalHeaderLabels([
            "Device Path", "Model", "Type", "Interface", "Capacity", "Logical / Physical Sector", "Scheme", "Mount Points", "Safety"
        ])
        self.drives_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.drives_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.drives_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.drives_table.verticalHeader().setVisible(False)
        self.drives_table.horizontalHeader().setStretchLastSection(True)
        self.drives_table.itemSelectionChanged.connect(self._on_disk_selected)
        v.addWidget(self.drives_table, 1)

        # Hardware / SSD-Specific Details Card
        self.disk_detail_lbl = QLabel("Select a disk above to view hardware details, sector sizes, USB bridge notes, and TRIM status.")
        self.disk_detail_lbl.setWordWrap(True)
        self.disk_detail_lbl.setStyleSheet("padding:10px; border:1px solid #30363d; border-radius:6px;")
        v.addWidget(self.disk_detail_lbl)
        return page

    # ── Page 3: Partition Manager ──────────────────────────────────────

    def _build_page_partitions(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)

        top = QHBoxLayout()
        t = QLabel("Partition Manager (Current & Recovered Partitions)")
        t.setObjectName("SectionTitle")
        top.addWidget(t)
        top.addStretch()

        probe_btn = QPushButton("🔎 Read Disk Partition Table")
        probe_btn.clicked.connect(self._probe_selected_disk_partitions)
        scan_p_btn = QPushButton("⚡ Quick Scan Partition")
        scan_p_btn.setObjectName("PrimaryBtn")
        scan_p_btn.clicked.connect(lambda: self._scan_selected_partition(self.pm_table, ScanMode.QUICK, "quick_scan"))
        deep_p_btn = QPushButton("🧬 Deep Scan Partition")
        deep_p_btn.setObjectName("WarningBtn")
        deep_p_btn.clicked.connect(lambda: self._scan_selected_partition(self.pm_table, ScanMode.DEEP, "deep_scan"))
        for b in (probe_btn, scan_p_btn, deep_p_btn):
            top.addWidget(b)
        v.addLayout(top)

        self.pm_table = QTableWidget(0, 9)
        self.pm_table.setHorizontalHeaderLabels([
            "Status", "Partition Name / Label", "Drive Letter", "File System",
            "Size", "Start Sector", "End Sector", "Detected Files", "Evidence"
        ])
        self.pm_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.pm_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.pm_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.pm_table.verticalHeader().setVisible(False)
        self.pm_table.horizontalHeader().setStretchLastSection(True)
        v.addWidget(self.pm_table, 1)
        return page

    # ── Page 4: Lost Partitions & Partition History ────────────────────

    def _build_page_lost_partitions(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)

        top = QHBoxLayout()
        t = QLabel("Lost Partitions & Partition History")
        t.setObjectName("SectionTitle")
        top.addWidget(t)
        top.addStretch()

        find_btn = QPushButton("🔎 Search Lost Partitions")
        find_btn.setObjectName("WarningBtn")
        find_btn.clicked.connect(lambda: self._start_scan(ScanMode.LOST_PARTITION))
        view_files_btn = QPushButton("📂 Browse Partition Files")
        view_files_btn.setObjectName("PrimaryBtn")
        view_files_btn.clicked.connect(self._open_selected_lost_partition_files)
        rec_part_btn = QPushButton("⬇ Recover Partition")
        rec_part_btn.setObjectName("SuccessBtn")
        rec_part_btn.clicked.connect(self._recover_selected_lost_partition)
        for b in (find_btn, view_files_btn, rec_part_btn):
            top.addWidget(b)
        v.addLayout(top)

        note = QLabel(
            "Historical fields are populated strictly from surviving disk metadata (NTFS $Volume/$MFT/$I30, FAT32/exFAT BPB, Backup GPT). "
            "When evidence is unavailable, fields display 'Unknown' — never fabricated."
        )
        note.setObjectName("MutedText")
        note.setWordWrap(True)
        v.addWidget(note)

        # Keep self.parts_table attribute for test compatibility!
        self.parts_table = QTableWidget(0, 10)
        self.parts_table.setHorizontalHeaderLabels([
            "Previous Partition Name", "Previous Drive Letter", "Previous File System",
            "Previous Partition Size", "Start Sector", "End Sector",
            "Estimated Deletion / Formatting History", "Detected Files", "Recoverable Files", "Evidence"
        ])
        self.parts_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.parts_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.parts_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.parts_table.verticalHeader().setVisible(False)
        self.parts_table.horizontalHeader().setStretchLastSection(True)
        v.addWidget(self.parts_table, 1)
        return page

    # ── Page 5: Expandable File Types ──────────────────────────────────

    def _build_page_file_types(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)

        top = QHBoxLayout()
        t = QLabel("File Types Explorer (Expand Categories & Formats)")
        t.setObjectName("SectionTitle")
        top.addWidget(t)
        top.addStretch()
        open_ws_btn = QPushButton("Open Filtered in Scan Workspace →")
        open_ws_btn.setObjectName("PrimaryBtn")
        open_ws_btn.clicked.connect(lambda: self._navigate_to("deep_scan"))
        top.addWidget(open_ws_btn)
        v.addLayout(top)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.ft_tree = QTreeWidget()
        self.ft_tree.setHeaderLabels(["Category / Extension", "Files Found"])
        self.ft_tree.setColumnWidth(0, 220)
        self.ft_tree.itemClicked.connect(self._on_ft_tree_clicked)
        split.addWidget(self.ft_tree)

        self.ft_preview_table = QTableWidget(0, 6)
        self.ft_preview_table.setHorizontalHeaderLabels(["Filename", "Ext", "Size", "Original Path", "Status", "Prob."])
        self.ft_preview_table.verticalHeader().setVisible(False)
        self.ft_preview_table.horizontalHeader().setStretchLastSection(True)
        self.ft_preview_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        split.addWidget(self.ft_preview_table)
        split.setSizes([310, 820])
        v.addWidget(split, 1)
        return page

    # ── Page 6: File Paths & Folder Hierarchy ──────────────────────────

    def _build_page_file_paths(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)

        top = QHBoxLayout()
        t = QLabel("Recovered File Paths & Original Folder Structures")
        t.setObjectName("SectionTitle")
        top.addWidget(t)
        top.addStretch()
        self.fp_search = QLineEdit()
        self.fp_search.setPlaceholderText("Filter path or filename...")
        self.fp_search.textChanged.connect(self._refresh_file_paths_table)
        top.addWidget(self.fp_search)
        rec_f_btn = QPushButton("⬇ Recover Selected Folder")
        rec_f_btn.setObjectName("SuccessBtn")
        rec_f_btn.clicked.connect(self._recover_from_file_paths_page)
        top.addWidget(rec_f_btn)
        v.addLayout(top)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.fp_tree = QTreeWidget()
        self.fp_tree.setHeaderLabels(["Original Folder Name", "Files"])
        self.fp_tree.setColumnWidth(0, 220)
        self.fp_tree.itemClicked.connect(self._on_fp_tree_clicked)
        split.addWidget(self.fp_tree)

        self.fp_table = QTableWidget(0, 8)
        self.fp_table.setHorizontalHeaderLabels([
            "Original File Name", "Original Folder Name", "Original File Path",
            "Parent Folder", "File Size", "File Type", "Modified Date", "Recovery Status"
        ])
        self.fp_table.verticalHeader().setVisible(False)
        self.fp_table.horizontalHeader().setStretchLastSection(True)
        self.fp_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        split.addWidget(self.fp_table)
        split.setSizes([280, 880])
        v.addWidget(split, 1)
        return page

    # ── Pages 7 & 8: Quick Scan / Deep Scan + 3-Panel Workspace ────────

    def _build_page_scan_workspace(self, is_deep: bool) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(8)

        ctrl = QFrame()
        ctrl.setObjectName("Card")
        ch = QHBoxLayout(ctrl)
        ch.setContentsMargins(10, 8, 10, 8)
        ch.setSpacing(8)

        if not is_deep:
            ch.addWidget(QLabel("<b>⚡ Quick Scan</b> — Fast Partition Table & Active/Deleted Metadata"))
            self.quick_scan_btn = QPushButton("⚡ Start Quick Scan")
            self.quick_scan_btn.setObjectName("PrimaryBtn")
            self.quick_scan_btn.clicked.connect(lambda: self._start_scan(ScanMode.QUICK))
            self.lost_part_btn = QPushButton("🔎 Lost Partition Scan")
            self.lost_part_btn.setObjectName("WarningBtn")
            self.lost_part_btn.clicked.connect(lambda: self._start_scan(ScanMode.LOST_PARTITION))
            ch.addStretch()
            ch.addWidget(self.quick_scan_btn)
            ch.addWidget(self.lost_part_btn)
            self._quick_scan_host = v
        else:
            ch.addWidget(QLabel("<b>🧬 EaseUS-Style Unified / Deep Recovery</b> — Auto Metadata + $Recycle.Bin + $I30 + RAW"))
            ch.addWidget(QLabel("Block:"))
            self.block_combo = QComboBox()
            self.block_combo.addItems(["1 MB", "4 MB", "8 MB"])
            idx = {1048576: 0, 4194304: 1, 8388608: 2}.get(self.default_block_size, 1)
            self.block_combo.setCurrentIndex(idx)
            ch.addWidget(self.block_combo)
            self.unified_scan_btn = QPushButton("⚡ Auto Unified Scan")
            self.unified_scan_btn.setObjectName("PrimaryBtn")
            self.unified_scan_btn.clicked.connect(lambda: self._start_scan(ScanMode.UNIFIED))
            self.deep_scan_btn = QPushButton("🧬 Deep Scan")
            self.deep_scan_btn.clicked.connect(lambda: self._start_scan(ScanMode.DEEP))
            self.full_disk_btn = QPushButton("💽 Full Disk")
            self.full_disk_btn.clicked.connect(lambda: self._start_scan(ScanMode.FULL_DISK))
            ch.addStretch()
            ch.addWidget(self.unified_scan_btn)
            ch.addWidget(self.deep_scan_btn)
            ch.addWidget(self.full_disk_btn)
            self._deep_scan_host = v

        v.addWidget(ctrl)
        return page

    def _create_three_panel_workspace(self) -> QWidget:
        wrap = QWidget()
        root = QVBoxLayout(wrap)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        # Real-Time Scan Progress Bar + Controls
        prog_card = QFrame()
        prog_card.setObjectName("Card")
        pv = QVBoxLayout(prog_card)
        pv.setContentsMargins(10, 8, 10, 8)
        pv.setSpacing(5)

        top_info = QHBoxLayout()
        self.scan_meta_lbl = QLabel(
            "Scan: Idle | Disk: - | Partition: Entire Disk | Scanned: 0 B / 0 B (0 sectors) | "
            "Elapsed: 00:00:00 | Remaining: --:--:-- | Speed: 0.0 MB/s"
        )
        self.scan_meta_lbl.setWordWrap(True)
        top_info.addWidget(self.scan_meta_lbl, 1)
        pv.addLayout(top_info)

        prow = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_lbl = QLabel("Found Files: 0 | Folders: 0 | Recoverable: 0 | Bad Sectors: 0")
        prow.addWidget(self.progress_bar, 1)
        prow.addWidget(self.progress_lbl)

        self.pause_scan_btn = QPushButton("⏸ Pause")
        self.pause_scan_btn.setEnabled(False)
        self.pause_scan_btn.clicked.connect(self._toggle_pause_scan)
        self.cancel_scan_btn = QPushButton("■ Stop")
        self.cancel_scan_btn.setObjectName("DangerBtn")
        self.cancel_scan_btn.setEnabled(False)
        self.cancel_scan_btn.clicked.connect(self._cancel_active_task)
        self.save_sess_btn = QPushButton("💾 Save Session")
        self.save_sess_btn.clicked.connect(self._save_session_checkpoint_clicked)
        prow.addWidget(self.pause_scan_btn)
        prow.addWidget(self.cancel_scan_btn)
        prow.addWidget(self.save_sess_btn)
        pv.addLayout(prow)
        root.addWidget(prog_card)

        # Three Resizable Panels (LEFT | CENTER | RIGHT)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self._build_workspace_left_panel())
        split.addWidget(self._build_workspace_center_panel())
        split.addWidget(self._build_workspace_right_panel())
        split.setSizes([258, 632, 310])
        root.addWidget(split, 1)

        # Sticky EaseUS Bottom Recovery Bar
        sticky = QFrame()
        sticky.setObjectName("StickyRecoverBar")
        sr = QHBoxLayout(sticky)
        sr.setContentsMargins(12, 7, 12, 7)
        sr.setSpacing(10)

        self.sticky_sel_lbl = QLabel("Selected: <b>0 file(s)</b> (0 B)")
        self.ws_dest_lbl = QLabel("Destination: Not set (Another physical drive required)")
        self.ws_dest_lbl.setObjectName("MutedText")
        ws_browse = QPushButton("📂 Save To...")
        ws_browse.clicked.connect(self._choose_destination)
        self.ws_repair_chk = QCheckBox("Repair Headers")
        self.ws_repair_chk.setToolTip("Attempt safe JPG/PNG/ZIP/DOCX header repair on recovered copies")
        self.ws_repair_chk.setChecked(True)
        self.sticky_recover_btn = QPushButton("⬇ Recover / Options...")
        self.sticky_recover_btn.setObjectName("BigRecoverBtn")
        self.sticky_recover_btn.clicked.connect(self._quick_recover_from_workspace)

        sr.addWidget(self.sticky_sel_lbl)
        sr.addWidget(self.ws_dest_lbl, 1)
        sr.addWidget(ws_browse)
        sr.addWidget(self.ws_repair_chk)
        sr.addWidget(self.sticky_recover_btn)
        root.addWidget(sticky)
        return wrap

    def _build_workspace_left_panel(self) -> QWidget:
        card = QFrame()
        card.setObjectName("Card")
        v = QVBoxLayout(card)
        v.setContentsMargins(6, 6, 6, 6)
        v.setSpacing(4)

        tabs = QTabWidget()

        # Tab 1: Path (EaseUS Virtual Buckets + Folder Tree)
        path_tab = QWidget()
        pv = QVBoxLayout(path_tab)
        pv.setContentsMargins(6, 6, 6, 6)
        pv.setSpacing(4)

        pv.addWidget(QLabel("<b>Partition</b>"))
        self.ws_part_combo = QComboBox()
        self.ws_part_combo.addItem("All Partitions", None)
        self.ws_part_combo.currentIndexChanged.connect(self._on_ws_part_changed)
        pv.addWidget(self.ws_part_combo)

        pv.addWidget(QLabel("<b>Locations</b>"))
        self.bucket_group = QButtonGroup(self)
        self.bucket_group.setExclusive(True)
        self.bucket_buttons: Dict[str, QPushButton] = {}
        buckets = [
            ("all", "📁 All Found Files"),
            ("deleted", "🗑️ Deleted Files"),
            ("recycle_bin", "♻️ Recycle Bin ($I/$R)"),
            ("lost_partition", "🔎 Lost Partitions"),
            ("raw_carved", "🧬 RAW Carved Files"),
            ("existing", "📄 Existing Files"),
        ]
        for bkey, btxt in buckets:
            bb = QPushButton(btxt)
            bb.setObjectName("BucketBtn")
            bb.setCheckable(True)
            if bkey == "all":
                bb.setChecked(True)
            bb.clicked.connect(lambda _c, k=bkey: self._set_bucket_filter(k))
            self.bucket_group.addButton(bb)
            self.bucket_buttons[bkey] = bb
            pv.addWidget(bb)

        pv.addWidget(QLabel("<b>Folder Tree</b>"))
        self.folder_tree = QTreeWidget()
        self.folder_tree.setHeaderLabels(["Folder", "Files"])
        self.folder_tree.setColumnWidth(0, 150)
        self.folder_tree.itemClicked.connect(self._on_folder_clicked)
        pv.addWidget(self.folder_tree, 1)
        tabs.addTab(path_tab, "📁 Path")

        # Tab 2: Type (Categories + Filter Options)
        type_tab = QWidget()
        tv = QVBoxLayout(type_tab)
        tv.setContentsMargins(6, 6, 6, 6)
        tv.setSpacing(4)

        self.filter_group = QButtonGroup(self)
        self.filter_group.setExclusive(True)
        self.filter_buttons: Dict[str, QPushButton] = {}
        cats = [("All", "📁 All Files")] + [(c, f"• {c}") for c in CATEGORY_ORDER]
        for cat_key, cat_text in cats:
            btn = QPushButton(cat_text)
            btn.setObjectName("FilterBtn")
            btn.setCheckable(True)
            if cat_key == "All":
                btn.setChecked(True)
            btn.clicked.connect(lambda _c, k=cat_key: self._set_category_filter(k))
            self.filter_group.addButton(btn)
            self.filter_buttons[cat_key] = btn
            tv.addWidget(btn)

        self.hide_os_chk = QCheckBox("Hide Windows OS files")
        self.hide_os_chk.setChecked(self.db.get_setting("hide_os_files", "1") != "0")
        self.hide_os_chk.stateChanged.connect(self._on_hide_os_changed)
        tv.addWidget(self.hide_os_chk)

        self.hide_dups_chk = QCheckBox("Hide duplicate carved files")
        self.hide_dups_chk.setChecked(self.db.get_setting("hide_duplicates", "0") == "1")
        self.hide_dups_chk.stateChanged.connect(self._reload_files_table)
        tv.addWidget(self.hide_dups_chk)

        self.deleted_only_chk = QCheckBox("Deleted files only")
        self.deleted_only_chk.stateChanged.connect(self._reload_files_table)
        tv.addWidget(self.deleted_only_chk)

        pr = QHBoxLayout()
        self.prob_lbl = QLabel("Min Prob: 0%")
        self.prob_slider = QSlider(Qt.Orientation.Horizontal)
        self.prob_slider.setRange(0, 90)
        self.prob_slider.setSingleStep(10)
        self.prob_slider.valueChanged.connect(self._on_prob_slider)
        pr.addWidget(self.prob_lbl)
        pr.addWidget(self.prob_slider)
        tv.addLayout(pr)
        tv.addStretch()
        tabs.addTab(type_tab, "🏷️ Type")

        v.addWidget(tabs, 1)
        return card

    def _build_workspace_center_panel(self) -> QWidget:
        card = QFrame()
        card.setObjectName("Card")
        v = QVBoxLayout(card)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(6)

        # Row 1: Search, Sort & List/Gallery Toggle
        tools_top = QHBoxLayout()
        tools_top.setSpacing(6)
        self.search_edit = QLineEdit()
        self.search_edit.setMinimumWidth(160)
        self.search_edit.setPlaceholderText("Search filename, original path, or notes...")
        self.search_edit.textChanged.connect(self._reload_files_table)

        self.sort_combo = QComboBox()
        self.sort_combo.addItems([
            "Sort: Probability ↓",
            "Sort: Size (Large→Small)",
            "Sort: Name (A→Z)",
            "Sort: Category",
            "Sort: Modified Date",
            "Sort: Disk Offset",
        ])
        self.sort_combo.currentIndexChanged.connect(self._reload_files_table)

        self.list_view_btn = QPushButton("☰ List")
        self.list_view_btn.setCheckable(True)
        self.list_view_btn.setChecked(True)
        self.list_view_btn.setObjectName("PillBtn")
        self.list_view_btn.clicked.connect(lambda: self._set_view_mode("list"))

        self.grid_view_btn = QPushButton("⊞ Thumbnails")
        self.grid_view_btn.setCheckable(True)
        self.grid_view_btn.setObjectName("PillBtn")
        self.grid_view_btn.clicked.connect(lambda: self._set_view_mode("grid"))

        tools_top.addWidget(self.search_edit, 1)
        tools_top.addWidget(self.sort_combo, 0)
        tools_top.addWidget(self.list_view_btn, 0)
        tools_top.addWidget(self.grid_view_btn, 0)
        v.addLayout(tools_top)

        # Row 2: EaseUS Location Filter Pills
        pills_row = QHBoxLayout()
        pills_row.setSpacing(4)
        self.pill_group = QButtonGroup(self)
        self.pill_group.setExclusive(True)
        self.pill_buttons: Dict[str, QPushButton] = {}
        for pk, ptxt in [
            ("all", "All"),
            ("deleted", "Deleted"),
            ("recycle_bin", "Recycle Bin"),
            ("lost_partition", "Lost Part."),
            ("raw_carved", "RAW"),
        ]:
            pb = QPushButton(ptxt)
            pb.setObjectName("PillBtn")
            pb.setCheckable(True)
            if pk == "all":
                pb.setChecked(True)
            pb.clicked.connect(lambda _c, k=pk: self._set_bucket_filter(k))
            self.pill_group.addButton(pb)
            self.pill_buttons[pk] = pb
            pills_row.addWidget(pb)
        pills_row.addStretch(1)
        v.addLayout(pills_row)

        # Row 3: Size, Date & Selection Actions
        tools_actions = QHBoxLayout()
        tools_actions.setSpacing(6)
        self.size_filter_combo = QComboBox()
        self.size_filter_combo.addItems(["Size: Any", "< 1 MB", "1 MB – 10 MB", "> 10 MB"])
        self.size_filter_combo.currentIndexChanged.connect(self._on_size_filter_changed)

        self.date_filter_combo = QComboBox()
        self.date_filter_combo.addItems(["Date: Any", "Today", "Last 7 Days", "Last 30 Days"])
        self.date_filter_combo.currentIndexChanged.connect(self._on_date_filter_changed)

        chk_btn = QPushButton("✓ Check Visible")
        chk_btn.clicked.connect(lambda: self._bulk_check_visible(True))
        unchk_btn = QPushButton("Uncheck")
        unchk_btn.clicked.connect(lambda: self._bulk_check_visible(False))

        tools_actions.addWidget(self.size_filter_combo)
        tools_actions.addWidget(self.date_filter_combo)
        tools_actions.addStretch(1)
        tools_actions.addWidget(chk_btn)
        tools_actions.addWidget(unchk_btn)
        v.addLayout(tools_actions)

        # Stacked Results: List Table <-> Thumbnail Grid Gallery
        self.results_stack = QStackedWidget()

        self.files_table = QTableWidget(0, 8)
        self.files_table.setHorizontalHeaderLabels([
            "✓", "Filename", "Ext", "Size", "Original Path", "File Status", "Prob.", "Modified"
        ])
        self.files_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.files_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.files_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.files_table.verticalHeader().setVisible(False)
        self.files_table.horizontalHeader().setStretchLastSection(True)
        self.files_table.setColumnWidth(0, 32)
        self.files_table.setColumnWidth(1, 175)
        self.files_table.setColumnWidth(2, 52)
        self.files_table.setColumnWidth(3, 72)
        self.files_table.setColumnWidth(4, 170)
        self.files_table.setColumnWidth(5, 92)
        self.files_table.setColumnWidth(6, 54)
        self.files_table.itemChanged.connect(self._on_file_check_changed)
        self.files_table.itemSelectionChanged.connect(self._on_file_selected)
        self.results_stack.addWidget(self.files_table)

        self.thumb_grid = QListWidget()
        self.thumb_grid.setObjectName("ThumbGrid")
        self.thumb_grid.setViewMode(QListWidget.ViewMode.IconMode)
        self.thumb_grid.setIconSize(QSize(112, 92))
        self.thumb_grid.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.thumb_grid.setMovement(QListWidget.Movement.Static)
        self.thumb_grid.setWordWrap(True)
        self.thumb_grid.setSpacing(6)
        self.thumb_grid.itemChanged.connect(self._on_thumb_item_changed)
        self.thumb_grid.itemSelectionChanged.connect(self._on_thumb_item_selected)
        self.results_stack.addWidget(self.thumb_grid)

        v.addWidget(self.results_stack, 1)

        self.table_info_lbl = QLabel("No scan results loaded yet.")
        self.table_info_lbl.setObjectName("MutedText")
        v.addWidget(self.table_info_lbl)
        return card

    def _build_workspace_right_panel(self) -> QWidget:
        card = QFrame()
        card.setObjectName("Card")
        v = QVBoxLayout(card)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(6)

        v.addWidget(QLabel("<b>Live File Preview</b>"))
        self.preview_tabs = QTabWidget()

        vis = QWidget()
        vv = QVBoxLayout(vis)
        self.preview_img_lbl = QLabel("Select a photo, video, document, audio, or archive to preview safely (read-only).")
        self.preview_img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_img_lbl.setWordWrap(True)
        self.preview_img_lbl.setStyleSheet("color:#8b949e; border:1px dashed #30363d; border-radius:6px; padding:12px;")
        vv.addWidget(self.preview_img_lbl, 1)
        self.preview_tabs.addTab(vis, "Media")

        self.doc_preview_edit = QPlainTextEdit()
        self.doc_preview_edit.setReadOnly(True)
        self.preview_tabs.addTab(self.doc_preview_edit, "Doc / Zip")

        self.hex_edit = QPlainTextEdit()
        self.hex_edit.setReadOnly(True)
        self.hex_edit.setFont(QFont("Consolas", 9))
        self.preview_tabs.addTab(self.hex_edit, "Hex / Meta")

        v.addWidget(self.preview_tabs, 1)

        self.preview_meta = QLabel(
            "File Name: -\nFile Size: -\nFile Type: -\nOriginal Path: -\nIntegrity: -\nPreview Availability: -"
        )
        self.preview_meta.setWordWrap(True)
        self.preview_meta.setStyleSheet(
            "font-size:11px; border:1px solid #30363d; border-radius:6px; padding:8px;"
        )
        v.addWidget(self.preview_meta)

        self.repair_preview_btn = QPushButton("🔧 Check / Repair Header")
        self.repair_preview_btn.setToolTip("Inspect or repair damaged JPG/PNG/ZIP/DOCX/MP4 headers safely onto another drive")
        self.repair_preview_btn.clicked.connect(self._check_or_repair_previewed_file)
        v.addWidget(self.repair_preview_btn)
        return card

    # ── Page 9: Scan History ───────────────────────────────────────────

    def _build_page_scan_history(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)

        top = QHBoxLayout()
        t = QLabel("Saved Scan History (Reopen Without Rescanning)")
        t.setObjectName("SectionTitle")
        top.addWidget(t)
        top.addStretch()

        reopen_btn = QPushButton("📂 Reopen Selected Scan")
        reopen_btn.setObjectName("PrimaryBtn")
        reopen_btn.clicked.connect(self._reopen_selected_session)
        resume_btn = QPushButton("▶ Resume Paused / Stopped Scan")
        resume_btn.setObjectName("WarningBtn")
        resume_btn.clicked.connect(self._resume_selected_session)
        rep_btn = QPushButton("📄 Export Report")
        rep_btn.clicked.connect(self._export_report)
        del_btn = QPushButton("🗑 Delete Session")
        del_btn.setObjectName("DangerBtn")
        del_btn.clicked.connect(self._delete_selected_session)
        for b in (reopen_btn, resume_btn, rep_btn, del_btn):
            top.addWidget(b)
        v.addLayout(top)

        self.scan_hist_table = QTableWidget(0, 9)
        self.scan_hist_table.setHorizontalHeaderLabels([
            "ID", "Disk Identification", "Scan Date (UTC)", "Scan Type",
            "Partitions", "Files Found", "Progress", "Status", "Recovered"
        ])
        self.scan_hist_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.scan_hist_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.scan_hist_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.scan_hist_table.verticalHeader().setVisible(False)
        self.scan_hist_table.horizontalHeader().setStretchLastSection(True)
        v.addWidget(self.scan_hist_table, 1)
        return page

    # ── Page 10: Recovery Center ───────────────────────────────────────

    def _build_page_recovery_center(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)

        t = QLabel("Recovery Center (Different Physical Drive Required)")
        t.setObjectName("SectionTitle")
        v.addWidget(t)

        # Destination card
        dcard = QFrame()
        dcard.setObjectName("Card")
        dv = QVBoxLayout(dcard)
        dv.setContentsMargins(12, 10, 12, 10)
        dv.setSpacing(8)

        drow = QHBoxLayout()
        drow.addWidget(QLabel("<b>Destination Folder (DIFFERENT Physical Drive):</b>"))
        self.dest_edit = QLineEdit()
        self.dest_edit.setPlaceholderText("Choose a folder on another HDD/SSD (NEVER on the source SSD)...")
        self.dest_edit.textChanged.connect(self._update_dest_safety_badge)
        self.browse_dest_btn = QPushButton("Browse...")
        self.browse_dest_btn.clicked.connect(self._choose_destination)
        self.preserve_folders_chk = QCheckBox("Preserve original folder structure")
        self.preserve_folders_chk.setChecked(True)
        drow.addWidget(self.dest_edit, 1)
        drow.addWidget(self.browse_dest_btn)
        drow.addWidget(self.preserve_folders_chk)
        dv.addLayout(drow)

        self.attempt_repair_chk = QCheckBox(
            "Attempt safe header repair on damaged JPG / PNG / ZIP / DOCX / XLSX / PPTX copies (source SSD stays strictly untouched)"
        )
        self.attempt_repair_chk.setChecked(True)
        dv.addWidget(self.attempt_repair_chk)

        self.dest_safety_lbl = QLabel("Safety check: select a source disk and destination folder.")
        self.dest_safety_lbl.setObjectName("MutedText")
        dv.addWidget(self.dest_safety_lbl)
        v.addWidget(dcard)

        # 5 Recovery Options Grid
        ocard = QFrame()
        ocard.setObjectName("Card")
        og = QGridLayout(ocard)
        og.setContentsMargins(12, 10, 12, 10)
        og.setSpacing(8)

        self.recover_sel_btn = QPushButton("⬇ Recover Selected (Checked)")
        self.recover_sel_btn.setObjectName("SuccessBtn")
        self.recover_sel_btn.clicked.connect(lambda: self._start_recovery_mode("selected"))

        self.recover_all_btn = QPushButton("⬇ Recover All Matching")
        self.recover_all_btn.setObjectName("PrimaryBtn")
        self.recover_all_btn.clicked.connect(lambda: self._start_recovery_mode("all"))

        og.addWidget(self.recover_sel_btn, 0, 0)
        og.addWidget(self.recover_all_btn, 0, 1)

        self.rc_type_combo = QComboBox()
        self.rc_type_combo.addItems(CATEGORY_ORDER)
        rc_type_btn = QPushButton("⬇ Recover By File Type")
        rc_type_btn.clicked.connect(lambda: self._start_recovery_mode("by_type"))
        og.addWidget(self.rc_type_combo, 1, 0)
        og.addWidget(rc_type_btn, 1, 1)

        self.rc_folder_combo = QComboBox()
        rc_folder_btn = QPushButton("⬇ Recover By Folder")
        rc_folder_btn.clicked.connect(lambda: self._start_recovery_mode("by_folder"))
        og.addWidget(self.rc_folder_combo, 2, 0)
        og.addWidget(rc_folder_btn, 2, 1)

        self.rc_part_combo = QComboBox()
        rc_part_btn = QPushButton("⬇ Recover By Partition")
        rc_part_btn.clicked.connect(lambda: self._start_recovery_mode("by_partition"))
        og.addWidget(self.rc_part_combo, 3, 0)
        og.addWidget(rc_part_btn, 3, 1)
        v.addWidget(ocard)

        # Progress bar inside Recovery Center
        rprow = QHBoxLayout()
        self.rec_progress_bar = QProgressBar()
        self.rec_progress_bar.setRange(0, 100)
        self.rec_progress_lbl = QLabel("Ready to recover safely.")
        rprow.addWidget(self.rec_progress_bar, 1)
        rprow.addWidget(self.rec_progress_lbl, 1)
        v.addLayout(rprow)

        v.addWidget(QLabel("<b>Recovery History Log (SHA-256 Verified)</b>"))
        self.history_table = QTableWidget(0, 6)
        self.history_table.setHorizontalHeaderLabels([
            "Time (UTC)", "Source File", "Destination", "Status", "Size", "SHA-256"
        ])
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.horizontalHeader().setStretchLastSection(True)
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        v.addWidget(self.history_table, 1)
        return page

    # ── Page 11: Settings ──────────────────────────────────────────────

    def _build_page_settings(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)

        t = QLabel("Settings & Engine Diagnostics")
        t.setObjectName("SectionTitle")
        v.addWidget(t)

        card = QFrame()
        card.setObjectName("Card")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(14, 12, 14, 12)
        cv.setSpacing(10)

        trow = QHBoxLayout()
        trow.addWidget(QLabel("Interface Theme:"))
        self.theme_combo = QComboBox()
        self.theme_combo.addItems(["Dark Mode", "Light Mode"])
        self.theme_combo.setCurrentIndex(1 if self.current_theme == "light" else 0)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_combo)
        trow.addWidget(self.theme_combo)
        trow.addSpacing(20)

        trow.addWidget(QLabel("Default Deep Scan Block Size:"))
        self.settings_blk_combo = QComboBox()
        self.settings_blk_combo.addItems(["1 MB", "4 MB", "8 MB"])
        b_idx = {1048576: 0, 4194304: 1, 8388608: 2}.get(self.default_block_size, 1)
        self.settings_blk_combo.setCurrentIndex(b_idx)
        self.settings_blk_combo.currentIndexChanged.connect(self._on_default_block_changed)
        trow.addWidget(self.settings_blk_combo)
        trow.addStretch()
        cv.addLayout(trow)

        self.settings_hide_os_chk = QCheckBox("Default: Hide Windows OS / system files (prioritize personal data)")
        self.settings_hide_os_chk.setChecked(self.hide_os_chk.isChecked())
        self.settings_hide_os_chk.stateChanged.connect(
            lambda st: (
                self.db.set_setting("hide_os_files", "1" if st else "0"),
                self.hide_os_chk.setChecked(bool(st)),
            )
        )
        cv.addWidget(self.settings_hide_os_chk)

        self.settings_hide_dups_chk = QCheckBox("Default: Hide duplicate carved files")
        self.settings_hide_dups_chk.setChecked(self.hide_dups_chk.isChecked())
        self.settings_hide_dups_chk.stateChanged.connect(
            lambda st: (
                self.db.set_setting("hide_duplicates", "1" if st else "0"),
                self.hide_dups_chk.setChecked(bool(st)),
            )
        )
        cv.addWidget(self.settings_hide_dups_chk)

        diag = QLabel(
            f"<b>Runtime Diagnostics:</b><br>"
            f"• Native C++17 Scanner: <b>{'ACTIVE (' + get_native_scanner().library_path + ')' if get_native_scanner().available else 'Python fallback'}</b><br>"
            f"• FFmpeg Video Frame Extractor: <b>{'Available' if shutil.which('ffmpeg') else 'Not installed (optional)'}</b><br>"
            f"• Administrator / Root Privileges: <b>{'YES' if is_admin() else 'NO (Run as Administrator on Windows)'}</b><br>"
            f"• SQLite Database: <code>{self.db.db_path}</code><br>"
            f"• Rotating Log File: <code>{get_log_file_path()}</code>"
        )
        diag.setWordWrap(True)
        cv.addWidget(diag)
        v.addWidget(card)

        v.addWidget(QLabel("<b>Live Engine & Recovery Logs</b>"))
        self.logs_edit = QPlainTextEdit()
        self.logs_edit.setReadOnly(True)
        self.logs_edit.setFont(QFont("Consolas", 10))
        v.addWidget(self.logs_edit, 1)
        return page

    # ── Page 12: About Software & SSD TRIM Info + Hindi Manual ─────────

    def _build_page_about(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)

        top = QHBoxLayout()
        t = QLabel(f"About {APP_NAME} — {APP_EDITION} v{APP_VERSION}")
        t.setObjectName("SectionTitle")
        top.addWidget(t)
        top.addStretch()
        hindi_btn = QPushButton("📖 Open Hindi Quick Guide (हिंदी गाइड)")
        hindi_btn.setObjectName("PrimaryBtn")
        hindi_btn.clicked.connect(lambda: HindiGuideDialog(self).exec())
        top.addWidget(hindi_btn)
        v.addLayout(top)

        browser = QTextBrowser()
        browser.setHtml(
            f"""
            <h2>{APP_NAME} ({APP_EDITION}) v{APP_VERSION}</h2>
            <p><b>Architecture:</b> Python 3 + PySide6 GUI + C++17 Native Block/Signature Accelerator + SQLite Checkpoints + Strictly Read-Only Raw Disk Access.</p>
            <h3>SSD-Specific Recovery Facts (Honest Engineering)</h3>
            <ul>
              <li><b>Read-Only Guarantee:</b> All source disks (<code>\\\\.\\PhysicalDriveN</code> / disk images) are opened strictly read-only. This software never formats, initializes, repairs (CHKDSK), or writes to the source SSD.</li>
              <li><b>SSD TRIM &amp; Garbage Collection:</b> When partitions or files are deleted on an SSD, Windows may send TRIM/UNMAP commands. Controller garbage collection erases TRIMmed blocks so they read back as all <code>0x00</code>. No software can recover data from zeroed/TRIMmed or overwritten sectors; this tool flags them honestly as <code>TRIM-Zeroed</code>.</li>
              <li><b>USB Bridge Limitations:</b> USB-to-SATA/NVMe enclosures often mask low-level SMART/TRIM hardware queries, though sequential sector reading and zero-block inspection still operate normally.</li>
              <li><b>Best Practice:</b> Create a sector-by-sector <code>.img</code> backup onto another HDD/SSD first and scan the verified image.</li>
            </ul>
            <h3>Supported Recovery Methods</h3>
            <ul>
              <li>GPT (Primary + Backup CRC32), MBR &amp; Extended EBR Partition Recovery</li>
              <li>NTFS Boot Sector &amp; Backup Boot Sector, Full <code>$MFT</code>, Deleted File Records, <code>$I30</code> Directory Indexes, and Orphaned <code>$MFT</code> Reconstruction</li>
              <li>FAT32 (LFN + Deleted <code>0xE5</code>) and exFAT (<code>NoFatChain</code> + Chained + Deleted <code>0x05</code>)</li>
              <li>Signature-Based RAW Carving (30+ rules across Images, Videos, Documents, Audio, Archives, Databases, Executables) with structural validation &amp; duplicate detection</li>
            </ul>
            """
        )
        v.addWidget(browser, 1)
        return page

    # ── Logging ────────────────────────────────────────────────────────

    def _connect_logs(self) -> None:
        handler = get_ui_log_handler()
        for lvl, msg in handler.lines[-100:]:
            self._append_log(lvl, msg)
        handler.set_callback(lambda lvl, msg: QTimer.singleShot(0, lambda: self._append_log(lvl, msg)))

    def _append_log(self, _level: str, message: str) -> None:
        if hasattr(self, "logs_edit"):
            self.logs_edit.appendPlainText(message)

    # ── Disk Enumeration, Selection & Imaging ──────────────────────────

    def refresh_disks(self) -> None:
        self.disks = enumerate_disks()
        self._populate_drives_table()
        if "drives" in self.kpi_labels:
            self.kpi_labels["drives"].setText(str(len(self.disks)))
        logger.info("Detected %d physical disk(s).", len(self.disks))

    def _open_disk_image(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Raw Disk Image (Read-Only)", "", "Disk Images (*.img *.dd *.raw *.bin);;All Files (*)"
        )
        if not path:
            return
        try:
            info = inspect_image_file(path)
            self.disks = [d for d in self.disks if d.device_id != info.device_id]
            self.disks.insert(0, info)
            self._populate_drives_table()
            self.drives_table.selectRow(0)
            if "drives" in self.kpi_labels:
                self.kpi_labels["drives"].setText(str(len(self.disks)))
            logger.info("Loaded disk image read-only: %s (%s)", info.model, format_bytes(info.size_bytes))
        except Exception as exc:
            QMessageBox.critical(self, "Open Image Error", str(exc))

    def _populate_drives_table(self) -> None:
        self.drives_table.setRowCount(len(self.disks))
        self.dash_disk_combo.blockSignals(True)
        self.dash_disk_combo.clear()
        for row, d in enumerate(self.disks):
            self.dash_disk_combo.addItem(d.display_name, row)
            mounts = ", ".join(d.mount_points) if d.mount_points else "No mounted volumes"
            safety = "System Disk" if d.is_system else ("Read-Only Image" if d.is_image else "Read-Only Ready")
            items = [
                d.device_id,
                d.model,
                d.media_type,
                d.interface,
                format_bytes(d.size_bytes),
                f"{d.sector_size} B / {d.physical_sector_size} B",
                d.partition_scheme,
                mounts,
                safety,
            ]
            for col, text in enumerate(items):
                it = QTableWidgetItem(text)
                if col == 8:
                    it.setForeground(QColor("#3fb950" if not d.is_system else "#e3b341"))
                self.drives_table.setItem(row, col, it)
        self.dash_disk_combo.blockSignals(False)
        if self.disks:
            self.drives_table.clearSelection()
            self.drives_table.selectRow(0)
            self._on_disk_selected()
        else:
            self._rebuild_dashboard_drive_cards()

    def _rebuild_dashboard_drive_cards(self) -> None:
        if not hasattr(self, "dash_drives_layout"):
            return
        while self.dash_drives_layout.count():
            item = self.dash_drives_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if not self.disks:
            empty_lbl = QLabel("No drives connected yet. Click 'Open .img' or 'Refresh'.")
            empty_lbl.setObjectName("MutedText")
            self.dash_drives_layout.addWidget(empty_lbl, 0, 0)
            return

        for idx, d in enumerate(self.disks):
            is_sel = self.selected_disk is not None and d.device_id == self.selected_disk.device_id
            card = QFrame()
            card.setObjectName("DriveCardSelected" if is_sel else "DriveCard")
            cv = QVBoxLayout(card)
            cv.setContentsMargins(14, 12, 14, 12)
            cv.setSpacing(6)

            top_row = QHBoxLayout()
            icon_tag = "🗂️ IMG" if d.is_image else ("⚡ SSD" if "SSD" in d.media_type else "💽 HDD")
            badge = QLabel(f"<b>{icon_tag}</b>")
            badge.setStyleSheet("color:#58a6ff; font-size:12px;")
            name_lbl = QLabel(f"<b>{d.model}</b>")
            name_lbl.setStyleSheet("font-size:14px;")
            cap_lbl = QLabel(f"<b>{format_bytes(d.size_bytes)}</b>")
            cap_lbl.setObjectName("StatBig")
            top_row.addWidget(badge)
            top_row.addWidget(name_lbl, 1)
            top_row.addWidget(cap_lbl)
            cv.addLayout(top_row)

            mounts = ", ".join(d.mount_points) if d.mount_points else "Unallocated / Raw"
            info_lbl = QLabel(
                f"{d.device_id}  •  {d.interface}  •  {d.partition_scheme}  •  {mounts}"
            )
            info_lbl.setObjectName("MutedText")
            info_lbl.setWordWrap(True)
            cv.addWidget(info_lbl)

            btn_row = QHBoxLayout()
            scan_btn = QPushButton("🔍 Scan for Lost Data")
            scan_btn.setObjectName("PrimaryBtn")
            scan_btn.clicked.connect(lambda _c, i=idx: self._scan_disk_card(i))
            img_btn = QPushButton("💾 Image")
            img_btn.clicked.connect(lambda _c, i=idx: (self.drives_table.selectRow(i), self._create_disk_image()))
            btn_row.addWidget(scan_btn, 1)
            btn_row.addWidget(img_btn)
            cv.addLayout(btn_row)

            self.dash_drives_layout.addWidget(card, idx // 2, idx % 2)

    def _scan_disk_card(self, idx: int) -> None:
        if 0 <= idx < len(self.disks):
            self.drives_table.selectRow(idx)
        self._set_bucket_filter("all")
        self._navigate_to("deep_scan")
        self._start_scan(ScanMode.UNIFIED)

    def _start_recycle_bin_scan(self) -> None:
        self._set_bucket_filter("recycle_bin")
        self._navigate_to("deep_scan")
        self._start_scan(ScanMode.UNIFIED)

    def _on_dash_disk_combo(self, idx: int) -> None:
        if 0 <= idx < len(self.disks):
            self.drives_table.selectRow(idx)

    def _on_disk_selected(self) -> None:
        rows = self.drives_table.selectionModel().selectedRows()
        if not rows:
            self.selected_disk = None
            return
        idx = rows[0].row()
        if 0 <= idx < len(self.disks):
            self.selected_disk = self.disks[idx]
            self.dash_disk_combo.blockSignals(True)
            if idx < self.dash_disk_combo.count():
                self.dash_disk_combo.setCurrentIndex(idx)
            self.dash_disk_combo.blockSignals(False)

            d = self.selected_disk
            trim_rep = check_trim_status(d)
            self.disk_detail_lbl.setText(
                f"<b>Selected:</b> {d.model} (<code>{d.device_id}</code>) | "
                f"<b>Capacity:</b> {format_bytes(d.size_bytes)} | <b>Bus:</b> {d.interface} ({d.media_type})<br>"
                f"<b>Logical / Physical Sector:</b> {d.sector_size} B / {d.physical_sector_size} B | "
                f"<b>Serial:</b> {d.serial or 'Unknown'}<br>"
                f"<b>TRIM Investigation:</b> {trim_rep.summary}<br>"
                f"<b>Bus / Bridge Notes:</b> {d.usb_bridge_note or 'Direct connection / disk image.'}"
            )
            self._update_dest_safety_badge()
            self._rebuild_dashboard_drive_cards()
            self.statusBar().showMessage(
                f"Selected: {d.model} ({format_bytes(d.size_bytes)}) — STRICT READ-ONLY"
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

    def _verify_selected_image(self) -> None:
        path = self.selected_disk.device_id if (self.selected_disk and self.selected_disk.is_image) else ""
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Select Disk Image to Verify", "", "Disk Images (*.img *.dd *.raw)")
        if not path:
            return
        ok, info = verify_image_sha256(path)
        if ok:
            QMessageBox.information(self, "Image Verified ✓", f"SHA-256 matches saved mapfile:\n{info}")
        else:
            QMessageBox.warning(self, "Verification Result", f"Verification failed or map missing:\n{info}")

    def _check_trim_clicked(self) -> None:
        report = check_trim_status(self.selected_disk)
        details = "\n".join(f"• {d}" for d in report.details)
        QMessageBox.information(self, f"TRIM Status — {report.disk_id}", f"{report.summary}\n\n{details}")

    # ── Partition Probing & Scanning ───────────────────────────────────

    def _probe_selected_disk_partitions(self) -> None:
        if not self.selected_disk:
            QMessageBox.warning(self, "No Disk Selected", "Select a disk in Connected Drives first.")
            return
        try:
            with open_disk_readonly(self.selected_disk) as r:
                scheme, tparts = parse_partition_table(r)
            self.selected_disk.partition_scheme = scheme
            self.selected_disk.partitions = tparts
            converted = [
                LostPartition(
                    start_offset=tp.start_offset,
                    size_bytes=tp.size_bytes,
                    sector_size=tp.sector_size,
                    filesystem=tp.filesystem,
                    label=tp.label,
                    confidence=95,
                    evidence=f"{scheme} Table",
                    already_in_table=("Backup GPT" not in tp.status),
                    previous_drive_letter=tp.mount_point or "Unknown",
                    partition_status=tp.status,
                )
                for tp in tparts
            ]
            self.current_partitions = converted
            self._populate_partition_tables(converted)
            QMessageBox.information(self, "Partition Table Analyzed", f"Scheme: {scheme}\nFound {len(converted)} table entry/entries.")
        except Exception as exc:
            QMessageBox.critical(self, "Read Error", str(exc))

    def _navigate_and_scan(self, mode: ScanMode, target_page: str) -> None:
        self._navigate_to(target_page)
        self._start_scan(mode)

    def _scan_selected_partition(self, table: QTableWidget, mode: ScanMode, page_key: str) -> None:
        rows = table.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(self, "Select Partition", "Select a partition row first.")
            return
        idx = rows[0].row()
        if not (0 <= idx < len(self.current_partitions)):
            return
        part = self.current_partitions[idx]
        self._navigate_to(page_key)
        self._start_scan(mode, target_partition=part)

    def _open_selected_lost_partition_files(self) -> None:
        rows = self.parts_table.selectionModel().selectedRows()
        if not rows or self.current_session_id is None:
            QMessageBox.information(self, "Select Partition", "Run a scan and select a partition row first.")
            return
        idx = rows[0].row()
        if 0 <= idx < len(self.current_partitions):
            part = self.current_partitions[idx]
            self.current_partition_filter = part.start_offset
            self._sync_ws_part_combo(part.start_offset)
            self._reload_files_table()
            self._navigate_to("deep_scan")

    def _recover_selected_lost_partition(self) -> None:
        rows = self.parts_table.selectionModel().selectedRows()
        if not rows or self.current_session_id is None:
            QMessageBox.information(self, "Select Partition", "Run a scan and select a partition row first.")
            return
        idx = rows[0].row()
        if 0 <= idx < len(self.current_partitions):
            part = self.current_partitions[idx]
            self._navigate_to("recovery_center")
            for i in range(self.rc_part_combo.count()):
                if self.rc_part_combo.itemData(i) == part.start_offset:
                    self.rc_part_combo.setCurrentIndex(i)
                    break

    def _get_selected_block_size(self) -> int:
        if hasattr(self, "block_combo"):
            return {0: 1048576, 1: 4194304, 2: 8388608}.get(self.block_combo.currentIndex(), self.default_block_size)
        return self.default_block_size

    def _set_busy(self, busy: bool) -> None:
        for btn_attr in (
            "unified_scan_btn",
            "quick_scan_btn",
            "lost_part_btn",
            "deep_scan_btn",
            "full_disk_btn",
            "trim_btn",
            "recover_sel_btn",
            "recover_all_btn",
            "sticky_recover_btn",
            "open_img_btn",
            "create_img_btn",
            "refresh_btn",
        ):
            btn = getattr(self, btn_attr, None)
            if btn is not None:
                btn.setEnabled(not busy)
        self.pause_scan_btn.setEnabled(busy and self.scan_worker is not None)
        self.pause_scan_btn.setText("⏸ Pause")
        self.cancel_scan_btn.setEnabled(busy)

    def _start_scan(
        self,
        mode: ScanMode,
        target_partition: Optional[LostPartition] = None,
        resume_session_id: Optional[int] = None,
    ) -> None:
        if not self.selected_disk:
            QMessageBox.warning(self, "No Drive Selected", "Select an SSD/HDD or open a disk image first.")
            return
        label = {
            ScanMode.UNIFIED: "Unified Auto Scan (Quick Metadata + Lost Partitions + $Recycle.Bin + Deep RAW Carving)",
            ScanMode.QUICK: "Quick Scan (Partition Table & Active/Deleted FS)",
            ScanMode.LOST_PARTITION: "Lost Partition Scan (Deleted NTFS/FAT32/exFAT + Orphaned $MFT)",
            ScanMode.DEEP: "Deep Scan (Partition Recovery + $I30 + RAW Carving)",
            ScanMode.FULL_DISK: "Full Disk Scan (All Sectors, Lost Volumes, $I30 + RAW Carving)",
        }[mode]
        if resume_session_id is None and not show_safety_checklist_dialog(self, label):
            return

        self.checked_file_ids.clear()
        self.checked_file_sizes.clear()
        self._last_live_file_count = -1
        self.progress_bar.setValue(0)
        self._set_busy(True)

        self.scan_worker = ScanWorker(
            db=self.db,
            disk=self.selected_disk,
            mode=mode,
            block_size=self._get_selected_block_size(),
            target_partition=target_partition,
            resume_session_id=resume_session_id,
            parent=self,
        )
        self.pause_scan_btn.setEnabled(True)
        self.scan_worker.session_ready.connect(self._on_session_ready)
        self.scan_worker.progress.connect(self._on_scan_progress)
        self.scan_worker.finished_ok.connect(self._on_scan_finished)
        self.scan_worker.failed.connect(self._on_scan_failed)
        self.scan_worker.start()
        self.live_refresh_timer.start(1800)

    def _on_session_ready(self, session_id: int) -> None:
        self.current_session_id = session_id

    def _on_live_scan_tick(self) -> None:
        if self.current_session_id is None or not (self.scan_worker and self.scan_worker.isRunning()):
            return
        prog = self.last_scan_progress
        cur_cnt = prog.found_files if prog else 0
        if cur_cnt != getattr(self, "_last_live_file_count", -1):
            self._last_live_file_count = cur_cnt
            self._refresh_counts_and_trees(self.current_session_id)
            self._reload_files_table()

    def _toggle_pause_scan(self) -> None:
        if not self.scan_worker or not self.scan_worker.isRunning():
            return
        if self.scan_worker.pause_event.is_set():
            self.scan_worker.resume()
            self.pause_scan_btn.setText("⏸ Pause")
        else:
            self.scan_worker.pause()
            self.pause_scan_btn.setText("▶ Resume")

    def _cancel_active_task(self) -> None:
        self.live_refresh_timer.stop()
        if self.scan_worker and self.scan_worker.isRunning():
            self.scan_worker.cancel()
            self.scan_meta_lbl.setText("Stopping scan & saving checkpoint...")
        if self.recovery_worker and self.recovery_worker.isRunning():
            self.recovery_worker.cancel()
            self.rec_progress_lbl.setText("Stopping recovery safely...")

    def _save_session_checkpoint_clicked(self) -> None:
        if self.current_session_id is None and not (self.scan_worker and self.scan_worker.isRunning()):
            QMessageBox.information(self, "No Active Session", "Run a scan first to save a session.")
            return
        if self.scan_worker and self.scan_worker.isRunning():
            QMessageBox.information(
                self, "Auto-Checkpointing Active",
                "Scan checkpoints are automatically saved to SQLite every 5 seconds and whenever paused or stopped."
            )
        else:
            self._refresh_scan_history_table()
            QMessageBox.information(
                self, "Session Saved",
                f"Scan session #{self.current_session_id} is saved in SQLite and accessible anytime under Scan History."
            )

    def _on_scan_progress(self, p: ScanProgress) -> None:
        self.last_scan_progress = p
        self.progress_bar.setValue(int(p.percent))
        eta_str = format_duration(p.eta_seconds) if p.eta_seconds is not None else "--:--:--"
        el_str = format_duration(p.elapsed_seconds)
        state_prefix = "[PAUSED] " if p.is_paused else ""
        self.scan_meta_lbl.setText(
            f"{state_prefix}Scan: {p.scan_type or p.phase} | Disk: {p.selected_disk} | Partition: {p.selected_partition} | "
            f"Scanned: {format_bytes(p.bytes_scanned)} / {format_bytes(p.total_bytes)} ({p.scanned_sectors:,} sectors) | "
            f"Elapsed: {el_str} | Remaining: {eta_str} | Speed: {p.speed_mb_s:.1f} MB/s"
        )
        self.progress_lbl.setText(
            f"Found: {p.found_files:,} | Folders: {p.found_folders:,} | "
            f"Recoverable: {p.recoverable_files:,} | Parts: {p.found_partitions} | Bad: {p.bad_sectors}"
        )

    def _on_scan_finished(self, session_id: int) -> None:
        self.live_refresh_timer.stop()
        self._set_busy(False)
        self.current_session_id = session_id
        self._load_session_results(session_id)
        self._refresh_scan_history_table()
        summary = self.db.get_session_summary(session_id)
        self.progress_bar.setValue(int(summary.progress_percent))
        personal_count = max(0, summary.total_files_found - summary.os_files_count)
        self.progress_lbl.setText(
            f"{summary.scan_status}: {personal_count:,} personal / {summary.total_files_found:,} total files "
            f"({summary.os_files_count:,} OS flagged)"
        )
        msg = (
            f"Scan {summary.scan_status} (strictly read-only).\n\n"
            f"Partitions detected: {summary.lost_partitions_count}\n"
            f"Total files found: {summary.total_files_found:,}\n"
            f"Personal / non-OS files: {personal_count:,}\n"
            f"Recoverable candidates (≥35%): {summary.recoverable_files_count:,}\n"
            f"Zeroed / TRIM ratio: {summary.zeroed_ratio * 100:.1f}%\n"
            f"Bad sector ranges: {summary.bad_sectors_count}"
        )
        if summary.zeroed_ratio > 0.70:
            msg += "\n\n⚠ WARNING: High percentage of zeroed (0x00) blocks detected — likely SSD TRIM."
        QMessageBox.information(self, f"Scan {summary.scan_status}", msg)

    def _on_scan_failed(self, err: str) -> None:
        self.live_refresh_timer.stop()
        self._set_busy(False)
        self.scan_meta_lbl.setText(f"Scan failed: {err}")
        QMessageBox.critical(self, "Scan Error", err)

    # ── Results Population & Multi-Page Sync ───────────────────────────

    def _refresh_counts_and_trees(self, session_id: int) -> None:
        hide_os = self.hide_os_chk.isChecked()
        counts = self.db.get_category_counts(session_id, hide_os_files=hide_os)
        img_cnt = counts.get(FileCategory.IMAGES.value, 0) + counts.get("Photos", 0)
        other_cnt = counts.get(FileCategory.OTHER.value, 0) + counts.get("Other", 0)

        for k, btn in self.filter_buttons.items():
            if k == "All":
                btn.setText(f"📁 All Files ({counts.get('All', 0):,})")
            elif k == FileCategory.IMAGES.value:
                btn.setText(f"• {k} ({img_cnt:,})")
            elif k == FileCategory.OTHER.value:
                btn.setText(f"• {k} ({other_cnt:,})")
            else:
                btn.setText(f"• {k} ({counts.get(k, 0):,})")

        if hasattr(self, "bucket_buttons"):
            b_counts = self.db.get_bucket_counts(session_id, hide_os_files=hide_os)
            bucket_labels = {
                "all": f"📁 All Found Files ({b_counts['all']:,})",
                "deleted": f"🗑️ Deleted Files ({b_counts['deleted']:,})",
                "recycle_bin": f"♻️ Recycle Bin ($I/$R) ({b_counts['recycle_bin']:,})",
                "lost_partition": f"🔎 Lost Partitions ({b_counts['lost_partition']:,})",
                "raw_carved": f"🧬 RAW Carved Files ({b_counts['raw_carved']:,})",
                "existing": f"📄 Existing Files ({b_counts['existing']:,})",
            }
            for bk, bbtn in self.bucket_buttons.items():
                if bk in bucket_labels:
                    bbtn.setText(bucket_labels[bk])

        parts = self.db.get_lost_partitions(session_id)
        self.current_partitions = parts
        self._populate_partition_tables(parts)
        self._populate_folder_tree(session_id)

    def _load_session_results(self, session_id: int) -> None:
        summary = self.db.get_session_summary(session_id)
        if "partitions" in self.kpi_labels:
            self.kpi_labels["partitions"].setText(str(summary.lost_partitions_count))
            self.kpi_labels["files"].setText(f"{summary.total_files_found:,}")
            self.kpi_labels["good"].setText(f"{summary.good_files_count:,}")
            self.kpi_labels["zeroed"].setText(f"{summary.zeroed_ratio * 100:.1f}%")
            self.kpi_labels["bad"].setText(str(summary.bad_sectors_count))

        self._refresh_counts_and_trees(session_id)
        self._populate_file_types_tree(session_id)
        self._refresh_file_paths_table()
        self._sync_recovery_selectors()
        self._reload_files_table()

    def _populate_partition_tables(self, parts: List[LostPartition]) -> None:
        # Page 4: Lost Partitions & History (self.parts_table)
        self.parts_table.setRowCount(len(parts))
        self.pm_table.setRowCount(len(parts))
        self.ws_part_combo.blockSignals(True)
        self.ws_part_combo.clear()
        self.ws_part_combo.addItem("All Partitions", None)

        for row, p in enumerate(parts):
            label_name = p.label or "Unknown"
            drv_letter = p.previous_drive_letter or "Unknown"
            history = p.estimated_history or "Unknown"
            self.ws_part_combo.addItem(f"{p.filesystem} ({label_name}) @ LBA {p.start_lba:,}", p.start_offset)

            lost_vals = [
                label_name,
                drv_letter,
                p.filesystem,
                format_bytes(p.size_bytes),
                f"{p.start_lba:,}",
                f"{p.end_lba:,}",
                history,
                f"{p.detected_files_count:,}",
                f"{p.recoverable_files_count:,}",
                p.evidence,
            ]
            for col, text in enumerate(lost_vals):
                self.parts_table.setItem(row, col, QTableWidgetItem(text))

            pm_vals = [
                p.partition_status,
                label_name,
                drv_letter,
                p.filesystem,
                format_bytes(p.size_bytes),
                f"{p.start_lba:,}",
                f"{p.end_lba:,}",
                f"{p.detected_files_count:,}",
                p.evidence,
            ]
            for col, text in enumerate(pm_vals):
                self.pm_table.setItem(row, col, QTableWidgetItem(text))

        self.ws_part_combo.blockSignals(False)

    def _sync_ws_part_combo(self, part_offset: Optional[int]) -> None:
        self.ws_part_combo.blockSignals(True)
        for i in range(self.ws_part_combo.count()):
            if self.ws_part_combo.itemData(i) == part_offset:
                self.ws_part_combo.setCurrentIndex(i)
                break
        self.ws_part_combo.blockSignals(False)

    def _on_ws_part_changed(self, idx: int) -> None:
        self.current_partition_filter = self.ws_part_combo.itemData(idx)
        self._reload_files_table()

    def _populate_folder_tree(self, session_id: int) -> None:
        hide_os = self.hide_os_chk.isChecked()
        for tree in (self.folder_tree, self.fp_tree):
            tree.clear()
            root_item = QTreeWidgetItem(["All Folders", ""])
            root_item.setData(0, Qt.ItemDataRole.UserRole, "")
            tree.addTopLevelItem(root_item)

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

    def _populate_file_types_tree(self, session_id: int) -> None:
        self.ft_tree.clear()
        hide_os = self.hide_os_chk.isChecked()
        ext_rows = self.db.get_extension_counts(session_id, hide_os_files=hide_os)
        by_cat: Dict[str, List[tuple[str, int]]] = {c: [] for c in CATEGORY_ORDER}
        for cat, ext, cnt in ext_rows:
            norm_cat = FileCategory.IMAGES.value if cat == "Photos" else (
                FileCategory.OTHER.value if cat == "Other" else cat
            )
            by_cat.setdefault(norm_cat, []).append((ext, cnt))

        for cat in CATEGORY_ORDER:
            items = by_cat.get(cat, [])
            total_c = sum(c for _, c in items)
            cat_item = QTreeWidgetItem([cat, f"{total_c:,}"])
            cat_item.setData(0, Qt.ItemDataRole.UserRole, (cat, None))
            for ext, cnt in items:
                child = QTreeWidgetItem([f".{ext.upper()}", f"{cnt:,}"])
                child.setData(0, Qt.ItemDataRole.UserRole, (cat, ext))
                cat_item.addChild(child)
            self.ft_tree.addTopLevelItem(cat_item)
            if total_c > 0:
                cat_item.setExpanded(True)

    def _on_ft_tree_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data or self.current_session_id is None:
            return
        cat, ext = data
        self.current_category = cat
        self.current_extension = ext
        if cat in self.filter_buttons:
            self.filter_buttons[cat].setChecked(True)
        files = self.db.query_files(
            session_id=self.current_session_id,
            category=cat,
            extension=ext,
            hide_os_files=self.hide_os_chk.isChecked(),
            limit=PAGE_SIZE,
        )
        self.ft_preview_table.setRowCount(len(files))
        for r, f in enumerate(files):
            vals = [f.name, f.extension.upper(), format_bytes(f.size_bytes), f.folder_path, f.status, f"{f.probability}%"]
            for c, txt in enumerate(vals):
                self.ft_preview_table.setItem(r, c, QTableWidgetItem(txt))
        self._reload_files_table()

    def _on_fp_tree_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        self.current_folder_filter = str(item.data(0, Qt.ItemDataRole.UserRole) or "")
        self._refresh_file_paths_table()
        self._reload_files_table()

    def _refresh_file_paths_table(self) -> None:
        if self.current_session_id is None:
            return
        files = self.db.query_files(
            session_id=self.current_session_id,
            folder_prefix=self.current_folder_filter,
            search_text=self.fp_search.text().strip() or None,
            hide_os_files=self.hide_os_chk.isChecked(),
            limit=PAGE_SIZE,
        )
        self.fp_table.setRowCount(len(files))
        for r, f in enumerate(files):
            vals = [
                f.name,
                f.parent_folder,
                f.full_virtual_path,
                f.folder_path or "/",
                format_bytes(f.size_bytes),
                f.extension.upper() or f.category,
                f.modified_time or "Unknown",
                f"{f.status} ({f.probability}%)",
            ]
            for c, txt in enumerate(vals):
                self.fp_table.setItem(r, c, QTableWidgetItem(txt))

    def _set_category_filter(self, category: str) -> None:
        self.current_category = category
        self.current_extension = None
        self._reload_files_table()

    def _set_bucket_filter(self, bucket: str) -> None:
        self.current_bucket_filter = bucket
        if hasattr(self, "bucket_buttons") and bucket in self.bucket_buttons:
            self.bucket_buttons[bucket].setChecked(True)
        if hasattr(self, "pill_buttons") and bucket in self.pill_buttons:
            self.pill_buttons[bucket].setChecked(True)
        self._reload_files_table()

    def _on_size_filter_changed(self, idx: int) -> None:
        self.current_size_filter = {0: "all", 1: "lt_1mb", 2: "1mb_10mb", 3: "gt_10mb"}.get(idx, "all")
        self._reload_files_table()

    def _on_date_filter_changed(self, idx: int) -> None:
        self.current_date_filter = {0: "all", 1: "today", 2: "7d", 3: "30d"}.get(idx, "all")
        self._reload_files_table()

    def _set_view_mode(self, mode: str) -> None:
        self.view_mode = "grid" if mode == "grid" else "list"
        if hasattr(self, "list_view_btn"):
            self.list_view_btn.setChecked(self.view_mode == "list")
        if hasattr(self, "grid_view_btn"):
            self.grid_view_btn.setChecked(self.view_mode == "grid")
        if hasattr(self, "results_stack"):
            self.results_stack.setCurrentIndex(1 if self.view_mode == "grid" else 0)
        if self.view_mode == "grid" and self.current_files:
            self._populate_thumb_grid(self.current_files)

    def _on_folder_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        self.current_folder_filter = str(item.data(0, Qt.ItemDataRole.UserRole) or "")
        self._reload_files_table()

    def _on_prob_slider(self, value: int) -> None:
        self.prob_lbl.setText(f"Min Prob: {value}%")
        self._reload_files_table()

    def _on_hide_os_changed(self) -> None:
        if hasattr(self, "settings_hide_os_chk"):
            self.settings_hide_os_chk.blockSignals(True)
            self.settings_hide_os_chk.setChecked(self.hide_os_chk.isChecked())
            self.settings_hide_os_chk.blockSignals(False)
        if self.current_session_id is not None:
            self._load_session_results(self.current_session_id)

    def _reload_files_table(self) -> None:
        if self.current_session_id is None:
            return
        sort_map = {
            0: "probability DESC, size_bytes DESC",
            1: "size_bytes DESC",
            2: "name ASC",
            3: "category ASC, name ASC",
            4: "modified_time DESC",
            5: "disk_offset ASC",
        }
        order = sort_map.get(self.sort_combo.currentIndex(), "probability DESC, size_bytes DESC")
        files = self.db.query_files(
            session_id=self.current_session_id,
            category=self.current_category,
            extension=self.current_extension,
            folder_prefix=self.current_folder_filter,
            search_text=self.search_edit.text().strip() or None,
            min_probability=self.prob_slider.value(),
            deleted_only=self.deleted_only_chk.isChecked(),
            hide_os_files=self.hide_os_chk.isChecked(),
            hide_duplicates=self.hide_dups_chk.isChecked(),
            partition_offset=self.current_partition_filter,
            bucket_filter=self.current_bucket_filter,
            size_filter=self.current_size_filter,
            date_filter=self.current_date_filter,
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
            chk.setData(Qt.ItemDataRole.UserRole, (f.id, f.size_bytes))
            self.files_table.setItem(row, 0, chk)

            self.files_table.setItem(row, 1, QTableWidgetItem(f.name))
            self.files_table.setItem(row, 2, QTableWidgetItem(f.extension.upper() or "-"))
            self.files_table.setItem(row, 3, QTableWidgetItem(format_bytes(f.size_bytes)))
            self.files_table.setItem(row, 4, QTableWidgetItem(f.folder_path or "/"))

            st_label = f"{f.status}{' [Dup]' if f.is_duplicate else ''}"
            st_item = QTableWidgetItem(st_label)
            prob_item = QTableWidgetItem(f"{f.probability}%")
            color = "#3fb950" if f.probability >= 75 else ("#d29922" if f.probability >= 35 else "#f85149")
            st_item.setForeground(QColor(color))
            prob_item.setForeground(QColor(color))
            self.files_table.setItem(row, 5, st_item)
            self.files_table.setItem(row, 6, prob_item)
            self.files_table.setItem(row, 7, QTableWidgetItem(f.modified_time or "Unknown"))
        self.files_table.blockSignals(False)

        if self.view_mode == "grid":
            self._populate_thumb_grid(files)

        self._update_sticky_bar()

    def _make_badge_icon(self, ext: str, category: str) -> QIcon:
        pix = QPixmap(112, 92)
        pix.fill(QColor("#161b22" if self.current_theme == "dark" else "#eef2f7"))
        p = QPainter(pix)
        color_map = {
            FileCategory.IMAGES.value: "#1f6feb",
            FileCategory.VIDEOS.value: "#a371f7",
            FileCategory.DOCUMENTS.value: "#238636",
            FileCategory.AUDIO.value: "#d29922",
            FileCategory.ARCHIVES.value: "#db6d28",
            FileCategory.EMAILS.value: "#388bfd",
            FileCategory.DATABASES.value: "#2ea043",
            FileCategory.EXECUTABLES.value: "#f85149",
        }
        bg = QColor(color_map.get(category, "#6e7681"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(26, 16, 60, 44, 8, 8)
        p.setPen(QColor("#ffffff"))
        p.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        lbl = (ext or category[:4]).upper()[:5]
        p.drawText(26, 16, 60, 44, Qt.AlignmentFlag.AlignCenter, lbl)
        p.setPen(QColor("#8b949e"))
        p.setFont(QFont("Segoe UI", 8))
        p.drawText(4, 66, 104, 22, Qt.AlignmentFlag.AlignCenter, category)
        p.end()
        return QIcon(pix)

    def _populate_thumb_grid(self, files: List[RecoverableFile]) -> None:
        if not hasattr(self, "thumb_grid"):
            return
        if self.thumb_worker and self.thumb_worker.isRunning():
            self.thumb_worker.cancel()
        self.thumb_item_by_id: Dict[int, QListWidgetItem] = {}
        self.thumb_grid.blockSignals(True)
        self.thumb_grid.clear()
        for f in files[:240]:
            short_name = f.name if len(f.name) <= 14 else f.name[:11] + "..."
            item = QListWidgetItem(
                self._make_badge_icon(f.extension, f.category),
                f"{short_name}\n{format_bytes(f.size_bytes)} · {f.probability}%",
            )
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if f.id in self.checked_file_ids else Qt.CheckState.Unchecked)
            item.setData(Qt.ItemDataRole.UserRole, (f.id, f.size_bytes))
            item.setSizeHint(QSize(142, 134))
            self.thumb_grid.addItem(item)
            if f.id is not None:
                self.thumb_item_by_id[int(f.id)] = item
        self.thumb_grid.blockSignals(False)

        if self.selected_disk and files:
            self.thumb_worker = ThumbBatchWorker(self.selected_disk, files, self)
            self.thumb_worker.thumb_ready.connect(self._on_thumb_loaded)
            self.thumb_worker.start()

    def _on_thumb_loaded(self, file_id: int, png_bytes: bytes) -> None:
        item = getattr(self, "thumb_item_by_id", {}).get(file_id)
        if item is None:
            return
        pix = QPixmap()
        if pix.loadFromData(png_bytes):
            item.setIcon(QIcon(pix))

    def _on_thumb_item_changed(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        fid, fsize = int(data[0]), int(data[1])
        if item.checkState() == Qt.CheckState.Checked:
            self.checked_file_ids.add(fid)
            self.checked_file_sizes[fid] = fsize
        else:
            self.checked_file_ids.discard(fid)
            self.checked_file_sizes.pop(fid, None)
        self._update_sticky_bar()

    def _on_thumb_item_selected(self) -> None:
        items = self.thumb_grid.selectedItems()
        if not items or not self.selected_disk:
            return
        data = items[0].data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        fid = int(data[0])
        rec = next((f for f in self.current_files if f.id == fid), None)
        if rec is not None:
            self._preview_record(rec)

    def _update_sticky_bar(self) -> None:
        cnt = len(self.checked_file_ids)
        tot_sz = sum(self.checked_file_sizes.values())
        self.table_info_lbl.setText(
            f"Showing {len(self.current_files):,} file(s) (view cap {PAGE_SIZE:,}; Recovery Center exports full match) | "
            f"Checked: {cnt:,} ({format_bytes(tot_sz)})"
        )
        if hasattr(self, "sticky_sel_lbl"):
            self.sticky_sel_lbl.setText(f"Selected: <b>{cnt:,} file(s)</b> ({format_bytes(tot_sz)})")
        if hasattr(self, "sticky_recover_btn"):
            self.sticky_recover_btn.setText(
                f"⬇ Recover ({cnt:,} files)" if cnt > 0 else "⬇ Recover / Options..."
            )

    def _on_file_check_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if data is None:
            return
        if isinstance(data, tuple):
            fid, fsize = int(data[0]), int(data[1])
        else:
            fid, fsize = int(data), 0
        if item.checkState() == Qt.CheckState.Checked:
            self.checked_file_ids.add(fid)
            self.checked_file_sizes[fid] = fsize
        else:
            self.checked_file_ids.discard(fid)
            self.checked_file_sizes.pop(fid, None)
        self._update_sticky_bar()

    def _bulk_check_visible(self, checked: bool) -> None:
        self.files_table.blockSignals(True)
        for row in range(self.files_table.rowCount()):
            it = self.files_table.item(row, 0)
            if not it:
                continue
            data = it.data(Qt.ItemDataRole.UserRole)
            fid, fsize = (int(data[0]), int(data[1])) if isinstance(data, tuple) else (int(data), 0)
            if checked:
                it.setCheckState(Qt.CheckState.Checked)
                self.checked_file_ids.add(fid)
                self.checked_file_sizes[fid] = fsize
            else:
                it.setCheckState(Qt.CheckState.Unchecked)
                self.checked_file_ids.discard(fid)
                self.checked_file_sizes.pop(fid, None)
        self.files_table.blockSignals(False)
        if self.view_mode == "grid" and hasattr(self, "thumb_grid"):
            self.thumb_grid.blockSignals(True)
            for i in range(self.thumb_grid.count()):
                it = self.thumb_grid.item(i)
                it.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            self.thumb_grid.blockSignals(False)
        self._update_sticky_bar()

    # ── Live Preview & Safe Header Repair ──────────────────────────────

    def _on_file_selected(self) -> None:
        rows = self.files_table.selectionModel().selectedRows()
        if not rows or not self.selected_disk:
            return
        idx = rows[0].row()
        if not (0 <= idx < len(self.current_files)):
            return
        self._preview_record(self.current_files[idx])

    def _preview_record(self, rec: RecoverableFile) -> None:
        if not self.selected_disk:
            return
        self._last_preview_rec = rec
        self.preview_meta.setText(
            f"<b>File Name:</b> {rec.name}<br>"
            f"<b>File Size:</b> {format_bytes(rec.size_bytes)} | <b>File Type:</b> {rec.extension.upper() or rec.category}<br>"
            f"<b>Original Path:</b> {rec.folder_path or '/'}<br>"
            f"<b>File Integrity Status:</b> {rec.status} ({rec.probability}%)<br>"
            f"<b>Preview Availability:</b> Loading..."
        )
        self.preview_img_lbl.setText("Loading read-only preview...")
        self.preview_img_lbl.setPixmap(QPixmap())
        self.doc_preview_edit.setPlainText("Loading...")
        self.hex_edit.setPlainText("Loading...")

        self.preview_worker = PreviewWorker(self.selected_disk, rec, self)
        self.preview_worker.ready.connect(self._on_preview_ready)
        self.preview_worker.start()

    def _on_preview_ready(self, data: PreviewData) -> None:
        rec = getattr(self, "_last_preview_rec", None)
        if rec is not None:
            self.preview_meta.setText(
                f"<b>File Name:</b> {rec.name}<br>"
                f"<b>File Size:</b> {format_bytes(rec.size_bytes)} | <b>File Type:</b> {rec.extension.upper() or rec.category}<br>"
                f"<b>Original Path:</b> {rec.folder_path or '/'}<br>"
                f"<b>File Integrity Status:</b> {rec.status} ({rec.probability}%)<br>"
                f"<b>Preview Availability:</b> {data.availability}"
            )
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
            self.doc_preview_edit.setPlainText(data.summary)
            self.hex_edit.setPlainText(f"{data.summary}\n\n{data.hex_dump}")
            self.preview_tabs.setCurrentIndex(0)
        elif data.kind in ("text", "archive", "audio"):
            self.preview_img_lbl.setText(data.summary)
            self.doc_preview_edit.setPlainText(data.text_content or data.summary)
            self.hex_edit.setPlainText(data.hex_dump or "")
            self.preview_tabs.setCurrentIndex(1)
        else:
            self.preview_img_lbl.setText(data.summary)
            self.doc_preview_edit.setPlainText(data.summary)
            self.hex_edit.setPlainText(data.hex_dump or data.summary)
            self.preview_tabs.setCurrentIndex(0)

    def _check_or_repair_previewed_file(self) -> None:
        rec = getattr(self, "_last_preview_rec", None)
        if rec is None or self.selected_disk is None:
            QMessageBox.information(self, "No File Selected", "Select a file from the results first.")
            return
        if rec.size_bytes > 64 * 1024 * 1024:
            QMessageBox.information(self, "Large File", "Use 'Repair damaged headers' in Recovery Center for files larger than 64 MB.")
            return
        with open_disk_readonly(self.selected_disk) as reader:
            raw = read_file_sample(reader, rec, max_bytes=64 * 1024 * 1024)
        rep = attempt_file_repair(raw, rec.extension)
        if rep.repaired:
            ans = QMessageBox.question(
                self,
                f"Header Repair Available — {rep.status}",
                f"File: {rec.name}\nDiagnosis: {rep.summary}\n{rep.details}\n\n"
                "Source SSD stays strictly untouched (READ-ONLY). Save repaired copy to a safe different drive now?",
            )
            if ans == QMessageBox.StandardButton.Yes:
                folder = QFileDialog.getExistingDirectory(self, "Select Destination Folder (DIFFERENT physical drive)")
                if folder:
                    safe, msg = verify_safe_destination(self.selected_disk, folder)
                    if not safe:
                        QMessageBox.critical(self, "SAFETY BLOCK", msg)
                        return
                    from ..safety import get_unique_destination_path, sanitize_filename
                    out = get_unique_destination_path(Path(folder) / sanitize_filename(f"repaired_{rec.name}"))
                    out.write_bytes(rep.data)
                    QMessageBox.information(self, "Saved Repaired Copy ✓", f"Repaired file saved cleanly to:\n{out}")
        else:
            QMessageBox.information(
                self,
                f"Header Diagnostics — {rep.status}",
                f"File: {rec.name}\nStatus: {rep.status}\n{rep.summary}\n\n{rep.details}",
            )

    # ── Scan History Page ──────────────────────────────────────────────

    def _refresh_scan_history_table(self) -> None:
        if not hasattr(self, "scan_hist_table"):
            return
        sessions = self.db.list_sessions()
        self.scan_hist_table.setRowCount(len(sessions))
        for r, s in enumerate(sessions):
            vals = [
                str(s["id"]),
                f"{s['device_model']} ({s['device_id']})",
                str(s["started_at"])[:19].replace("T", " "),
                str(s["scan_mode"]),
                str(s.get("partitions_found", 0)),
                f"{int(s.get('files_found') or 0):,}",
                f"{float(s.get('progress_percent') or 0.0):.1f}%",
                str(s.get("scan_status") or "Completed"),
                f"{int(s.get('recovered_count') or 0):,}",
            ]
            for c, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                it.setData(Qt.ItemDataRole.UserRole, s["id"])
                self.scan_hist_table.setItem(r, c, it)

    def _get_selected_history_session_id(self) -> Optional[int]:
        rows = self.scan_hist_table.selectionModel().selectedRows()
        if not rows:
            return None
        it = self.scan_hist_table.item(rows[0].row(), 0)
        return int(it.data(Qt.ItemDataRole.UserRole)) if it else None

    def _reopen_selected_session(self) -> None:
        sid = self._get_selected_history_session_id()
        if sid is None:
            QMessageBox.information(self, "Select Session", "Select a saved scan session from the table.")
            return
        summary = self.db.get_session_summary(sid)
        # Ensure source disk is selected or auto-attach image if disk image
        if Path(summary.device_id).is_file():
            if not any(d.device_id == summary.device_id for d in self.disks):
                self.disks.insert(0, inspect_image_file(summary.device_id))
                self._populate_drives_table()
        for i, d in enumerate(self.disks):
            if d.device_id == summary.device_id:
                self.drives_table.selectRow(i)
                break
        self.current_session_id = sid
        self._load_session_results(sid)
        self._navigate_to("deep_scan")

    def _resume_selected_session(self) -> None:
        sid = self._get_selected_history_session_id()
        if sid is None:
            QMessageBox.information(self, "Select Session", "Select a paused or stopped scan session.")
            return
        summary = self.db.get_session_summary(sid)
        if summary.scan_status == "Completed":
            QMessageBox.information(self, "Already Completed", "This scan session is already completed. Click 'Reopen Selected Scan'.")
            return
        if Path(summary.device_id).is_file() and not any(d.device_id == summary.device_id for d in self.disks):
            self.disks.insert(0, inspect_image_file(summary.device_id))
            self._populate_drives_table()
        for i, d in enumerate(self.disks):
            if d.device_id == summary.device_id:
                self.drives_table.selectRow(i)
                break
        if not self.selected_disk or self.selected_disk.device_id != summary.device_id:
            QMessageBox.warning(self, "Disk Unavailable", f"Connect disk '{summary.device_id}' first to resume.")
            return
        mode = ScanMode(summary.scan_mode)
        self._navigate_to("deep_scan" if mode in (ScanMode.UNIFIED, ScanMode.DEEP, ScanMode.FULL_DISK) else "quick_scan")
        self._start_scan(mode, resume_session_id=sid)

    def _delete_selected_session(self) -> None:
        sid = self._get_selected_history_session_id()
        if sid is None:
            return
        if QMessageBox.question(self, "Delete Session", f"Delete saved scan session #{sid} from SQLite?") == QMessageBox.StandardButton.Yes:
            self.db.delete_session(sid)
            if self.current_session_id == sid:
                self.current_session_id = None
            self._refresh_scan_history_table()

    # ── Recovery Center ────────────────────────────────────────────────

    def _sync_recovery_selectors(self) -> None:
        if self.current_session_id is None:
            return
        self.rc_folder_combo.clear()
        for fp, cnt in self.db.get_folder_paths(self.current_session_id, hide_os_files=self.hide_os_chk.isChecked()):
            if fp:
                self.rc_folder_combo.addItem(f"{fp} ({cnt:,})", fp)
        self.rc_part_combo.clear()
        for p in self.current_partitions:
            self.rc_part_combo.addItem(
                f"{p.filesystem} — {p.label or 'Unknown'} @ LBA {p.start_lba:,} ({p.detected_files_count:,} files)",
                p.start_offset,
            )

    def _choose_destination(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, "Select Recovery Destination (MUST be a DIFFERENT physical drive)"
        )
        if folder:
            self.dest_edit.setText(folder)

    def _update_dest_safety_badge(self) -> None:
        dest = self.dest_edit.text().strip()
        if not dest or not self.selected_disk:
            self.dest_safety_lbl.setText("Safety check: select a source disk and destination folder.")
            self.dest_safety_lbl.setStyleSheet("")
            if hasattr(self, "ws_dest_lbl"):
                self.ws_dest_lbl.setText("Destination: Not set (Another physical drive required)")
            return
        safe, msg = verify_safe_destination(self.selected_disk, dest)
        self.dest_safety_lbl.setText(msg)
        self.dest_safety_lbl.setStyleSheet("color:#3fb950; font-weight:600;" if safe else "color:#f85149; font-weight:700;")
        if hasattr(self, "ws_dest_lbl"):
            flag = "SAFE ✓" if safe else "BLOCKED !"
            self.ws_dest_lbl.setText(f"Save To ({flag}): {dest}")

    def _quick_recover_from_workspace(self) -> None:
        """EaseUS-style sticky 'Recover' button inside the 3-pane scan workspace."""
        if self.current_session_id is None or self.selected_disk is None:
            QMessageBox.information(self, "No Results", "Run a scan or open a saved session first.")
            return
        if not self.checked_file_ids:
            self._navigate_to("recovery_center")
            return
        dest = self.dest_edit.text().strip()
        if not dest:
            folder = QFileDialog.getExistingDirectory(
                self, "Select Recovery Destination (MUST be a DIFFERENT physical drive)"
            )
            if not folder:
                return
            self.dest_edit.setText(folder)
        use_repair = self.ws_repair_chk.isChecked() if hasattr(self, "ws_repair_chk") else False
        if hasattr(self, "attempt_repair_chk"):
            self.attempt_repair_chk.setChecked(use_repair)
        self._start_recovery_mode("selected")

    def _recover_from_file_paths_page(self) -> None:
        self._navigate_to("recovery_center")
        if self.current_folder_filter:
            for i in range(self.rc_folder_combo.count()):
                if self.rc_folder_combo.itemData(i) == self.current_folder_filter:
                    self.rc_folder_combo.setCurrentIndex(i)
                    break

    def _start_recovery_mode(self, mode: str) -> None:
        if self.current_session_id is None or self.selected_disk is None:
            QMessageBox.warning(self, "No Scan Results", "Run a scan or reopen a saved session first.")
            return
        dest = self.dest_edit.text().strip()
        if not dest:
            QMessageBox.warning(self, "Destination Required", "Choose a destination folder on a DIFFERENT physical drive.")
            return
        safe, reason = verify_safe_destination(self.selected_disk, dest)
        if not safe:
            QMessageBox.critical(self, "SAFETY BLOCK — Same Drive Detected", reason)
            return

        hide_os = self.hide_os_chk.isChecked()
        hide_dups = self.hide_dups_chk.isChecked()

        if mode == "selected":
            if not self.checked_file_ids:
                QMessageBox.information(self, "No Files Checked", "Check files in the Scan Workspace or use another recovery option.")
                return
            files = self.db.get_files_by_ids(self.current_session_id, list(self.checked_file_ids))
        elif mode == "all":
            files = self.db.query_files(
                session_id=self.current_session_id,
                category=self.current_category,
                folder_prefix=self.current_folder_filter,
                min_probability=self.prob_slider.value(),
                deleted_only=self.deleted_only_chk.isChecked(),
                hide_os_files=hide_os,
                hide_duplicates=hide_dups,
                partition_offset=self.current_partition_filter,
                bucket_filter=self.current_bucket_filter,
                size_filter=self.current_size_filter,
                date_filter=self.current_date_filter,
            )
        elif mode == "by_type":
            cat = self.rc_type_combo.currentText()
            files = self.db.query_files(
                session_id=self.current_session_id, category=cat, hide_os_files=hide_os, hide_duplicates=hide_dups
            )
        elif mode == "by_folder":
            fp = self.rc_folder_combo.currentData()
            if not fp:
                QMessageBox.information(self, "No Folder", "No folder selected.")
                return
            files = self.db.query_files(
                session_id=self.current_session_id, folder_prefix=fp, hide_os_files=hide_os, hide_duplicates=hide_dups
            )
        else:  # by_partition
            poff = self.rc_part_combo.currentData()
            if poff is None:
                QMessageBox.information(self, "No Partition", "No partition selected.")
                return
            files = self.db.query_files(
                session_id=self.current_session_id, partition_offset=poff, hide_os_files=hide_os, hide_duplicates=hide_dups
            )

        if not files:
            QMessageBox.information(self, "Nothing to Recover", "No matching files found for recovery.")
            return

        repair_on = self.attempt_repair_chk.isChecked() if hasattr(self, "attempt_repair_chk") else False
        confirm = QMessageBox.question(
            self,
            "Confirm Safe Recovery",
            f"Recover {len(files):,} file(s) to:\n{dest}\n\n"
            f"Safety check: {reason}\n"
            f"Header Repair on destination copies: {'ENABLED' if repair_on else 'Disabled'}\n"
            "Existing files will NOT be overwritten. Continue?",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return

        self._set_busy(True)
        self.rec_progress_bar.setValue(0)
        self.recovery_worker = RecoveryWorker(
            db=self.db,
            session_id=self.current_session_id,
            disk=self.selected_disk,
            files=files,
            destination=dest,
            preserve_folders=self.preserve_folders_chk.isChecked(),
            attempt_repair=repair_on,
            parent=self,
        )
        self.recovery_worker.progress.connect(self._on_recovery_progress)
        self.recovery_worker.finished_ok.connect(self._on_recovery_done)
        self.recovery_worker.failed.connect(self._on_recovery_failed)
        self.recovery_worker.start()

    def _on_recovery_progress(self, done: int, total: int, name: str, bytes_written: int) -> None:
        pct = int((done / max(1, total)) * 100)
        self.rec_progress_bar.setValue(pct)
        self.rec_progress_lbl.setText(
            f"Recovering ({done:,}/{total:,}): {name} | Written: {format_bytes(bytes_written)}"
        )

    def _on_recovery_done(self, res: RecoveryResult) -> None:
        self._set_busy(False)
        self._refresh_recovery_history_table()
        self._refresh_scan_history_table()
        self.rec_progress_bar.setValue(100)
        self.rec_progress_lbl.setText(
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
        self.rec_progress_lbl.setText(f"Recovery failed: {err}")
        QMessageBox.critical(self, "Recovery Error", err)

    def _refresh_recovery_history_table(self) -> None:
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

    # ── Settings, Theme & Reports ──────────────────────────────────────

    def _toggle_theme(self) -> None:
        self._apply_theme("light" if self.current_theme == "dark" else "dark")

    def _on_theme_combo(self, idx: int) -> None:
        self._apply_theme("light" if idx == 1 else "dark")

    def _apply_theme(self, theme_name: str) -> None:
        self.current_theme = "light" if theme_name == "light" else "dark"
        self.setStyleSheet(get_stylesheet(self.current_theme))
        self.db.set_setting("theme", self.current_theme)
        if hasattr(self, "theme_combo"):
            self.theme_combo.blockSignals(True)
            self.theme_combo.setCurrentIndex(1 if self.current_theme == "light" else 0)
            self.theme_combo.blockSignals(False)

    def _on_default_block_changed(self, idx: int) -> None:
        val = {0: 1048576, 1: 4194304, 2: 8388608}.get(idx, 4194304)
        self.default_block_size = val
        self.db.set_setting("block_size", str(val))
        if hasattr(self, "block_combo"):
            self.block_combo.setCurrentIndex(idx)

    def _export_report(self) -> None:
        sid = self._get_selected_history_session_id() if self.pages.currentIndex() == self.page_indices.get("scan_history") else self.current_session_id
        if sid is None:
            sid = self.current_session_id
        if sid is None:
            QMessageBox.information(self, "No Scan", "Run a scan or select a session first.")
            return
        path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "Export Recovery Scan Report",
            f"partition_recovery_report_{sid}.html",
            "HTML Report (*.html);;JSON Report (*.json);;CSV Spreadsheet (*.csv)",
        )
        if not path:
            return
        try:
            if selected_filter.startswith("JSON") or path.lower().endswith(".json"):
                out = export_json_report(self.db, sid, path)
            elif selected_filter.startswith("CSV") or path.lower().endswith(".csv"):
                out = export_csv_report(self.db, sid, path)
            else:
                out = export_html_report(self.db, sid, path)
            QMessageBox.information(self, "Report Saved", f"Scan report exported to:\n{out}")
        except Exception as exc:
            QMessageBox.critical(self, "Report Error", str(exc))

    def closeEvent(self, event) -> None:
        self._cancel_active_task()
        if self.thumb_worker and self.thumb_worker.isRunning():
            self.thumb_worker.cancel()
            self.thumb_worker.wait(800)
        if self.preview_worker and self.preview_worker.isRunning():
            self.preview_worker.wait(500)
        if self.scan_worker and self.scan_worker.isRunning():
            self.scan_worker.wait(1000)
        if self.recovery_worker and self.recovery_worker.isRunning():
            self.recovery_worker.wait(1000)
        self.db.close()
        super().closeEvent(event)
