"""Modern Dark and Light QSS themes for Advanced SSD Data Recovery Tool."""

DARK_QSS = """
QMainWindow, QDialog, QWidget {
    background-color: #0d1117;
    color: #e6edf3;
    font-family: "Segoe UI", "Inter", "Noto Sans", Arial, sans-serif;
    font-size: 13px;
}

QLabel, QCheckBox { background-color: transparent; }

QFrame#HeaderBar {
    background-color: #161b22;
    border-bottom: 1px solid #30363d;
}

QLabel#AppTitle { font-size: 18px; font-weight: 700; color: #58a6ff; letter-spacing: 0.4px; }
QLabel#AppSubtitle { font-size: 11px; color: #8b949e; }

QLabel#ReadOnlyBadge {
    background-color: #0f2d1e;
    color: #3fb950;
    border: 1px solid #238636;
    border-radius: 12px;
    padding: 4px 12px;
    font-weight: 600;
    font-size: 11px;
}

QFrame#WorkflowBar {
    background-color: #111827;
    border: 1px solid #30363d;
    border-radius: 6px;
}
QLabel#WorkflowText { color: #79c0ff; font-size: 11px; font-weight: 600; }

QFrame#SafetyBanner {
    background-color: #261d0b;
    border: 1px solid #9e6a03;
    border-radius: 6px;
}
QLabel#SafetyBannerText { color: #e3b341; font-size: 12px; }

QFrame#Card, QGroupBox {
    background-color: #161b22;
    border: 1px solid #30363d;
    border-radius: 8px;
}
QGroupBox { margin-top: 10px; padding-top: 14px; font-weight: 600; color: #c9d1d9; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; }

QFrame#KpiCard { background-color: #161b22; border: 1px solid #30363d; border-radius: 8px; }
QLabel#KpiValue { font-size: 19px; font-weight: 700; color: #f0f6fc; }
QLabel#KpiLabel { font-size: 11px; color: #8b949e; }

QPushButton {
    background-color: #21262d;
    color: #e6edf3;
    border: 1px solid #30363d;
    border-radius: 6px;
    padding: 6px 12px;
    font-weight: 600;
}
QPushButton:hover { background-color: #30363d; border-color: #8b949e; }
QPushButton:disabled { color: #6e7681; background-color: #161b22; border-color: #21262d; }

QPushButton#PrimaryBtn { background-color: #1f6feb; border-color: #388bfd; color: #ffffff; }
QPushButton#PrimaryBtn:hover { background-color: #388bfd; }
QPushButton#SuccessBtn { background-color: #238636; border-color: #2ea043; color: #ffffff; }
QPushButton#SuccessBtn:hover { background-color: #2ea043; }
QPushButton#WarningBtn { background-color: #9e6a03; border-color: #d29922; color: #ffffff; }
QPushButton#WarningBtn:hover { background-color: #bb8009; }
QPushButton#DangerBtn { background-color: #da3633; border-color: #f85149; color: #ffffff; }
QPushButton#DangerBtn:hover { background-color: #f85149; }

QPushButton#FilterBtn {
    text-align: left;
    padding: 4px 8px;
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 5px;
    font-weight: 500;
    font-size: 12px;
}
QPushButton#FilterBtn:hover { background-color: #21262d; }
QPushButton#FilterBtn:checked { background-color: #1f3b64; border-color: #388bfd; color: #ffffff; font-weight: 600; }

QLineEdit, QComboBox, QSpinBox {
    background-color: #0d1117;
    color: #e6edf3;
    border: 1px solid #30363d;
    border-radius: 6px;
    padding: 5px 9px;
}
QLineEdit:focus, QComboBox:focus { border-color: #58a6ff; }

QTableWidget, QTreeWidget, QListWidget, QPlainTextEdit, QTextEdit {
    background-color: #0d1117;
    color: #e6edf3;
    border: 1px solid #30363d;
    border-radius: 6px;
    gridline-color: #21262d;
    selection-background-color: #1f3b64;
    selection-color: #ffffff;
}

QHeaderView::section {
    background-color: #161b22;
    color: #c9d1d9;
    border: none;
    border-right: 1px solid #21262d;
    border-bottom: 1px solid #30363d;
    padding: 6px 8px;
    font-weight: 600;
}

QTabWidget::pane { border: 1px solid #30363d; border-radius: 6px; background-color: #0d1117; }
QTabBar::tab {
    background-color: #161b22;
    color: #8b949e;
    border: 1px solid #30363d;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 6px 12px;
    margin-right: 3px;
    font-weight: 600;
}
QTabBar::tab:selected { background-color: #0d1117; color: #58a6ff; }

QProgressBar {
    background-color: #161b22;
    border: 1px solid #30363d;
    border-radius: 6px;
    text-align: center;
    color: #f0f6fc;
    font-weight: 600;
    height: 20px;
}
QProgressBar::chunk { background-color: #238636; border-radius: 5px; }

QScrollBar:vertical { background: #0d1117; width: 10px; }
QScrollBar::handle:vertical { background: #30363d; border-radius: 5px; min-height: 24px; }
QSplitter::handle { background-color: #21262d; }
QCheckBox { spacing: 6px; }
QStatusBar { background-color: #161b22; color: #8b949e; border-top: 1px solid #30363d; }

QTableView::indicator, QCheckBox::indicator {
    width: 15px; height: 15px; border: 1px solid #6e7681; border-radius: 3px; background-color: #0d1117;
}
QTableView::indicator:checked, QCheckBox::indicator:checked { background-color: #1f6feb; border-color: #58a6ff; }
"""

