"""Safety dialogs, disk imager dialog, and Hindi quick-help modal."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)

from .. import APP_NAME
from ..imaging import ImageResult
from ..models import DiskInfo, format_bytes
from ..safety import SAFETY_RULES, TRIM_WARNING_MESSAGE, verify_safe_destination, verify_safe_image_target
from .workers import ImagingWorker


def show_safety_checklist_dialog(parent, action_title: str) -> bool:
    """Confirm user understands read-only safety guidance before starting recovery/scan."""
    rules_html = "".join(f"<li>{r}</li>" for r in SAFETY_RULES)
    msg = QMessageBox(parent)
    msg.setWindowTitle(f"{APP_NAME} — Safety Notice")
    msg.setIcon(QMessageBox.Icon.Information)
    msg.setText(f"<b>Proceed with: {action_title}</b>")
    msg.setInformativeText(
        f"<ul>{rules_html}</ul><p style='color:#e3b341;'>{TRIM_WARNING_MESSAGE}</p>"
    )
    msg.setStandardButtons(QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel)
    msg.setDefaultButton(QMessageBox.StandardButton.Ok)
    return msg.exec() == QMessageBox.StandardButton.Ok


class DiskImageDialog(QDialog):
    """Modal wizard to create or resume a sector-by-sector read-only backup image (.img)."""

    def __init__(self, source_disk: DiskInfo, parent=None):
        super().__init__(parent)
        self.source_disk = source_disk
        self.worker: ImagingWorker | None = None
        self.created_image_path: str | None = None

        self.setWindowTitle("Create / Resume Read-Only Disk Image (Backup)")
        self.setMinimumWidth(580)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        info = QLabel(
            f"<b>Source Disk (READ-ONLY):</b> {source_disk.model} "
            f"({format_bytes(source_disk.size_bytes)}) — <code>{source_disk.device_id}</code><br>"
            "<i>Creating a raw disk image (.img) preserves the current state of your SSD "
            "before prolonged recovery analysis. Save it onto a DIFFERENT physical drive with "
            "enough free space!</i>"
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        row = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText("Select destination .img file on a different drive...")
        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self._browse)
        row.addWidget(self.path_edit)
        row.addWidget(browse_btn)
        layout.addLayout(row)

        opts = QHBoxLayout()
        self.resume_chk = QCheckBox("Resume interrupted image (uses .map.json checkpoint)")
        self.verify_chk = QCheckBox("Verify SHA-256 after imaging")
        self.verify_chk.setChecked(True)
        opts.addWidget(self.resume_chk)
        opts.addWidget(self.verify_chk)
        layout.addLayout(opts)

        self.status_lbl = QLabel("Ready to image. Source will be opened strictly read-only.")
        self.status_lbl.setWordWrap(True)
        layout.addWidget(self.status_lbl)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        layout.addWidget(self.progress)

        btns = QHBoxLayout()
        btns.addStretch()
        self.start_btn = QPushButton("Start Backup Image")
        self.start_btn.setObjectName("PrimaryBtn")
        self.start_btn.clicked.connect(self._start)
        self.cancel_btn = QPushButton("Close")
        self.cancel_btn.clicked.connect(self._cancel_or_close)
        btns.addWidget(self.start_btn)
        btns.addWidget(self.cancel_btn)
        layout.addLayout(btns)

    def _browse(self) -> None:
        default_name = f"{Path(self.source_disk.model.replace(' ', '_')).name}_backup.img"
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Disk Image (.img)", default_name, "Disk Images (*.img *.dd *.raw)"
        )
        if path:
            self.path_edit.setText(path)

    def _start(self) -> None:
        out_path = self.path_edit.text().strip()
        if not out_path:
            QMessageBox.warning(self, "Missing Path", "Please choose a destination file on another drive.")
            return
        resume = self.resume_chk.isChecked()
        if resume:
            safe, msg = verify_safe_destination(self.source_disk, Path(out_path).parent)
        else:
            safe, msg = verify_safe_image_target(self.source_disk, out_path)
        if not safe:
            QMessageBox.critical(self, "Safety Check Blocked", msg)
            return

        self.start_btn.setEnabled(False)
        self.cancel_btn.setText("Cancel Imaging")
        self.worker = ImagingWorker(
            self.source_disk, out_path, resume=resume, verify_after=self.verify_chk.isChecked(), parent=self
        )
        self.worker.progress.connect(self._on_progress)
        self.worker.finished_ok.connect(self._on_done)
        self.worker.failed.connect(self._on_failed)
        self.worker.start()

    def _on_progress(self, copied: int, total: int, speed: float, bad_cnt: int, msg: str) -> None:
        pct = int((copied / max(1, total)) * 100)
        self.progress.setValue(pct)
        self.status_lbl.setText(
            f"{msg} | {format_bytes(copied)} / {format_bytes(total)} | {speed:.1f} MB/s | Bad sectors: {bad_cnt}"
        )

    def _on_done(self, res: ImageResult) -> None:
        self.start_btn.setEnabled(True)
        self.cancel_btn.setText("Close")
        if res.cancelled:
            self.status_lbl.setText(
                f"Imaging paused/cancelled at {format_bytes(res.bytes_copied)}. "
                "Checkpoint saved — enable 'Resume interrupted image' to continue later."
            )
            return
        self.created_image_path = res.output_path
        self.progress.setValue(100)
        ver_txt = "VERIFIED ✓" if res.verified else "Checksum computed"
        self.status_lbl.setText(
            f"Completed! {format_bytes(res.bytes_copied)} | Bad: {res.bad_sectors_count} | "
            f"Zeroed: {res.zero_blocks_ratio * 100:.1f}% | {ver_txt}"
        )
        QMessageBox.information(
            self,
            "Disk Image Created",
            f"Backup image saved safely to:\n{res.output_path}\n\n"
            f"Bad sector map:\n{res.map_path}\n\n"
            f"Resumed: {'Yes' if res.resumed else 'No'} | Verified: {'Yes' if res.verified else 'No'}\n"
            f"SHA-256:\n{res.sha256}",
        )

    def _on_failed(self, err: str) -> None:
        self.start_btn.setEnabled(True)
        self.cancel_btn.setText("Close")
        self.status_lbl.setText(f"Error: {err}")
        QMessageBox.critical(self, "Imaging Failed", err)

    def _cancel_or_close(self) -> None:
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            self.status_lbl.setText("Cancelling safely...")
        else:
            self.accept()


class HindiGuideDialog(QDialog):
    """Quick User Guide in Hindi inside the app."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("उपयोगकर्ता गाइड (Hindi Quick Guide)")
        self.resize(680, 520)
        layout = QVBoxLayout(self)
        browser = QTextBrowser()
        browser.setHtml(
            """
            <h2 style="color:#58a6ff;">SSD MASTER DATA RECOVERY — त्वरित मार्गदर्शिका</h2>
            <p style="color:#e3b341;"><b>अत्यंत महत्वपूर्ण सुरक्षा निर्देश:</b></p>
            <ul>
              <li>अपनी 256GB SSD को <b>Format</b>, <b>Initialize</b> या <b>New Partition</b> न बनाएं।</li>
              <li><b>CHKDSK</b> या किसी ऑटोमैटिक रिपेयर टूल को न चलाएं।</li>
              <li>यह सॉफ़्टवेयर आपकी मूल SSD को केवल <b>Read-Only (केवल पढ़ने योग्य)</b> मोड में खोलता है।</li>
              <li>रिकवर की गई फ़ाइलें हमेशा <b>किसी अलग हार्ड ड्राइव या दूसरी SSD</b> में सेव करें।</li>
            </ul>
            <h3 style="color:#3fb950;">डेटा रिकवर करने के चरण:</h3>
            <ol>
              <li>Windows पर ऐप को <b>Run as Administrator</b> से खोलें।</li>
              <li>ऊपर दी गई ड्राइव सूची से अपनी <b>256GB SSD</b> चुनें (या <i>Open Disk Image</i> से `.img` चुनें)।</li>
              <li>यदि समय हो तो पहले <b>Create Backup Image</b> बटन से दूसरी ड्राइव पर बैकअप इमेज बना लें।</li>
              <li>हटाए गए वॉल्यूम को खोजने के लिए <b>Lost Partition Scan</b> चलाएं (NTFS/FAT32/exFAT + Backup Boot Sector)।</li>
              <li>सभी फोटो, वीडियो, PDF, DOCX, ZIP/RAR को गहराई से खोजने के लिए <b>Deep Scan</b> चलाएं।</li>
              <li>फ़ाइल फ़िल्टर (Photos, Videos, Documents, Audio, Archives) और फ़ोल्डर ट्री का उपयोग करें।</li>
              <li>नीचे <b>Destination</b> में <b>दूसरी ड्राइव का फ़ोल्डर</b> चुनें और <b>Recover Selected</b> या <b>Recover All</b> दबाएं।</li>
              <li><b>Export Report</b> से HTML/JSON/CSV रिपोर्ट सेव करें।</li>
            </ol>
            <p style="color:#8b949e;">नोट: आधुनिक SSD पर डिलीट के बाद यदि TRIM चल चुका हो, तो 0x00 से भरे ब्लॉक वापस नहीं पाए जा सकते। यह टूल ऐसे ब्लॉक्स को ईमानदारी से <i>TRIM-Zeroed</i> के रूप में दिखाता है।</p>
            """
        )
        layout.addWidget(browser)
        close_btn = QPushButton("बंद करें (Close)")
        close_btn.clicked.connect(self.accept)
        layout.addWidget(close_btn)
