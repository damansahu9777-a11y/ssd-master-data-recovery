#pragma once

#include <cstddef>
#include <cstdint>

#include "pdr_c_api.h"

namespace pdr::fs {

/*
 * Overflow-safe boot sector validator supporting NTFS, FAT16, FAT32, exFAT,
 * and BitLocker (-FVE-FS-) detection (read-only; never bypasses encryption).
 */
bool validate_boot_sector(
    const uint8_t* sector,
    size_t sector_len,
    uint64_t sector_offset,
    uint64_t disk_size,
    bool is_backup,
    pdr_boot_info_t& out_info
) noexcept;

} // namespace pdr::fs
