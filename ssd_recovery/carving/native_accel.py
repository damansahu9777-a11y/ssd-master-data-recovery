"""Optional ctypes wrapper for the C++17 native fast_scanner library with pure-Python fallback."""

from __future__ import annotations

import ctypes
import logging
import sys
from pathlib import Path
from typing import List, Tuple

logger = logging.getLogger("ssd_recovery.native_accel")


class _SignatureHit(ctypes.Structure):
    _fields_ = [
        ("offset", ctypes.c_uint64),
        ("sig_id", ctypes.c_int32),
        ("reserved", ctypes.c_int32),
    ]


class NativeScanner:
    """Uses compiled C++17 fast_scanner (.so/.dll) when available, else pure Python."""

    def __init__(self) -> None:
        self._lib = None
        self.available = False
        self.library_path = ""
        self._pat_cache = {}
        self._out_buf_cache = {}
        self._try_load()

    def _try_load(self) -> None:
        root = Path(__file__).resolve().parents[2]
        candidates = []
        if sys.platform == "win32":
            candidates.extend([root / "native" / "fast_scanner.dll", root / "fast_scanner.dll"])
        elif sys.platform == "darwin":
            candidates.extend([root / "native" / "libfast_scanner.dylib"])
        else:
            candidates.extend([root / "native" / "libfast_scanner.so"])

        # PyInstaller bundle support (_MEIPASS)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.insert(0, Path(meipass) / "native" / "fast_scanner.dll")
            candidates.insert(0, Path(meipass) / "fast_scanner.dll")

        for path in candidates:
            if not path.is_file():
                continue
            try:
                lib = ctypes.CDLL(str(path))
                lib.fast_scanner_version.restype = ctypes.c_int
                lib.count_zero_blocks.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_size_t]
                lib.count_zero_blocks.restype = ctypes.c_int64
                lib.scan_signatures.argtypes = [
                    ctypes.c_char_p,
                    ctypes.c_size_t,
                    ctypes.POINTER(ctypes.c_char_p),
                    ctypes.POINTER(ctypes.c_size_t),
                    ctypes.POINTER(ctypes.c_int32),
                    ctypes.c_size_t,
                    ctypes.c_size_t,
                    ctypes.POINTER(_SignatureHit),
                    ctypes.c_size_t,
                ]
                lib.scan_signatures.restype = ctypes.c_int64
                ver = lib.fast_scanner_version()
                self._lib = lib
                self.available = True
                self.library_path = str(path)
                logger.info("Loaded C++ fast_scanner v%d from %s", ver, path)
                return
            except Exception as exc:
                logger.debug("Could not load %s: %s", path, exc)

    def count_zero_blocks(self, data: bytes, block_size: int = 4096) -> int:
        if self.available and self._lib is not None:
            return int(self._lib.count_zero_blocks(data, len(data), block_size))
        zeros = 0
        zero_blk = b"\x00" * block_size
        dlen = len(data)
        for off in range(0, dlen, block_size):
            if off + block_size <= dlen:
                if data[off : off + block_size] == zero_blk:
                    zeros += 1
            else:
                chunk = data[off:]
                if not any(chunk):
                    zeros += 1
        return zeros

    def scan_signatures(
        self,
        data: bytes,
        patterns: List[Tuple[int, bytes]],
        stride: int = 512,
        max_hits: int = 65536,
    ) -> List[Tuple[int, int]]:
        """Return list of (offset, sig_id) hits inside data."""
        if not data or not patterns:
            return []
        if self.available and self._lib is not None:
            key = tuple(patterns)
            cached = self._pat_cache.get(key)
            if cached is None:
                n = len(patterns)
                c_pats = (ctypes.c_char_p * n)(*[p for _, p in patterns])
                c_lens = (ctypes.c_size_t * n)(*[len(p) for _, p in patterns])
                c_ids = (ctypes.c_int32 * n)(*[sid for sid, _ in patterns])
                cached = (n, c_pats, c_lens, c_ids)
                self._pat_cache[key] = cached
            n, c_pats, c_lens, c_ids = cached
            out_buf = self._out_buf_cache.get(max_hits)
            if out_buf is None:
                out_buf = (_SignatureHit * max_hits)()
                self._out_buf_cache[max_hits] = out_buf
            count = self._lib.scan_signatures(
                data, len(data), c_pats, c_lens, c_ids, n, stride, out_buf, max_hits
            )
            return [(int(out_buf[i].offset), int(out_buf[i].sig_id)) for i in range(max(0, count))]

        # Pure-Python fallback
        hits: List[Tuple[int, int]] = []
        dlen = len(data)
        for sid, pat in patterns:
            start = 0
            while start < dlen:
                idx = data.find(pat, start)
                if idx == -1:
                    break
                if stride <= 1 or (idx % stride == 0):
                    hits.append((idx, sid))
                    if len(hits) >= max_hits:
                        return hits
                start = idx + 1
        hits.sort(key=lambda x: x[0])
        return hits


_INSTANCE: NativeScanner | None = None


def get_native_scanner() -> NativeScanner:
    global _INSTANCE
    if _INSTANCE is None:
        _INSTANCE = NativeScanner()
    return _INSTANCE