LIGHT_QSS = """
QMainWindow, QDialog, QWidget {
    background-color: #f3f6fa;
    color: #1f2328;
    font-family: "Segoe UI", "Inter", "Noto Sans", Arial, sans-serif;
    font-size: 13px;
}

QLabel, QCheckBox { background-color: transparent; }

QFrame#HeaderBar {
    background-color: #ffffff;
    border-bottom: 1px solid #d0d7de;
}

QLabel#AppTitle { font-size: 18px; font-weight: 700; color: #0969da; letter-spacing: 0.4px; }
QLabel#AppSubtitle { font-size: 11px; color: #57606a; }

QLabel#ReadOnlyBadge {
    background-color: #dafbe1;
    color: #116329;
    border: 1px solid #2da44e;
    border-radius: 12px;
    padding: 4px 12px;
    font-weight: 600;
    font-size: 11px;
}

QFrame#WorkflowBar {
    background-color: #ddf4ff;
    border: 1px solid #54aeff;
    border-radius: 6px;
}
QLabel#WorkflowText { color: #0969da; font-size: 11px; font-weight: 600; }

QFrame#SafetyBanner {
    background-color: #fff8c5;
    border: 1px solid #d4a72c;
    border-radius: 6px;
}
QLabel#SafetyBannerText { color: #7d4e00; font-size: 12px; }

QFrame#Card, QGroupBox {
    background-color: #ffffff;
    border: 1px solid #d0d7de;
    border-radius: 8px;
}
QGroupBox { margin-top: 10px; padding-top: 14px; font-weight: 600; color: #24292f; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; }

QFrame#KpiCard { background-color: #ffffff; border: 1px solid #d0d7de; border-radius: 8px; }
QLabel#KpiValue { font-size: 19px; font-weight: 700; color: #1f2328; }
QLabel#KpiLabel { font-size: 11px; color: #57606a; }

QPushButton {
    background-color: #f6f8fa;
    color: #24292f;
    border: 1px solid #d0d7de;
    border-radius: 6px;
    padding: 6px 12px;
    font-weight: 600;
}
QPushButton:hover { background-color: #eaeef2; border-color: #8c959f; }
QPushButton:disabled { color: #8c959f; background-color: #f6f8fa; border-color: #d0d7de; }

QPushButton#PrimaryBtn { background-color: #0969da; border-color: #0969da; color: #ffffff; }
QPushButton#PrimaryBtn:hover { background-color: #0860ca; }
QPushButton#SuccessBtn { background-color: #1a7f37; border-color: #1a7f37; color: #ffffff; }
QPushButton#SuccessBtn:hover { background-color: #166c2e; }
QPushButton#WarningBtn { background-color: #9a6700; border-color: #9a6700; color: #ffffff; }
QPushButton#WarningBtn:hover { background-color: #825600; }
QPushButton#DangerBtn { background-color: #cf222e; border-color: #cf222e; color: #ffffff; }
QPushButton#DangerBtn:hover { background-color: #a40e26; }

QPushButton#FilterBtn {
    text-align: left;
    padding: 4px 8px;
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 5px;
    font-weight: 500;
    font-size: 12px;
}
QPushButton#FilterBtn:hover { background-color: #eaeef2; }
QPushButton#FilterBtn:checked { background-color: #ddf4ff; border-color: #0969da; color: #0969da; font-weight: 600; }

QLineEdit, QComboBox, QSpinBox {
    background-color: #ffffff;
    color: #1f2328;
    border: 1px solid #d0d7de;
    border-radius: 6px;
    padding: 5px 9px;
}
QLineEdit:focus, QComboBox:focus { border-color: #0969da; }

QTableWidget, QTreeWidget, QListWidget, QPlainTextEdit, QTextEdit {
    background-color: #ffffff;
    color: #1f2328;
    border: 1px solid #d0d7de;
    border-radius: 6px;
    gridline-color: #eaeef2;
    selection-background-color: #ddf4ff;
    selection-color: #0969da;
}

QHeaderView::section {
    background-color: #f6f8fa;
    color: #24292f;
    border: none;
    border-right: 1px solid #eaeef2;
    border-bottom: 1px solid #d0d7de;
    padding: 6px 8px;
    font-weight: 600;
}

QTabWidget::pane { border: 1px solid #d0d7de; border-radius: 6px; background-color: #ffffff; }
QTabBar::tab {
    background-color: #eaeef2;
    color: #57606a;
    border: 1px solid #d0d7de;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 6px 12px;
    margin-right: 3px;
    font-weight: 600;
}
QTabBar::tab:selected { background-color: #ffffff; color: #0969da; }

QProgressBar {
    background-color: #eaeef2;
    border: 1px solid #d0d7de;
    border-radius: 6px;
    text-align: center;
    color: #1f2328;
    font-weight: 600;
    height: 20px;
}
QProgressBar::chunk { background-color: #1a7f37; border-radius: 5px; }

QScrollBar:vertical { background: #f3f6fa; width: 10px; }
QScrollBar::handle:vertical { background: #afb8c1; border-radius: 5px; min-height: 24px; }
QSplitter::handle { background-color: #d0d7de; }
QCheckBox { spacing: 6px; }
QStatusBar { background-color: #ffffff; color: #57606a; border-top: 1px solid #d0d7de; }

QTableView::indicator, QCheckBox::indicator {
    width: 15px; height: 15px; border: 1px solid #8c959f; border-radius: 3px; background-color: #ffffff;
}
QTableView::indicator:checked, QCheckBox::indicator:checked { background-color: #0969da; border-color: #0969da; }
"""


def get_stylesheet(theme: str = "dark") -> str:
    return LIGHT_QSS if (theme or "").lower() == "light" else DARK_QSS
