"""Scan report exporter generating structured HTML, JSON, and CSV reports."""

from __future__ import annotations

import csv
import html
import json
from pathlib import Path
from typing import Dict

from .. import APP_NAME, APP_VERSION
from ..database import RecoveryDatabase
from ..models import format_bytes


def export_json_report(db: RecoveryDatabase, session_id: int, output_path: str | Path) -> Path:
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    summary = db.get_session_summary(session_id)
    parts = db.get_lost_partitions(session_id)
    counts = db.get_category_counts(session_id)
    files = db.query_files(session_id, limit=50_000)
    bad = db.get_bad_sectors(session_id)

    payload = {
        "application": f"{APP_NAME} v{APP_VERSION}",
        "summary": summary.__dict__,
        "category_counts": counts,
        "lost_partitions": [p.__dict__ for p in parts],
        "bad_sectors": [{"offset": o, "length": l, "error": e} for o, l, e in bad],
        "files": [
            {
                "name": f.name,
                "folder": f.folder_path,
                "extension": f.extension,
                "category": f.category,
                "size_bytes": f.size_bytes,
                "source": f.source,
                "filesystem": f.filesystem,
                "status": f.status,
                "probability": f.probability,
                "is_deleted": f.is_deleted,
                "disk_offset": f.disk_offset,
                "modified_time": f.modified_time,
                "notes": f.notes,
            }
            for f in files
        ],
    }
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def export_csv_report(db: RecoveryDatabase, session_id: int, output_path: str | Path) -> Path:
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    files = db.query_files(session_id, limit=200_000)
    with open(out, "w", newline="", encoding="utf-8-sig") as fp:
        writer = csv.writer(fp)
        writer.writerow([
            "Name", "Folder", "Extension", "Category", "Size (Bytes)",
            "Size", "Source", "Filesystem", "Status", "Probability (%)",
            "Deleted", "Disk Offset", "Modified", "Notes",
        ])
        for f in files:
            writer.writerow([
                f.name, f.folder_path, f.extension, f.category, f.size_bytes,
                format_bytes(f.size_bytes), f.source, f.filesystem, f.status,
                f.probability, "Yes" if f.is_deleted else "No",
                f.disk_offset, f.modified_time, f.notes,
            ])
    return out


def export_html_report(db: RecoveryDatabase, session_id: int, output_path: str | Path) -> Path:
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    summary = db.get_session_summary(session_id)
    parts = db.get_lost_partitions(session_id)
    counts: Dict[str, int] = db.get_category_counts(session_id)
    files = db.query_files(session_id, limit=1000)

    cat_rows = "".join(
        f"<tr><td>{html.escape(k)}</td><td>{v:,}</td></tr>"
        for k, v in sorted(counts.items()) if k != "All"
    )
    part_rows = "".join(
        f"<tr><td>{html.escape(p.filesystem)}</td><td>{p.start_offset:,}</td>"
        f"<td>{format_bytes(p.size_bytes)}</td><td>{html.escape(p.label)}</td>"
        f"<td>{p.confidence}%</td><td>{html.escape(p.evidence)}</td></tr>"
        for p in parts
    ) or "<tr><td colspan='6'>No partition entries detected.</td></tr>"

    file_rows = "".join(
        f"<tr><td>{html.escape(f.name)}</td><td>{html.escape(f.folder_path)}</td>"
        f"<td>{html.escape(f.category)}</td><td>{format_bytes(f.size_bytes)}</td>"
        f"<td>{html.escape(f.source)}</td><td>{html.escape(f.status)}</td>"
        f"<td>{f.probability}%</td></tr>"
        for f in files
    )
    notes_html = "".join(f"<li>{html.escape(n)}</li>" for n in summary.notes)

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{APP_NAME} - Scan Report #{session_id}</title>
<style>
  body {{ font-family: 'Segoe UI', Arial, sans-serif; background: #0d1117; color: #e6edf3; margin: 28px; }}
  h1, h2 {{ color: #58a6ff; }}
  .cards {{ display: flex; flex-wrap: wrap; gap: 14px; margin: 18px 0; }}
  .card {{ background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 14px 18px; min-width: 170px; }}
  .card .val {{ font-size: 22px; font-weight: 700; color: #3fb950; }}
  .card .lbl {{ font-size: 12px; color: #8b949e; }}
  table {{ width: 100%; border-collapse: collapse; margin: 12px 0 24px 0; background: #161b22; }}
  th, td {{ border: 1px solid #30363d; padding: 8px 10px; text-align: left; font-size: 13px; }}
  th {{ background: #21262d; color: #c9d1d9; }}
  .warn {{ background: #2d1f0d; border-left: 4px solid #d29922; padding: 10px 14px; margin: 14px 0; }}
</style>
</head>
<body>
  <h1>{APP_NAME} v{APP_VERSION} — Recovery Scan Report</h1>
  <p><strong>Session ID:</strong> #{session_id} | <strong>Device:</strong> {html.escape(summary.device_model)} ({html.escape(summary.device_id)}) | <strong>Mode:</strong> {html.escape(summary.scan_mode)}</p>
  <p><strong>Started:</strong> {html.escape(summary.started_at)} | <strong>Finished:</strong> {html.escape(summary.finished_at)}</p>

  <div class="cards">
    <div class="card"><div class="val">{format_bytes(summary.disk_size_bytes)}</div><div class="lbl">Disk Capacity</div></div>
    <div class="card"><div class="val">{summary.lost_partitions_count}</div><div class="lbl">Partitions Detected</div></div>
    <div class="card"><div class="val">{summary.total_files_found:,}</div><div class="lbl">Total Files Found</div></div>
    <div class="card"><div class="val">{summary.good_files_count:,}</div><div class="lbl">Good Probability (≥75%)</div></div>
    <div class="card"><div class="val">{summary.partial_files_count:,}</div><div class="lbl">Partial (35–74%)</div></div>
    <div class="card"><div class="val">{summary.zeroed_or_poor_count:,}</div><div class="lbl">Poor / TRIM-Zeroed</div></div>
    <div class="card"><div class="val">{summary.os_files_count:,}</div><div class="lbl">Windows OS Files (Flagged)</div></div>
    <div class="card"><div class="val">{summary.zeroed_ratio * 100:.1f}%</div><div class="lbl">Zeroed Blocks (TRIM)</div></div>
    <div class="card"><div class="val">{summary.bad_sectors_count}</div><div class="lbl">Bad Sector Ranges</div></div>
  </div>

  <div class="warn">
    <strong>Notes & Safety Warnings:</strong>
    <ul>{notes_html or '<li>Scan completed cleanly with read-only access.</li>'}</ul>
  </div>

  <h2>Detected Partitions (Active & Lost)</h2>
  <table>
    <tr><th>Filesystem</th><th>Start Offset</th><th>Size</th><th>Label</th><th>Confidence</th><th>Evidence</th></tr>
    {part_rows}
  </table>

  <h2>Files by Category</h2>
  <table>
    <tr><th>Category</th><th>Count</th></tr>
    {cat_rows}
  </table>

  <h2>Recoverable Files (Top 1,000 by Probability)</h2>
  <table>
    <tr><th>Name</th><th>Folder</th><th>Category</th><th>Size</th><th>Source</th><th>Status</th><th>Prob.</th></tr>
    {file_rows}
  </table>
</body>
</html>
"""
    out.write_text(doc, encoding="utf-8")
    return out
