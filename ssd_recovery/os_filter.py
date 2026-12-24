"""Classifier distinguishing Windows OS/system noise from personal user data.

Goal: When recovering from a previously Windows-installed SSD (reformatted / repartitioned),
let users hide Windows OS files (Windows/, Program Files/, .dll/.sys/.mui/...) while
ALWAYS keeping personal files (Users/<name>/Desktop|Documents|Downloads|Pictures|Videos|Music,
photos, videos, PDFs, Office docs, archives, and custom user folders).
"""

from __future__ import annotations

import re
from typing import Iterable

# Directory segments belonging strictly to Windows OS / system internals
OS_PATH_SEGMENTS = {
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "system volume information",
    "$recycle.bin",
    "$winreagent",
    "perflogs",
    "msocache",
    "config.msi",
    "recovery",
    "boot",
    "efi",
    "winsxs",
    "system32",
    "syswow64",
    "servicing",
}

# Exact OS system filenames at volume root or system folders
OS_EXACT_FILENAMES = {
    "pagefile.sys",
    "hiberfil.sys",
    "swapfile.sys",
    "bootmgr",
    "bootnxt",
    "bootmgr.efi",
    "dumpstack.log",
    "dumpstack.log.tmp",
    "ntldr",
    "ntdetect.com",
    "desktop.ini",
    "thumbs.db",
    "autoexec.bat",
    "config.sys",
    "ntuser.dat",
    "ntuser.dat.log1",
    "ntuser.dat.log2",
    "usrclass.dat",
}

# Binary/system extensions rarely representing personal user data
OS_EXTENSIONS = {
    "dll", "sys", "mui", "cat", "etl", "evtx", "regtrans-ms", "blf",
    "manifest", "mum", "drv", "ocx", "cpl", "scr", "pf", "wim", "esd",
    "msi", "msp", "msu", "pdb", "tlb", "nls", "lex", "ttf", "ttc", "fon",
    "lnk", "theme", "cur", "ani", "inf",
}

# Personal data directories inside Users/<name>/ that must NEVER be hidden unless purely .dll/.sys noise
PERSONAL_USER_DIRS = {
    "desktop", "documents", "downloads", "pictures", "videos", "music",
    "onedrive", "dropbox", "google drive", "contacts", "saved games",
    "favorites", "photos", "camera", "dcim", "whatsapp", "backup",
}

PERSONAL_EXTENSIONS = {
    "jpg", "jpeg", "png", "gif", "bmp", "tif", "tiff", "webp", "raw", "dng",
    "cr2", "cr3", "nef", "arw", "orf", "rw2", "raf", "heic", "psd", "svg",
    "mp4", "mkv", "avi", "mov", "wmv", "3gp", "m4v", "webm", "flv",
    "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "rtf", "txt", "csv", "odt", "ods",
    "mp3", "wav", "aac", "flac", "m4a", "ogg", "wma",
    "zip", "rar", "7z", "tar", "gz",
    "pst", "ost", "eml", "msg", "mbox",
}


def is_windows_os_file(name: str, folder_path: str, extension: str = "") -> bool:
    """Return True if the file is almost certainly Windows OS / system noise (not personal data)."""
    lname = (name or "").strip().lower()
    ext = (extension or "").strip().lower().lstrip(".")
    if not ext and "." in lname:
        ext = lname.rsplit(".", 1)[-1]

    if lname in OS_EXACT_FILENAMES:
        return True

    raw_parts = [p.strip().lower() for p in re.split(r"[\\/]+", folder_path or "") if p.strip()]
    parts_set = set(raw_parts)

    # Check if inside Users/<name>/<personal_dir> — strongly protect personal user files!
    if "users" in parts_set:
        try:
            u_idx = raw_parts.index("users")
            sub = raw_parts[u_idx + 2 :] if len(raw_parts) > u_idx + 2 else []
        except ValueError:
            sub = []
        if sub and sub[0] in PERSONAL_USER_DIRS:
            # Inside Desktop/Documents/Pictures/Videos/Downloads/etc.
            return lname in OS_EXACT_FILENAMES
        if "appdata" in parts_set and ext not in PERSONAL_EXTENSIONS:
            return True

    # Any file sitting inside core Windows OS / Program Files directories
    if parts_set & OS_PATH_SEGMENTS:
        # Keep personal media only if somehow placed inside Users/<name>, which is handled above
        if ext in ("dll", "sys", "mui", "cat", "etl", "evtx", "exe", "inf", "manifest", "mum", "drv", "ocx", "nls", "ttf"):
            return True
        if parts_set & {"windows", "program files", "program files (x86)", "system volume information", "$winreagent", "winsxs", "system32", "syswow64", "boot", "efi"}:
            return True

    # Standalone OS/system binaries in unknown/orphaned folders
    if ext in OS_EXTENSIONS and not (parts_set & PERSONAL_USER_DIRS):
        return True

    return False


def classify_records_os_flags(files: Iterable) -> int:
    """Set .is_os_file on a collection of RecoverableFile objects. Returns count flagged as OS."""
    flagged = 0
    for f in files:
        os_flag = is_windows_os_file(f.name, f.folder_path, f.extension)
        f.is_os_file = os_flag
        if os_flag:
            flagged += 1
    return flagged
