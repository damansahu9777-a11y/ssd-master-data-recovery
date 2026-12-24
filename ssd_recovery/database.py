"""SQLite persistence layer for scan sessions, checkpoints, partitions, recoverable files, and logs."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from .models import DataRun, LostPartition, RecoverableFile, ScanSummary

DEFAULT_DB_PATH = Path.home() / ".ssd_master_recovery" / "scan_results.db"


class RecoveryDatabase:
    """Thread-safe SQLite store for scan sessions, checkpoints, and recovery history."""

    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _ensure_column(self, table: str, column: str, col_def: str) -> None:
        cols = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS scan_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id TEXT NOT NULL,
                    device_model TEXT NOT NULL,
                    disk_size_bytes INTEGER NOT NULL,
                    sector_size INTEGER NOT NULL DEFAULT 512,
                    scan_mode TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    total_bytes_scanned INTEGER DEFAULT 0,
                    bad_sectors_count INTEGER DEFAULT 0,
                    zeroed_ratio REAL DEFAULT 0.0,
                    notes_json TEXT DEFAULT '[]',
                    scan_status TEXT DEFAULT 'Running',
                    progress_percent REAL DEFAULT 0.0,
                    last_scanned_offset INTEGER DEFAULT 0,
                    block_size INTEGER DEFAULT 4194304,
                    target_partition_offset INTEGER,
                    found_folders_count INTEGER DEFAULT 0,
                    recoverable_files_count INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS lost_partitions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER NOT NULL,
                    start_offset INTEGER NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    sector_size INTEGER NOT NULL,
                    filesystem TEXT NOT NULL,
                    label TEXT DEFAULT '',
                    confidence INTEGER DEFAULT 0,
                    evidence TEXT DEFAULT '',
                    cluster_size INTEGER DEFAULT 0,
                    mft_offset INTEGER,
                    already_in_table INTEGER DEFAULT 0,
                    previous_drive_letter TEXT DEFAULT 'Unknown',
                    estimated_history TEXT DEFAULT 'Unknown',
                    detected_files_count INTEGER DEFAULT 0,
                    recoverable_files_count INTEGER DEFAULT 0,
                    partition_status TEXT DEFAULT 'Deleted / Lost',
                    FOREIGN KEY (session_id) REFERENCES scan_sessions(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS recoverable_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    extension TEXT NOT NULL,
                    category TEXT NOT NULL,
                    folder_path TEXT NOT NULL DEFAULT '',
                    size_bytes INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    filesystem TEXT NOT NULL,
                    status TEXT NOT NULL,
                    probability INTEGER NOT NULL,
                    is_deleted INTEGER DEFAULT 0,
                    disk_offset INTEGER DEFAULT 0,
                    partition_offset INTEGER DEFAULT 0,
                    mft_record INTEGER,
                    created_time TEXT DEFAULT '',
                    modified_time TEXT DEFAULT '',
                    notes TEXT DEFAULT '',
                    resident_data BLOB,
                    data_runs_json TEXT DEFAULT '[]',
                    is_os_file INTEGER DEFAULT 0,
                    is_duplicate INTEGER DEFAULT 0,
                    duplicate_of TEXT DEFAULT '',
                    content_hash TEXT DEFAULT '',
                    FOREIGN KEY (session_id) REFERENCES scan_sessions(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bad_sectors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER NOT NULL,
                    offset_bytes INTEGER NOT NULL,
                    length_bytes INTEGER NOT NULL,
                    error_message TEXT DEFAULT '',
                    FOREIGN KEY (session_id) REFERENCES scan_sessions(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS recovery_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER NOT NULL,
                    file_id INTEGER,
                    source_name TEXT NOT NULL,
                    destination_path TEXT NOT NULL,
                    status TEXT NOT NULL,
                    bytes_written INTEGER DEFAULT 0,
                    sha256 TEXT DEFAULT '',
                    message TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES scan_sessions(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_files_session_cat
                    ON recoverable_files(session_id, category);
                CREATE INDEX IF NOT EXISTS idx_files_session_ext
                    ON recoverable_files(session_id, extension);
                CREATE INDEX IF NOT EXISTS idx_files_session_folder
                    ON recoverable_files(session_id, folder_path);
                CREATE INDEX IF NOT EXISTS idx_files_session_offset
                    ON recoverable_files(session_id, disk_offset);
                CREATE INDEX IF NOT EXISTS idx_lost_parts_session
                    ON lost_partitions(session_id);
                """
            )
            # Safe schema migrations for earlier DB versions
            self._ensure_column("recoverable_files", "is_os_file", "INTEGER DEFAULT 0")
            self._ensure_column("recoverable_files", "is_duplicate", "INTEGER DEFAULT 0")
            self._ensure_column("recoverable_files", "duplicate_of", "TEXT DEFAULT ''")
            self._ensure_column("recoverable_files", "content_hash", "TEXT DEFAULT ''")
            self._ensure_column("lost_partitions", "previous_drive_letter", "TEXT DEFAULT 'Unknown'")
            self._ensure_column("lost_partitions", "estimated_history", "TEXT DEFAULT 'Unknown'")
            self._ensure_column("lost_partitions", "detected_files_count", "INTEGER DEFAULT 0")
            self._ensure_column("lost_partitions", "recoverable_files_count", "INTEGER DEFAULT 0")
            self._ensure_column("lost_partitions", "partition_status", "TEXT DEFAULT 'Deleted / Lost'")
            self._ensure_column("scan_sessions", "scan_status", "TEXT DEFAULT 'Completed'")
            self._ensure_column("scan_sessions", "progress_percent", "REAL DEFAULT 100.0")
            self._ensure_column("scan_sessions", "last_scanned_offset", "INTEGER DEFAULT 0")
            self._ensure_column("scan_sessions", "block_size", "INTEGER DEFAULT 4194304")
            self._ensure_column("scan_sessions", "target_partition_offset", "INTEGER")
            self._ensure_column("scan_sessions", "found_folders_count", "INTEGER DEFAULT 0")
            self._ensure_column("scan_sessions", "recoverable_files_count", "INTEGER DEFAULT 0")

            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_files_session_os ON recoverable_files(session_id, is_os_file)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_files_session_part ON recoverable_files(session_id, partition_offset)"
            )

    def create_session(
        self,
        device_id: str,
        device_model: str,
        disk_size_bytes: int,
        sector_size: int,
        scan_mode: str,
        block_size: int = 4 * 1024 * 1024,
        target_partition_offset: Optional[int] = None,
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO scan_sessions
                (device_id, device_model, disk_size_bytes, sector_size, scan_mode, started_at,
                 scan_status, progress_percent, last_scanned_offset, block_size, target_partition_offset)
                VALUES (?, ?, ?, ?, ?, ?, 'Running', 0.0, 0, ?, ?)
                """,
                (
                    device_id, device_model, disk_size_bytes, sector_size, scan_mode, now,
                    block_size, target_partition_offset,
                ),
            )
            return int(cur.lastrowid)

    def save_scan_checkpoint(
        self,
        session_id: int,
        scan_status: str,
        last_scanned_offset: int,
        total_bytes_scanned: int,
        progress_percent: float,
        bad_sectors_count: int = 0,
        zeroed_ratio: float = 0.0,
        found_folders_count: int = 0,
        recoverable_files_count: int = 0,
        notes: Optional[List[str]] = None,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE scan_sessions
                SET scan_status = ?, last_scanned_offset = ?, total_bytes_scanned = ?,
                    progress_percent = ?, bad_sectors_count = ?, zeroed_ratio = ?,
                    found_folders_count = ?, recoverable_files_count = ?, notes_json = ?
                WHERE id = ?
                """,
                (
                    scan_status,
                    last_scanned_offset,
                    total_bytes_scanned,
                    round(progress_percent, 2),
                    bad_sectors_count,
                    zeroed_ratio,
                    found_folders_count,
                    recoverable_files_count,
                    json.dumps(notes or []),
                    session_id,
                ),
            )

    def finalize_session(
        self,
        session_id: int,
        total_bytes_scanned: int,
        bad_sectors_count: int,
        zeroed_ratio: float,
        notes: Optional[List[str]] = None,
        scan_status: str = "Completed",
        progress_percent: float = 100.0,
        last_scanned_offset: int = 0,
        found_folders_count: Optional[int] = None,
        recoverable_files_count: Optional[int] = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn:
            if found_folders_count is None:
                found_folders_count = self._conn.execute(
                    "SELECT COUNT(DISTINCT folder_path) FROM recoverable_files WHERE session_id = ? AND folder_path != ''",
                    (session_id,),
                ).fetchone()[0]
            if recoverable_files_count is None:
                recoverable_files_count = self._conn.execute(
                    "SELECT COUNT(*) FROM recoverable_files WHERE session_id = ? AND probability >= 35",
                    (session_id,),
                ).fetchone()[0]
            self._conn.execute(
                """
                UPDATE scan_sessions
                SET finished_at = ?, total_bytes_scanned = ?, bad_sectors_count = ?,
                    zeroed_ratio = ?, notes_json = ?, scan_status = ?, progress_percent = ?,
                    last_scanned_offset = ?, found_folders_count = ?, recoverable_files_count = ?
                WHERE id = ?
                """,
                (
                    now,
                    total_bytes_scanned,
                    bad_sectors_count,
                    zeroed_ratio,
                    json.dumps(notes or []),
                    scan_status,
                    round(progress_percent, 2),
                    last_scanned_offset,
                    found_folders_count,
                    recoverable_files_count,
                    session_id,
                ),
            )

    def delete_session(self, session_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM scan_sessions WHERE id = ?", (session_id,))

    def add_lost_partition(self, session_id: int, part: LostPartition) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO lost_partitions
                (session_id, start_offset, size_bytes, sector_size, filesystem, label,
                 confidence, evidence, cluster_size, mft_offset, already_in_table,
                 previous_drive_letter, estimated_history, detected_files_count,
                 recoverable_files_count, partition_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    part.start_offset,
                    part.size_bytes,
                    part.sector_size,
                    part.filesystem,
                    part.label,
                    part.confidence,
                    part.evidence,
                    part.cluster_size,
                    part.mft_offset,
                    1 if part.already_in_table else 0,
                    part.previous_drive_letter or "Unknown",
                    part.estimated_history or "Unknown",
                    part.detected_files_count,
                    part.recoverable_files_count,
                    part.partition_status,
                ),
            )
            part.id = int(cur.lastrowid)
            return part.id

    def update_lost_partition_stats(
        self,
        part_id: int,
        detected_files_count: int,
        recoverable_files_count: int,
        estimated_history: Optional[str] = None,
        previous_drive_letter: Optional[str] = None,
        label: Optional[str] = None,
    ) -> None:
        with self._lock, self._conn:
            row = self._conn.execute("SELECT * FROM lost_partitions WHERE id = ?", (part_id,)).fetchone()
            if row is None:
                return
            self._conn.execute(
                """
                UPDATE lost_partitions
                SET detected_files_count = ?, recoverable_files_count = ?,
                    estimated_history = ?, previous_drive_letter = ?, label = ?
                WHERE id = ?
                """,
                (
                    detected_files_count,
                    recoverable_files_count,
                    estimated_history if estimated_history is not None else row["estimated_history"],
                    previous_drive_letter if previous_drive_letter is not None else row["previous_drive_letter"],
                    label if label is not None else row["label"],
                    part_id,
                ),
            )

    def add_files_batch(self, session_id: int, files: Iterable[RecoverableFile]) -> int:
        rows = []
        for f in files:
            rows.append(
                (
                    session_id,
                    f.name,
                    f.extension.lower().lstrip("."),
                    f.category,
                    f.folder_path,
                    f.size_bytes,
                    f.source,
                    f.filesystem,
                    f.status,
                    f.probability,
                    1 if f.is_deleted else 0,
                    f.disk_offset,
                    f.partition_offset,
                    f.mft_record,
                    f.created_time,
                    f.modified_time,
                    f.notes,
                    sqlite3.Binary(f.resident_data) if f.resident_data is not None else None,
                    json.dumps(f.to_runs_tuples()),
                    1 if f.is_os_file else 0,
                    1 if f.is_duplicate else 0,
                    f.duplicate_of,
                    f.content_hash,
                )
            )
        if not rows:
            return 0
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO recoverable_files
                (session_id, name, extension, category, folder_path, size_bytes,
                 source, filesystem, status, probability, is_deleted, disk_offset,
                 partition_offset, mft_record, created_time, modified_time, notes,
                 resident_data, data_runs_json, is_os_file, is_duplicate, duplicate_of, content_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        return len(rows)

    def add_bad_sectors(self, session_id: int, sectors: Iterable[Tuple[int, int, str]]) -> None:
        rows = [(session_id, off, length, err) for off, length, err in sectors]
        if not rows:
            return
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO bad_sectors (session_id, offset_bytes, length_bytes, error_message)
                VALUES (?, ?, ?, ?)
                """,
                rows,
            )

    def log_recovery(
        self,
        session_id: int,
        file_id: Optional[int],
        source_name: str,
        destination_path: str,
        status: str,
        bytes_written: int,
        sha256: str = "",
        message: str = "",
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO recovery_log
                (session_id, file_id, source_name, destination_path, status,
                 bytes_written, sha256, message, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    file_id,
                    source_name,
                    destination_path,
                    status,
                    bytes_written,
                    sha256,
                    message,
                    now,
                ),
            )

    def _row_to_file(self, row: sqlite3.Row) -> RecoverableFile:
        runs_raw = json.loads(row["data_runs_json"] or "[]")
        runs = [DataRun(disk_offset=r[0], length_bytes=r[1], is_sparse=bool(r[2])) for r in runs_raw]
        res_blob = row["resident_data"]
        keys = set(row.keys())
        return RecoverableFile(
            id=row["id"],
            name=row["name"],
            extension=row["extension"],
            category=row["category"],
            folder_path=row["folder_path"],
            size_bytes=row["size_bytes"],
            source=row["source"],
            filesystem=row["filesystem"],
            status=row["status"],
            probability=row["probability"],
            is_deleted=bool(row["is_deleted"]),
            disk_offset=row["disk_offset"],
            partition_offset=row["partition_offset"],
            mft_record=row["mft_record"],
            created_time=row["created_time"] or "",
            modified_time=row["modified_time"] or "",
            notes=row["notes"] or "",
            resident_data=bytes(res_blob) if res_blob is not None else None,
            data_runs=runs,
            is_os_file=bool(row["is_os_file"]) if "is_os_file" in keys else False,
            is_duplicate=bool(row["is_duplicate"]) if "is_duplicate" in keys else False,
            duplicate_of=row["duplicate_of"] or "" if "duplicate_of" in keys else "",
            content_hash=row["content_hash"] or "" if "content_hash" in keys else "",
        )

    def get_lost_partitions(self, session_id: int) -> List[LostPartition]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT * FROM lost_partitions WHERE session_id = ? ORDER BY start_offset ASC",
                (session_id,),
            )
            res: List[LostPartition] = []
            for r in cur.fetchall():
                keys = set(r.keys())
                res.append(
                    LostPartition(
                        id=r["id"],
                        start_offset=r["start_offset"],
                        size_bytes=r["size_bytes"],
                        sector_size=r["sector_size"],
                        filesystem=r["filesystem"],
                        label=r["label"],
                        confidence=r["confidence"],
                        evidence=r["evidence"],
                        cluster_size=r["cluster_size"],
                        mft_offset=r["mft_offset"],
                        already_in_table=bool(r["already_in_table"]),
                        previous_drive_letter=(r["previous_drive_letter"] or "Unknown") if "previous_drive_letter" in keys else "Unknown",
                        estimated_history=(r["estimated_history"] or "Unknown") if "estimated_history" in keys else "Unknown",
                        detected_files_count=int(r["detected_files_count"] or 0) if "detected_files_count" in keys else 0,
                        recoverable_files_count=int(r["recoverable_files_count"] or 0) if "recoverable_files_count" in keys else 0,
                        partition_status=(r["partition_status"] or "Deleted / Lost") if "partition_status" in keys else "Deleted / Lost",
                    )
                )
            return res

    def query_files(
        self,
        session_id: int,
        category: Optional[str] = None,
        extension: Optional[str] = None,
        folder_prefix: Optional[str] = None,
        search_text: Optional[str] = None,
        min_probability: int = 0,
        deleted_only: bool = False,
        hide_os_files: bool = False,
        hide_duplicates: bool = False,
        partition_offset: Optional[int] = None,
        source_filter: Optional[str] = None,
        bucket_filter: Optional[str] = None,
        size_filter: Optional[str] = None,
        date_filter: Optional[str] = None,
        order_by: str = "probability DESC, size_bytes DESC",
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[RecoverableFile]:
        clauses = ["session_id = ?"]
        params: list = [session_id]

        if category and category != "All":
            if category in ("Other", "Other Files"):
                clauses.append("(category = 'Other Files' OR category = 'Other')")
            elif category in ("Images", "Photos"):
                clauses.append("(category = 'Images' OR category = 'Photos')")
            else:
                clauses.append("category = ?")
                params.append(category)
        if extension:
            clauses.append("extension = ?")
            params.append(extension.lower().lstrip("."))
        if folder_prefix is not None and folder_prefix != "":
            clauses.append("(folder_path = ? OR folder_path LIKE ?)")
            params.extend([folder_prefix, folder_prefix.rstrip("/") + "/%"])
        if search_text:
            clauses.append("(name LIKE ? OR folder_path LIKE ? OR notes LIKE ?)")
            like = f"%{search_text}%"
            params.extend([like, like, like])
        if min_probability > 0:
            clauses.append("probability >= ?")
            params.append(min_probability)
        if deleted_only:
            clauses.append("is_deleted = 1")
        if hide_os_files:
            clauses.append("COALESCE(is_os_file, 0) = 0")
        if hide_duplicates:
            clauses.append("COALESCE(is_duplicate, 0) = 0")
        if partition_offset is not None:
            clauses.append("partition_offset = ?")
            params.append(partition_offset)
        if source_filter and source_filter != "All":
            clauses.append("source LIKE ?")
            params.append(f"%{source_filter}%")

        if bucket_filter and bucket_filter != "all":
            if bucket_filter == "existing":
                clauses.append("is_deleted = 0 AND source NOT LIKE '%RAW%'")
            elif bucket_filter == "deleted":
                clauses.append(
                    "is_deleted = 1 AND source NOT LIKE '%RAW%' AND LOWER(folder_path) NOT LIKE '%$recycle.bin%'"
                )
            elif bucket_filter == "recycle_bin":
                clauses.append("(LOWER(folder_path) LIKE '%$recycle.bin%' OR source = 'Windows $Recycle.Bin')")
            elif bucket_filter == "lost_partition":
                clauses.append(
                    "partition_offset IN (SELECT start_offset FROM lost_partitions "
                    "WHERE session_id = ? AND already_in_table = 0)"
                )
                params.append(session_id)
            elif bucket_filter == "raw_carved":
                clauses.append("source LIKE '%RAW%'")

        if size_filter and size_filter != "all":
            if size_filter == "lt_1mb":
                clauses.append("size_bytes < 1048576")
            elif size_filter == "1mb_10mb":
                clauses.append("size_bytes >= 1048576 AND size_bytes <= 10485760")
            elif size_filter == "gt_10mb":
                clauses.append("size_bytes > 10485760")

        if date_filter and date_filter != "all":
            from datetime import timedelta
            days = {"today": 1, "7d": 7, "30d": 30}.get(date_filter, 0)
            if days > 0:
                cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
                clauses.append("modified_time != '' AND modified_time >= ?")
                params.append(cutoff)

        allowed_orders = {
            "probability DESC, size_bytes DESC",
            "name ASC",
            "name DESC",
            "size_bytes DESC",
            "size_bytes ASC",
            "probability DESC",
            "probability ASC",
            "category ASC, name ASC",
            "disk_offset ASC",
            "modified_time DESC",
        }
        safe_order = order_by if order_by in allowed_orders else "probability DESC, size_bytes DESC"

        sql = f"SELECT * FROM recoverable_files WHERE {' AND '.join(clauses)} ORDER BY {safe_order}"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])

        with self._lock:
            cur = self._conn.execute(sql, params)
            return [self._row_to_file(r) for r in cur.fetchall()]

    def get_bucket_counts(self, session_id: int, hide_os_files: bool = False) -> Dict[str, int]:
        """Return counts for EaseUS virtual tree buckets."""
        extra = " AND COALESCE(is_os_file, 0) = 0" if hide_os_files else ""
        with self._lock:
            total = self._conn.execute(
                f"SELECT COUNT(*) FROM recoverable_files WHERE session_id = ?{extra}", (session_id,)
            ).fetchone()[0]
            existing = self._conn.execute(
                f"SELECT COUNT(*) FROM recoverable_files WHERE session_id = ? AND is_deleted = 0 AND source NOT LIKE '%RAW%'{extra}",
                (session_id,),
            ).fetchone()[0]
            recycle = self._conn.execute(
                f"SELECT COUNT(*) FROM recoverable_files WHERE session_id = ? AND (LOWER(folder_path) LIKE '%$recycle.bin%' OR source = 'Windows $Recycle.Bin'){extra}",
                (session_id,),
            ).fetchone()[0]
            deleted = self._conn.execute(
                f"SELECT COUNT(*) FROM recoverable_files WHERE session_id = ? AND is_deleted = 1 AND source NOT LIKE '%RAW%' AND LOWER(folder_path) NOT LIKE '%$recycle.bin%'{extra}",
                (session_id,),
            ).fetchone()[0]
            lost_p = self._conn.execute(
                f"SELECT COUNT(*) FROM recoverable_files WHERE session_id = ? AND partition_offset IN (SELECT start_offset FROM lost_partitions WHERE session_id = ? AND already_in_table = 0){extra}",
                (session_id, session_id),
            ).fetchone()[0]
            raw = self._conn.execute(
                f"SELECT COUNT(*) FROM recoverable_files WHERE session_id = ? AND source LIKE '%RAW%'{extra}",
                (session_id,),
            ).fetchone()[0]
            return {
                "all": int(total),
                "existing": int(existing),
                "deleted": int(deleted),
                "recycle_bin": int(recycle),
                "lost_partition": int(lost_p),
                "raw_carved": int(raw),
            }

    def get_files_by_ids(self, session_id: int, file_ids: List[int]) -> List[RecoverableFile]:
        if not file_ids:
            return []
        results: List[RecoverableFile] = []
        chunk = 500
        with self._lock:
            for i in range(0, len(file_ids), chunk):
                part = file_ids[i : i + chunk]
                placeholders = ",".join("?" for _ in part)
                cur = self._conn.execute(
                    f"SELECT * FROM recoverable_files WHERE session_id = ? AND id IN ({placeholders})",
                    [session_id, *part],
                )
                results.extend(self._row_to_file(r) for r in cur.fetchall())
        return results

    def get_category_counts(self, session_id: int, hide_os_files: bool = False) -> Dict[str, int]:
        extra = " AND COALESCE(is_os_file, 0) = 0" if hide_os_files else ""
        with self._lock:
            cur = self._conn.execute(
                f"SELECT category, COUNT(*) AS cnt FROM recoverable_files WHERE session_id = ?{extra} GROUP BY category",
                (session_id,),
            )
            counts = {r["category"]: r["cnt"] for r in cur.fetchall()}
            counts["All"] = sum(counts.values())
            return counts

    def get_extension_counts(self, session_id: int, hide_os_files: bool = False) -> List[Tuple[str, str, int]]:
        """Return (category, extension, count) sorted by category and count descending."""
        extra = " AND COALESCE(is_os_file, 0) = 0" if hide_os_files else ""
        with self._lock:
            cur = self._conn.execute(
                f"SELECT category, extension, COUNT(*) AS cnt FROM recoverable_files "
                f"WHERE session_id = ?{extra} GROUP BY category, extension ORDER BY category ASC, cnt DESC",
                (session_id,),
            )
            return [(r["category"], r["extension"] or "(none)", int(r["cnt"])) for r in cur.fetchall()]

    def get_folder_paths(self, session_id: int, hide_os_files: bool = False) -> List[Tuple[str, int]]:
        extra = " AND COALESCE(is_os_file, 0) = 0" if hide_os_files else ""
        with self._lock:
            cur = self._conn.execute(
                f"SELECT folder_path, COUNT(*) AS cnt FROM recoverable_files WHERE session_id = ?{extra} GROUP BY folder_path ORDER BY folder_path ASC",
                (session_id,),
            )
            return [(r["folder_path"], r["cnt"]) for r in cur.fetchall()]

    def get_known_offsets(self, session_id: int) -> set[int]:
        """Return starting disk offsets of filesystem-recovered files for carving deduplication."""
        with self._lock:
            cur = self._conn.execute(
                "SELECT disk_offset FROM recoverable_files WHERE session_id = ? AND disk_offset > 0",
                (session_id,),
            )
            return {int(r["disk_offset"]) for r in cur.fetchall()}

    def get_bad_sectors(self, session_id: int) -> List[Tuple[int, int, str]]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT offset_bytes, length_bytes, error_message FROM bad_sectors WHERE session_id = ? ORDER BY offset_bytes ASC",
                (session_id,),
            )
            return [(r["offset_bytes"], r["length_bytes"], r["error_message"]) for r in cur.fetchall()]

    def get_session_summary(self, session_id: int) -> ScanSummary:
        with self._lock:
            srow = self._conn.execute(
                "SELECT * FROM scan_sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if srow is None:
                raise ValueError(f"Scan session {session_id} not found")
            total_files = self._conn.execute(
                "SELECT COUNT(*) FROM recoverable_files WHERE session_id = ?", (session_id,)
            ).fetchone()[0]
            good_files = self._conn.execute(
                "SELECT COUNT(*) FROM recoverable_files WHERE session_id = ? AND probability >= 75",
                (session_id,),
            ).fetchone()[0]
            partial_files = self._conn.execute(
                "SELECT COUNT(*) FROM recoverable_files WHERE session_id = ? AND probability >= 35 AND probability < 75",
                (session_id,),
            ).fetchone()[0]
            poor_files = self._conn.execute(
                "SELECT COUNT(*) FROM recoverable_files WHERE session_id = ? AND probability < 35",
                (session_id,),
            ).fetchone()[0]
            os_files = self._conn.execute(
                "SELECT COUNT(*) FROM recoverable_files WHERE session_id = ? AND COALESCE(is_os_file, 0) = 1",
                (session_id,),
            ).fetchone()[0]
            lost_parts = self._conn.execute(
                "SELECT COUNT(*) FROM lost_partitions WHERE session_id = ?", (session_id,)
            ).fetchone()[0]
            notes = json.loads(srow["notes_json"] or "[]")
            keys = set(srow.keys())
            return ScanSummary(
                session_id=srow["id"],
                device_id=srow["device_id"],
                device_model=srow["device_model"],
                scan_mode=srow["scan_mode"],
                started_at=srow["started_at"],
                finished_at=srow["finished_at"] or "",
                total_bytes_scanned=srow["total_bytes_scanned"] or 0,
                disk_size_bytes=srow["disk_size_bytes"] or 0,
                lost_partitions_count=lost_parts,
                total_files_found=total_files,
                good_files_count=good_files,
                partial_files_count=partial_files,
                zeroed_or_poor_count=poor_files,
                bad_sectors_count=srow["bad_sectors_count"] or 0,
                zeroed_ratio=srow["zeroed_ratio"] or 0.0,
                os_files_count=os_files,
                scan_status=(srow["scan_status"] or "Completed") if "scan_status" in keys else "Completed",
                progress_percent=float(srow["progress_percent"] or 0.0) if "progress_percent" in keys else 100.0,
                found_folders_count=int(srow["found_folders_count"] or 0) if "found_folders_count" in keys else 0,
                recoverable_files_count=int(srow["recoverable_files_count"] or (good_files + partial_files)) if "recoverable_files_count" in keys else (good_files + partial_files),
                last_scanned_offset=int(srow["last_scanned_offset"] or 0) if "last_scanned_offset" in keys else 0,
                block_size=int(srow["block_size"] or 4194304) if "block_size" in keys else 4194304,
                target_partition_offset=srow["target_partition_offset"] if "target_partition_offset" in keys else None,
                notes=notes,
            )

    def list_sessions(self) -> List[Dict]:
        with self._lock:
            cur = self._conn.execute(
                """
                SELECT s.id, s.device_id, s.device_model, s.disk_size_bytes, s.scan_mode,
                       s.started_at, s.finished_at, s.scan_status, s.progress_percent,
                       s.last_scanned_offset, s.block_size, s.target_partition_offset,
                       (SELECT COUNT(*) FROM lost_partitions lp WHERE lp.session_id = s.id) AS partitions_found,
                       (SELECT COUNT(*) FROM recoverable_files rf WHERE rf.session_id = s.id) AS files_found,
                       (SELECT COUNT(*) FROM recovery_log rl WHERE rl.session_id = s.id AND rl.status = 'Recovered') AS recovered_count
                FROM scan_sessions s
                ORDER BY s.id DESC
                LIMIT 50
                """
            )
            return [dict(r) for r in cur.fetchall()]

    def get_recovery_history(self, limit: int = 200) -> List[Dict]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT id, session_id, source_name, destination_path, status, bytes_written, sha256, message, created_at "
                "FROM recovery_log ORDER BY id DESC LIMIT ?",
                (limit,),
            )
            return [dict(r) for r in cur.fetchall()]

    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )
