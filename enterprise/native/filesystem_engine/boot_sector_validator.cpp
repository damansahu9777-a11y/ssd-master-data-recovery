#include "boot_sector_validator.hpp"

#include <algorithm>
#include <cctype>
#include <cstring>
#include <string>

#include "block_reader.hpp"

namespace pdr::fs {

namespace {

inline uint16_t read_u16_le(const uint8_t* p, size_t off) noexcept {
    return static_cast<uint16_t>(p[off]) | (static_cast<uint16_t>(p[off + 1]) << 8);
}

inline uint32_t read_u32_le(const uint8_t* p, size_t off) noexcept {
    return static_cast<uint32_t>(p[off]) |
           (static_cast<uint32_t>(p[off + 1]) << 8) |
           (static_cast<uint32_t>(p[off + 2]) << 16) |
           (static_cast<uint32_t>(p[off + 3]) << 24);
}

inline uint64_t read_u64_le(const uint8_t* p, size_t off) noexcept {
    return static_cast<uint64_t>(read_u32_le(p, off)) |
           (static_cast<uint64_t>(read_u32_le(p, off + 4)) << 32);
}

inline bool is_pow2(uint64_t v) noexcept {
    return v > 0 && (v & (v - 1u)) == 0;
}

void copy_cstr(char* dst, size_t cap, const char* src) noexcept {
    if (!dst || cap == 0 || !src) return;
    size_t n = std::min(cap - 1, std::strlen(src));
    std::memcpy(dst, src, n);
    dst[n] = '\0';
}

void copy_trimmed_ascii(char* dst, size_t cap, const uint8_t* src, size_t len) noexcept {
    if (!dst || cap == 0) return;
    size_t end = len;
    while (end > 0 && (src[end - 1] == ' ' || src[end - 1] == '\0')) --end;
    size_t n = std::min(cap - 1, end);
    for (size_t i = 0; i < n; ++i) {
        dst[i] = (src[i] >= 32 && src[i] <= 126) ? static_cast<char>(src[i]) : '?';
    }
    dst[n] = '\0';
}

bool check_bitlocker(const uint8_t* s, size_t len, uint64_t off, pdr_boot_info_t& out) noexcept {
    if (len < 512) return false;
    if (std::memcmp(s + 3, "-FVE-FS-", 8) != 0) return false;
    out = pdr_boot_info_t{};
    out.filesystem = PDR_FS_BITLOCKER;
    out.is_backup = 0;
    out.confidence = 99;
    out.checksum_valid = -1;
    out.start_offset = off;
    out.sector_size = 512;
    copy_cstr(out.label, sizeof(out.label), "BitLocker Encrypted");
    copy_cstr(out.evidence, sizeof(out.evidence), "BitLocker -FVE-FS- signature detected (encryption is NOT bypassed)");
    return true;
}

bool check_ntfs(const uint8_t* s, size_t len, uint64_t off, uint64_t disk_size, bool is_backup, pdr_boot_info_t& out) noexcept {
    if (len < 512) return false;
    if (std::memcmp(s + 3, "NTFS    ", 8) != 0) return false;
    if (s[510] != 0x55 || s[511] != 0xAA) return false;

    const uint16_t bps = read_u16_le(s, 0x0B);
    const uint8_t spc = s[0x0D];
    const uint16_t reserved = read_u16_le(s, 0x0E);
    const uint64_t total_sectors = read_u64_le(s, 0x28);
    const uint64_t mft_cluster = read_u64_le(s, 0x30);

    if (!is_pow2(bps) || bps < 512 || bps > 4096) return false;
    if (reserved != 0 || spc == 0) return false;

    uint64_t cluster_size = 0;
    if (spc <= 128) {
        if (!is_pow2(spc)) return false;
        cluster_size = static_cast<uint64_t>(bps) * spc;
    } else {
        uint32_t shift = 256u - spc;
        if (shift > 21u) return false;
        cluster_size = 1ULL << shift;
    }
    if (cluster_size < 512 || cluster_size > 2u * 1024u * 1024u) return false;
    if (total_sectors < 16 || total_sectors > (1ULL << 50)) return false;

    uint64_t data_span = 0;
    uint64_t size_bytes = 0;
    if (!pdr::storage::safe_mul_u64(total_sectors, bps, data_span)) return false;
    if (!pdr::storage::safe_add_u64(data_span, bps, size_bytes)) return false;

    uint64_t start_offset = off;
    if (is_backup) {
        if (off < data_span) return false;
        start_offset = off - data_span;
    }
    if (disk_size > 0 && (start_offset >= disk_size || data_span > disk_size)) {
        return false;
    }

    uint64_t mft_rel = 0;
    uint64_t mft_abs = 0;
    if (!pdr::storage::safe_mul_u64(mft_cluster, cluster_size, mft_rel)) return false;
    if (!pdr::storage::safe_add_u64(start_offset, mft_rel, mft_abs)) return false;
    if (disk_size > 0 && mft_abs >= disk_size) return false;

    out = pdr_boot_info_t{};
    out.filesystem = PDR_FS_NTFS;
    out.is_backup = is_backup ? 1 : 0;
    out.confidence = is_backup ? 88 : 94;
    out.checksum_valid = -1;
    out.start_offset = start_offset;
    out.size_bytes = disk_size > 0 ? std::min(size_bytes, disk_size - start_offset) : size_bytes;
    out.sector_size = bps;
    out.cluster_size = static_cast<uint32_t>(cluster_size);
    out.mft_offset = mft_abs;
    copy_cstr(out.evidence, sizeof(out.evidence), is_backup ? "NTFS Backup Boot Sector" : "NTFS Primary Boot Sector");
    return true;
}

bool check_exfat(const uint8_t* s, size_t len, uint64_t off, uint64_t disk_size, bool is_backup, pdr_boot_info_t& out) noexcept {
    if (len < 512) return false;
    if (std::memcmp(s + 3, "EXFAT   ", 8) != 0) return false;
    if (s[510] != 0x55 || s[511] != 0xAA) return false;
    for (size_t i = 11; i < 64; ++i) {
        if (s[i] != 0) return false;
    }

    const uint64_t vol_len = read_u64_le(s, 72);
    const uint32_t fat_off = read_u32_le(s, 80);
    const uint32_t fat_len = read_u32_le(s, 84);
    const uint32_t heap_off = read_u32_le(s, 88);
    const uint32_t cluster_count = read_u32_le(s, 92);
    const uint32_t root_cluster = read_u32_le(s, 96);
    const uint8_t bps_shift = s[108];
    const uint8_t spc_shift = s[109];
    const uint8_t num_fats = s[110];

    if (bps_shift < 9 || bps_shift > 12) return false;
    if (spc_shift > 25 || (bps_shift + spc_shift) > 25) return false;
    if (num_fats != 1 && num_fats != 2) return false;
    if (fat_off == 0 || fat_len == 0 || heap_off <= fat_off) return false;
    if (cluster_count == 0 || root_cluster < 2) return false;

    const uint64_t sector_size = 1ULL << bps_shift;
    const uint64_t cluster_size = 1ULL << (bps_shift + spc_shift);
    uint64_t size_bytes = 0;
    if (!pdr::storage::safe_mul_u64(vol_len, sector_size, size_bytes)) return false;

    uint64_t start_offset = off;
    if (is_backup) {
        uint64_t backup_delta = 12ULL * sector_size;
        if (off < backup_delta) return false;
        start_offset = off - backup_delta;
    }
    if (disk_size > 0 && (start_offset >= disk_size || size_bytes > disk_size)) {
        return false;
    }

    out = pdr_boot_info_t{};
    out.filesystem = PDR_FS_EXFAT;
    out.is_backup = is_backup ? 1 : 0;
    out.confidence = is_backup ? 85 : 92;
    out.checksum_valid = -1; // Full 11-sector boot region checksum verified when reading full region
    out.start_offset = start_offset;
    out.size_bytes = disk_size > 0 ? std::min(size_bytes, disk_size - start_offset) : size_bytes;
    out.sector_size = static_cast<uint32_t>(sector_size);
    out.cluster_size = static_cast<uint32_t>(cluster_size);
    copy_cstr(out.evidence, sizeof(out.evidence), is_backup ? "exFAT Backup VBR (+12)" : "exFAT Primary VBR");
    return true;
}

bool check_fat(const uint8_t* s, size_t len, uint64_t off, uint64_t disk_size, bool is_backup, pdr_boot_info_t& out) noexcept {
    if (len < 512) return false;
    if (s[510] != 0x55 || s[511] != 0xAA) return false;
    if (s[0] != 0xEB && s[0] != 0xE9) return false;

    const uint16_t bps = read_u16_le(s, 0x0B);
    const uint8_t spc = s[0x0D];
    const uint16_t reserved = read_u16_le(s, 0x0E);
    const uint8_t num_fats = s[0x10];
    const uint16_t root_entries = read_u16_le(s, 0x11);
    const uint16_t tot16 = read_u16_le(s, 0x13);
    const uint16_t fatsz16 = read_u16_le(s, 0x16);
    const uint32_t tot32 = read_u32_le(s, 0x20);

    if (!is_pow2(bps) || bps < 512 || bps > 4096) return false;
    if (!is_pow2(spc) || spc > 128) return false;
    if ((num_fats != 1 && num_fats != 2) || reserved == 0) return false;

    // FAT32 check
    if (std::memcmp(s + 0x52, "FAT32   ", 8) == 0) {
        const uint32_t fatsz32 = read_u32_le(s, 0x24);
        const uint32_t root_clus = read_u32_le(s, 0x2C);
        const uint16_t bkp_sec = read_u16_le(s, 0x32);
        if (root_entries != 0 || fatsz16 != 0 || tot16 != 0) return false;
        if (tot32 < 65536 || fatsz32 == 0 || root_clus < 2) return false;

        uint64_t size_bytes = 0;
        if (!pdr::storage::safe_mul_u64(tot32, bps, size_bytes)) return false;

        uint64_t start_offset = off;
        if (is_backup) {
            uint64_t bsec = (bkp_sec >= 1 && bkp_sec <= 32) ? bkp_sec : 6u;
            uint64_t delta = bsec * bps;
            if (off < delta) return false;
            start_offset = off - delta;
        }
        if (disk_size > 0 && (start_offset >= disk_size || size_bytes > disk_size)) return false;

        out = pdr_boot_info_t{};
        out.filesystem = PDR_FS_FAT32;
        out.is_backup = is_backup ? 1 : 0;
        out.confidence = is_backup ? 82 : 91;
        out.checksum_valid = -1;
        out.start_offset = start_offset;
        out.size_bytes = disk_size > 0 ? std::min(size_bytes, disk_size - start_offset) : size_bytes;
        out.sector_size = bps;
        out.cluster_size = static_cast<uint32_t>(bps) * spc;
        if (s[0x42] == 0x29) {
            copy_trimmed_ascii(out.label, sizeof(out.label), s + 0x47, 11);
        }
        copy_cstr(out.evidence, sizeof(out.evidence), is_backup ? "FAT32 Backup Boot Sector" : "FAT32 Primary Boot Sector");
        return true;
    }

    // FAT16 check
    if (!is_backup && std::memcmp(s + 0x36, "FAT16   ", 8) == 0 && fatsz16 > 0 && root_entries > 0) {
        const uint64_t total_sectors = (tot16 != 0) ? tot16 : tot32;
        if (total_sectors < 4085) return false;
        const uint64_t root_dir_secs = ((static_cast<uint64_t>(root_entries) * 32ULL) + (bps - 1u)) / bps;
        const uint64_t sys_secs = static_cast<uint64_t>(reserved) + (static_cast<uint64_t>(num_fats) * fatsz16) + root_dir_secs;
        if (total_sectors <= sys_secs) return false;
        const uint64_t clusters = (total_sectors - sys_secs) / spc;
        if (clusters < 4085 || clusters >= 65525) return false;

        uint64_t size_bytes = 0;
        if (!pdr::storage::safe_mul_u64(total_sectors, bps, size_bytes)) return false;
        if (disk_size > 0 && (off >= disk_size || size_bytes > disk_size)) return false;

        out = pdr_boot_info_t{};
        out.filesystem = PDR_FS_FAT16;
        out.is_backup = 0;
        out.confidence = 90;
        out.checksum_valid = -1;
        out.start_offset = off;
        out.size_bytes = disk_size > 0 ? std::min(size_bytes, disk_size - off) : size_bytes;
        out.sector_size = bps;
        out.cluster_size = static_cast<uint32_t>(bps) * spc;
        if (s[0x26] == 0x29) {
            copy_trimmed_ascii(out.label, sizeof(out.label), s + 0x2B, 11);
        }
        copy_cstr(out.evidence, sizeof(out.evidence), "FAT16 Primary Boot Sector");
        return true;
    }

    return false;
}

} // namespace

bool validate_boot_sector(
    const uint8_t* sector,
    size_t sector_len,
    uint64_t sector_offset,
    uint64_t disk_size,
    bool is_backup,
    pdr_boot_info_t& out_info
) noexcept {
    if (!sector || sector_len < 512) return false;
    if (!is_backup && check_bitlocker(sector, sector_len, sector_offset, out_info)) return true;
    if (check_ntfs(sector, sector_len, sector_offset, disk_size, is_backup, out_info)) return true;
    if (check_exfat(sector, sector_len, sector_offset, disk_size, is_backup, out_info)) return true;
    if (check_fat(sector, sector_len, sector_offset, disk_size, is_backup, out_info)) return true;
    return false;
}

} // namespace pdr::fs
