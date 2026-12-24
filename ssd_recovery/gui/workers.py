"""Background QThread workers for non-blocking disk scanning (with pause/resume/stop), imaging, recovery, and previews."""

from __future__ import annotations

import io
import threading
from typing import List, Optional, Tuple

from PySide6.QtCore import QThread, Signal

from ..database import RecoveryDatabase
from ..disk_io import open_disk_readonly
from ..engine import PreviewData, RecoveryScanner, RecoveryWriter, build_preview, read_file_sample
from ..imaging import DiskImager, ImageResult
from ..models import DiskInfo, LostPartition, RecoverableFile, RecoveryResult, ScanMode, ScanProgress


class ScanWorker(QThread):
    session_ready = Signal(int)  # emitted immediately once session_id created
    progress = Signal(object)    # ScanProgress
    finished_ok = Signal(int)    # session_id
    failed = Signal(str)

    def __init__(
        self,
        db: RecoveryDatabase,
        disk: DiskInfo,
        mode: ScanMode,
        block_size: int = 4 * 1024 * 1024,
        target_partition: Optional[LostPartition] = None,
        resume_session_id: Optional[int] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.db = db
        self.disk = disk
        self.mode = mode
        self.block_size = block_size
        self.target_partition = target_partition
        self.resume_session_id = resume_session_id
        self.cancel_event = threading.Event()
        self.pause_event = threading.Event()

    def pause(self) -> None:
        self.pause_event.set()

    def resume(self) -> None:
        self.pause_event.clear()

    def cancel(self) -> None:
        self.pause_event.clear()
        self.cancel_event.set()

    def run(self) -> None:
        try:
            scanner = RecoveryScanner(self.db, chunk_size=self.block_size)
            sid = scanner.scan(
                disk=self.disk,
                mode=self.mode,
                progress_cb=lambda p: self.progress.emit(p),
                cancel_event=self.cancel_event,
                pause_event=self.pause_event,
                target_partition=self.target_partition,
                resume_session_id=self.resume_session_id,
                session_started_cb=lambda s: self.session_ready.emit(s),
            )
            self.finished_ok.emit(sid)
        except Exception as exc:
            self.failed.emit(str(exc))


class RecoveryWorker(QThread):
    progress = Signal(int, int, str, int)  # done, total, current_name, bytes_written
    finished_ok = Signal(object)           # RecoveryResult
    failed = Signal(str)

    def __init__(
        self,
        db: RecoveryDatabase,
        session_id: int,
        disk: DiskInfo,
        files: List[RecoverableFile],
        destination: str,
        preserve_folders: bool = True,
        attempt_repair: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self.db = db
        self.session_id = session_id
        self.disk = disk
        self.files = files
        self.destination = destination
        self.preserve_folders = preserve_folders
        self.attempt_repair = attempt_repair
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        try:
            writer = RecoveryWriter(self.db)
            res = writer.recover_files(
                session_id=self.session_id,
                source_disk=self.disk,
                files=self.files,
                destination_root=self.destination,
                preserve_folders=self.preserve_folders,
                progress_cb=lambda d, t, n, b: self.progress.emit(d, t, n, b),
                cancel_event=self.cancel_event,
                attempt_repair=self.attempt_repair,
            )
            self.finished_ok.emit(res)
        except Exception as exc:
            self.failed.emit(str(exc))


class ImagingWorker(QThread):
    progress = Signal(int, int, float, int, str)  # copied, total, speed_mb_s, bad_cnt, msg
    finished_ok = Signal(object)                  # ImageResult
    failed = Signal(str)

    def __init__(
        self,
        source_disk: DiskInfo,
        output_path: str,
        resume: bool = False,
        verify_after: bool = True,
        parent=None,
    ):
        super().__init__(parent)
        self.source_disk = source_disk
        self.output_path = output_path
        self.resume = resume
        self.verify_after = verify_after
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        try:
            imager = DiskImager()
            res = imager.create_image(
                source_disk=self.source_disk,
                output_path=self.output_path,
                progress_cb=lambda c, t, s, b, m: self.progress.emit(c, t, s, b, m),
                cancel_event=self.cancel_event,
                resume=self.resume,
                verify_after=self.verify_after,
            )
            self.finished_ok.emit(res)
        except Exception as exc:
            self.failed.emit(str(exc))


class PreviewWorker(QThread):
    ready = Signal(object)  # PreviewData

    def __init__(self, disk: DiskInfo, rec: RecoverableFile, parent=None):
        super().__init__(parent)
        self.disk = disk
        self.rec = rec

    def run(self) -> None:
        try:
            with open_disk_readonly(self.disk) as reader:
                preview = build_preview(reader, self.rec)
            self.ready.emit(preview)
        except Exception as exc:
            self.ready.emit(PreviewData(kind="error", summary=f"Preview failed: {exc}"))


class ThumbBatchWorker(QThread):
    """Generates in-memory 96x96 PNG thumbnails read-only for the Thumbnail Grid Gallery."""

    thumb_ready = Signal(int, bytes)  # (file_id, png_bytes)

    THUMB_EXTS = {"jpg", "jpeg", "png", "gif", "bmp", "webp", "tif", "tiff"}

    def __init__(self, disk: DiskInfo, files: List[RecoverableFile], parent=None):
        super().__init__(parent)
        self.disk = disk
        self.files = files[:80]
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        try:
            from PIL import Image
        except Exception:
            return
        try:
            with open_disk_readonly(self.disk) as reader:
                for rec in self.files:
                    if self.cancel_event.is_set():
                        break
                    if rec.id is None or rec.extension.lower().lstrip(".") not in self.THUMB_EXTS:
                        continue
                    try:
                        raw = read_file_sample(reader, rec, max_bytes=4 * 1024 * 1024)
                        if not raw:
                            continue
                        with Image.open(io.BytesIO(raw)) as im:
                            thumb = im.convert("RGB")
                            thumb.thumbnail((112, 92))
                            buf = io.BytesIO()
                            thumb.save(buf, format="PNG")
                            self.thumb_ready.emit(int(rec.id), buf.getvalue())
                    except Exception:
                        continue
        except Exception:
            pass
