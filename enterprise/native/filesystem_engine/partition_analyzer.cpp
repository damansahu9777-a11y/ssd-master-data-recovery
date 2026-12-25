#include "partition_analyzer.hpp"

#include <algorithm>
#include <cstdio>
#include <cstring>
#include <set>

#include "boot_sector_validator.hpp"
#include "crc32.hpp"

namespace pdr::fs {

namespace {

inline uint16_t u16(const uint8_t* p, size_t off) noexcept {
    return static_cast<uint16_t>(p[off]) | (static_cast<uint16_t>(p[off + 1]) << 8);
}

inline uint32_t u32(const uint8_t* p, size_t off) noexcept {
    return static_cast<uint32_t>(p[off]) |
           (static_cast<uint32_t>(p[off + 1]) << 8) |
           (static_cast<uint32_t>(p[off + 2]) << 16) |
           (static_cast<uint32_t>(p[off + 3]) << 24);
}

inline uint64_t u64(const uint8_t* p, size_t off) noexcept {
    return static_cast<uint64_t>(u32(p, off)) |
           (static_cast<uint64_t>(u32(p, off + 4)) << 32);
}

void copy_str(char* dst, size_t cap, const std::string& src) noexcept {
    if (!dst || cap == 0) return;
    size_t n = std::min(cap - 1, src.size());
    std::memcpy(dst, src.data(), n);
    dst[n] = '\0';
}

std::string format_guid(const uint8_t* raw) {
    char buf[40]{};
    uint32_t d1 = u32(raw, 0);
    uint16_t d2 = u16(raw, 4);
    uint16_t d3 = u16(raw, 6);
    std::snprintf(buf, sizeof(buf),
        "%08x-%04x-%04x-%02x%02x-%02x%02x%02x%02x%02x%02x",
        d1, d2, d3,
        raw[8], raw[9], raw[10], raw[11], raw[12], raw[13], raw[14], raw[15]);
    return std::string(buf);
}

std::string decode_utf16le_ascii(const uint8_t* raw, size_t bytes_len) {
    std::string out;
    for (size_t i = 0; i + 1 < bytes_len; i += 2) {
        uint16_t ch = u16(raw, i);
        if (ch == 0) break;
        out.push_back((ch >= 32 && ch <= 126) ? static_cast<char>(ch) : '?');
    }
    return out;
}

std::string mbr_type_name(uint8_t t) {
    switch (t) {
        case 0x01: return "FAT12";
        case 0x04: return "FAT16 (<32MB)";
        case 0x05: return "Extended (CHS)";
        case 0x06: return "FAT16B";
        case 0x07: return "NTFS / exFAT";
        case 0x0B: return "FAT32 (CHS)";
        case 0x0C: return "FAT32 (LBA)";
        case 0x0E: return "FAT16 (LBA)";
        case 0x0F: return "Extended (LBA)";
        case 0x27: return "Windows Recovery";
        case 0x42: return "Dynamic Disk (LDM)";
        case 0x82: return "Linux Swap";
        case 0x83: return "Linux Filesystem";
        case 0xEE: return "GPT Protective MBR";
        case 0xEF: return "EFI System";
        default: {
            char buf[16]{};
            std::snprintf(buf, sizeof(buf), "Type 0x%02X", t);
            return buf;
        }
    }
}

std::string gpt_type_name(const std::string& g) {
    if (g == "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7") return "Microsoft Basic Data";
    if (g == "c12a7328-f81f-11d2-ba4b-00a0c93ec93b") return "EFI System Partition";
    if (g == "e3c9e316-0b5c-4db8-817d-f92df00215ae") return "Microsoft Reserved (MSR)";
    if (g == "de94bba4-06d1-4d40-a16a-bfd50179d6ac") return "Windows Recovery";
    if (g == "0fc63daf-8483-4772-8e79-3d69d8477de4") return "Linux Filesystem";
    return g;
}

struct GptHeaderParsed {
    uint64_t my_lba = 0;
    uint64_t alt_lba = 0;
    uint64_t first_usable_lba = 0;
    uint64_t last_usable_lba = 0;
    uint64_t entries_lba = 0;
    uint32_t num_entries = 0;
    uint32_t entry_size = 0;
    bool header_crc_ok = false;
    bool entries_crc_ok = false;
    bool lba_valid = false;
    std::vector<uint8_t> entries_bytes;
};

bool try_parse_gpt_header(
    pdr::storage::ReadOnlyBlockReader& reader,
    uint64_t expected_lba,
    uint64_t total_lbas,
    GptHeaderParsed& out
) {
    const uint32_t sec = reader.sector_size();
    uint64_t hdr_off = 0;
    if (!pdr::storage::safe_mul_u64(expected_lba, sec, hdr_off)) return false;

    std::vector<uint8_t> hdr(sec, 0);
    auto r = reader.read_at(hdr_off, hdr.data(), sec, true);
    if (r.status != PDR_OK || r.bytes_read < 92) return false;
    if (std::memcmp(hdr.data(), "EFI PART", 8) != 0) return false;

    const uint32_t header_size = u32(hdr.data(), 12);
    if (header_size < 92 || header_size > sec) return false;

    const uint32_t stored_hdr_crc = u32(hdr.data(), 16);
    std::vector<uint8_t> crc_copy(hdr.begin(), hdr.begin() + header_size);
    std::memset(crc_copy.data() + 16, 0, 4);
    const uint32_t calc_hdr_crc = crc32_ieee(crc_copy.data(), crc_copy.size());

    out.my_lba = u64(hdr.data(), 24);
    out.alt_lba = u64(hdr.data(), 32);
    out.first_usable_lba = u64(hdr.data(), 40);
    out.last_usable_lba = u64(hdr.data(), 48);
    out.entries_lba = u64(hdr.data(), 72);
    out.num_entries = u32(hdr.data(), 80);
    out.entry_size = u32(hdr.data(), 84);
    const uint32_t stored_ent_crc = u32(hdr.data(), 88);

    if (out.entry_size < 128 || out.entry_size > 1024 || out.num_entries == 0 || out.num_entries > 4096) {
        return false;
    }

    uint64_t total_ent_bytes = 0;
    if (!pdr::storage::safe_mul_u64(out.num_entries, out.entry_size, total_ent_bytes)) return false;
    uint64_t ent_off = 0;
    if (!pdr::storage::safe_mul_u64(out.entries_lba, sec, ent_off)) return false;
    uint64_t ent_end = 0;
    if (!pdr::storage::safe_add_u64(ent_off, total_ent_bytes, ent_end)) return false;
    if (reader.size_bytes() > 0 && ent_end > reader.size_bytes()) return false;

    out.entries_bytes.resize(static_cast<size_t>(total_ent_bytes));
    auto er = reader.read_at(ent_off, out.entries_bytes.data(), out.entries_bytes.size(), true);
    if (er.status != PDR_OK || er.bytes_read < out.entries_bytes.size()) return false;

    out.header_crc_ok = (stored_hdr_crc == calc_hdr_crc);
    out.entries_crc_ok = (stored_ent_crc == crc32_ieee(out.entries_bytes.data(), out.entries_bytes.size()));
    out.lba_valid = (out.my_lba == expected_lba) &&
                    (out.first_usable_lba <= out.last_usable_lba) &&
                    (total_lbas == 0 || out.last_usable_lba < total_lbas);
    return true;
}

void probe_partition_fs(pdr::storage::ReadOnlyBlockReader& reader, pdr_partition_info_t& p) {
    uint64_t off = 0;
    if (!pdr::storage::safe_mul_u64(p.start_lba, p.sector_size, off)) return;
    uint8_t sec[512]{};
    auto r = reader.read_at(off, sec, sizeof(sec), true);
    if (r.status != PDR_OK || r.bytes_read < 512) return;

    pdr_boot_info_t bi{};
    if (validate_boot_sector(sec, sizeof(sec), off, reader.size_bytes(), false, bi)) {
        p.filesystem = bi.filesystem;
        if (p.label[0] == '\0' && bi.label[0] != '\0') {
            copy_str(p.label, sizeof(p.label), bi.label);
        }
        if (bi.filesystem == PDR_FS_BITLOCKER) {
            p.is_encrypted = 1;
            copy_str(p.limitations, sizeof(p.limitations), "BitLocker encrypted volume — cannot decrypt or bypass.");
        }
    }
}

void mark_overlaps(std::vector<pdr_partition_info_t>& parts) {
    for (size_t i = 0; i < parts.size(); ++i) {
        for (size_t j = i + 1; j < parts.size(); ++j) {
            if (parts[i].start_lba <= parts[j].end_lba && parts[j].start_lba <= parts[i].end_lba) {
                parts[i].overlaps_another = 1;
                parts[j].overlaps_another = 1;
                if (parts[i].limitations[0] == '\0') {
                    copy_str(parts[i].limitations, sizeof(parts[i].limitations), "Overlaps another partition boundary.");
                }
                if (parts[j].limitations[0] == '\0') {
                    copy_str(parts[j].limitations, sizeof(parts[j].limitations), "Overlaps another partition boundary.");
                }
            }
        }
    }
}

std::vector<pdr_partition_info_t> extract_gpt_entries(
    pdr::storage::ReadOnlyBlockReader& reader,
    const GptHeaderParsed& g,
    uint64_t total_lbas,
    bool from_backup
) {
    std::vector<pdr_partition_info_t> out;
    const uint32_t sec = reader.sector_size();
    uint32_t idx = 1;
    const uint8_t zero_guid[16]{};

    for (uint32_t i = 0; i < g.num_entries; ++i) {
        const uint8_t* ent = g.entries_bytes.data() + static_cast<size_t>(i) * g.entry_size;
        if (std::memcmp(ent, zero_guid, 16) == 0) continue;

        uint64_t first = u64(ent, 32);
        uint64_t last = u64(ent, 40);
        if (last < first) continue;

        uint64_t count = last - first + 1;
        uint64_t size_bytes = 0;
        if (!pdr::storage::safe_mul_u64(count, sec, size_bytes)) continue;

        pdr_partition_info_t p{};
        p.index = idx++;
        p.sector_size = sec;
        p.start_lba = first;
        p.end_lba = last;
        p.size_bytes = size_bytes;
        p.scheme = from_backup ? PDR_SCHEME_GPT_BACKUP : PDR_SCHEME_GPT;
        p.is_lost_candidate = from_backup ? 1 : 0;

        std::string tguid = format_guid(ent);
        std::string pguid = format_guid(ent + 16);
        copy_str(p.type_name, sizeof(p.type_name), gpt_type_name(tguid));
        copy_str(p.guid, sizeof(p.guid), pguid);
        copy_str(p.label, sizeof(p.label), decode_utf16le_ascii(ent + 56, 72));

        bool in_bounds = (total_lbas == 0 || last < total_lbas) &&
                         first >= g.first_usable_lba && last <= g.last_usable_lba;
        int conf = from_backup ? 82 : 95;
        std::string ev = from_backup ? "Backup GPT entry" : "Primary GPT entry";
        if (g.header_crc_ok && g.entries_crc_ok) ev += " (CRC32 valid)";
        else {
            conf -= 20;
            ev += " (CRC32 mismatch)";
            copy_str(p.limitations, sizeof(p.limitations), "GPT CRC32 mismatch — metadata may be damaged.");
        }
        if (!g.lba_valid) {
            conf -= 10;
            ev += " [LBA mismatch]";
        }
        if (!in_bounds) {
            conf -= 25;
            ev += " [Out of usable bounds]";
            copy_str(p.limitations, sizeof(p.limitations), "Partition range exceeds disk usable LBAs.");
        }
        p.confidence = std::max(10, std::min(100, conf));
        copy_str(p.evidence, sizeof(p.evidence), ev);
        copy_str(p.status, sizeof(p.status),
                 from_backup ? "Lost Candidate (Backup GPT)" : ((g.header_crc_ok && g.entries_crc_ok) ? "Active" : "Damaged GPT"));

        probe_partition_fs(reader, p);
        out.push_back(p);
    }
    return out;
}

void parse_ebr_chain(
    pdr::storage::ReadOnlyBlockReader& reader,
    uint64_t ext_base_lba,
    uint64_t total_lbas,
    uint32_t& next_index,
    std::vector<pdr_partition_info_t>& out
) {
    const uint32_t sec = reader.sector_size();
    uint64_t cur_ebr = ext_base_lba;
    std::set<uint64_t> visited;

    for (int step = 0; step < 64; ++step) {
        if (visited.count(cur_ebr)) break;
        visited.insert(cur_ebr);
        if (total_lbas > 0 && cur_ebr >= total_lbas) break;

        uint64_t off = 0;
        if (!pdr::storage::safe_mul_u64(cur_ebr, sec, off)) break;
        std::vector<uint8_t> ebr(sec, 0);
        auto r = reader.read_at(off, ebr.data(), sec, true);
        if (r.status != PDR_OK || r.bytes_read < 512) break;
        if (ebr[510] != 0x55 || ebr[511] != 0xAA) break;

        uint8_t ptype = ebr[446 + 4];
        uint32_t rel_start = u32(ebr.data(), 446 + 8);
        uint32_t total_secs = u32(ebr.data(), 446 + 12);
        if (ptype != 0 && total_secs > 0) {
            uint64_t abs_start = 0;
            uint64_t size_bytes = 0;
            if (pdr::storage::safe_add_u64(cur_ebr, rel_start, abs_start) &&
                pdr::storage::safe_mul_u64(total_secs, sec, size_bytes)) {
                uint64_t end_lba = abs_start + total_secs - 1;
                pdr_partition_info_t p{};
                p.index = next_index++;
                p.sector_size = sec;
                p.start_lba = abs_start;
                p.end_lba = end_lba;
                p.size_bytes = size_bytes;
                p.scheme = PDR_SCHEME_MBR;
                p.is_logical = 1;
                p.confidence = (total_lbas == 0 || end_lba < total_lbas) ? 90 : 50;
                copy_str(p.type_name, sizeof(p.type_name), mbr_type_name(ptype));
                copy_str(p.status, sizeof(p.status), "Active (Logical)");
                copy_str(p.evidence, sizeof(p.evidence), "EBR logical partition chain");
                if (total_lbas > 0 && end_lba >= total_lbas) {
                    copy_str(p.limitations, sizeof(p.limitations), "Logical partition extends beyond disk boundary.");
                }
                probe_partition_fs(reader, p);
                out.push_back(p);
            }
        }

        uint8_t next_type = ebr[462 + 4];
        uint32_t next_rel = u32(ebr.data(), 462 + 8);
        if ((next_type != 0x05 && next_type != 0x0F) || next_rel == 0) break;
        if (!pdr::storage::safe_add_u64(ext_base_lba, next_rel, cur_ebr)) break;
    }
}

} // namespace

PartitionAnalysisResult analyze_partitions(
    pdr::storage::ReadOnlyBlockReader& reader,
    pdr_status_t& out_status,
    std::string& out_error
) {
    PartitionAnalysisResult res;
    out_status = PDR_OK;
    out_error.clear();

    const uint32_t sec = reader.sector_size();
    const uint64_t total_lbas = reader.size_bytes() / sec;
    if (reader.size_bytes() < 512) {
        res.scheme = PDR_SCHEME_RAW;
        return res;
    }

    std::vector<uint8_t> mbr(sec, 0);
    auto mr = reader.read_at(0, mbr.data(), sec, true);
    if (mr.status != PDR_OK) {
        out_status = mr.status;
        out_error = mr.error_message;
        return res;
    }
    if (mr.bytes_read < 512) {
        res.scheme = PDR_SCHEME_RAW;
        return res;
    }

    const bool has_mbr_sig = (mbr[510] == 0x55 && mbr[511] == 0xAA);
    bool is_protective_gpt = false;
    if (has_mbr_sig) {
        for (int i = 0; i < 4; ++i) {
            if (mbr[446 + i * 16 + 4] == 0xEE) {
                is_protective_gpt = true;
                break;
            }
        }
    }

    // 1. Primary GPT
    GptHeaderParsed primary{};
    if (total_lbas >= 2 && try_parse_gpt_header(reader, 1, total_lbas, primary)) {
        auto parts = extract_gpt_entries(reader, primary, total_lbas, false);
        if (!parts.empty()) {
            mark_overlaps(parts);
            res.scheme = PDR_SCHEME_GPT;
            res.partitions = std::move(parts);
            return res;
        }
        // Empty primary GPT: probe Backup GPT at last LBA
        GptHeaderParsed backup{};
        if (total_lbas >= 40 && try_parse_gpt_header(reader, total_lbas - 1, total_lbas, backup)) {
            auto bparts = extract_gpt_entries(reader, backup, total_lbas, true);
            if (!bparts.empty()) {
                mark_overlaps(bparts);
                res.scheme = PDR_SCHEME_GPT_BACKUP;
                res.partitions = std::move(bparts);
                return res;
            }
        }
        res.scheme = PDR_SCHEME_GPT;
        return res;
    }

    // 2. Primary GPT missing/damaged: still probe Backup GPT at last LBA
    GptHeaderParsed backup{};
    if (total_lbas >= 40 && try_parse_gpt_header(reader, total_lbas - 1, total_lbas, backup)) {
        auto bparts = extract_gpt_entries(reader, backup, total_lbas, true);
        if (!bparts.empty()) {
            mark_overlaps(bparts);
            res.scheme = PDR_SCHEME_GPT_BACKUP;
            res.partitions = std::move(bparts);
            return res;
        }
    }

    if (!has_mbr_sig) {
        res.scheme = PDR_SCHEME_RAW;
        return res;
    }
    if (is_protective_gpt) {
        res.scheme = PDR_SCHEME_GPT;
        return res;
    }

    // 3. Parse MBR primary & extended/logical partitions
    res.scheme = PDR_SCHEME_MBR;
    uint32_t next_idx = 1;
    for (int i = 0; i < 4; ++i) {
        const size_t off = 446 + static_cast<size_t>(i) * 16;
        const uint8_t boot_flag = mbr[off];
        const uint8_t ptype = mbr[off + 4];
        const uint32_t start_lba = u32(mbr.data(), off + 8);
        const uint32_t total_secs = u32(mbr.data(), off + 12);
        if (ptype == 0 || total_secs == 0) continue;

        if (ptype == 0x05 || ptype == 0x0F) {
            parse_ebr_chain(reader, start_lba, total_lbas, next_idx, res.partitions);
            continue;
        }
        uint64_t end_lba = static_cast<uint64_t>(start_lba) + static_cast<uint64_t>(total_secs) - 1ULL;
        uint64_t size_bytes = 0;
        if (!pdr::storage::safe_mul_u64(total_secs, sec, size_bytes)) continue;

        pdr_partition_info_t p{};
        p.index = next_idx++;
        p.sector_size = sec;
        p.start_lba = start_lba;
        p.end_lba = end_lba;
        p.size_bytes = size_bytes;
        p.scheme = PDR_SCHEME_MBR;
        p.is_bootable = (boot_flag == 0x80) ? 1 : 0;
        bool in_bounds = (total_lbas == 0 || end_lba < total_lbas);
        p.confidence = in_bounds ? 92 : 45;
        copy_str(p.type_name, sizeof(p.type_name), mbr_type_name(ptype));
        copy_str(p.status, sizeof(p.status), in_bounds ? "Active" : "Out of Bounds");
        copy_str(p.evidence, sizeof(p.evidence), in_bounds ? "MBR primary partition entry (0x55AA)" : "MBR entry exceeds disk size");
        if (!in_bounds) {
            copy_str(p.limitations, sizeof(p.limitations), "Partition end LBA exceeds detected disk capacity.");
        }
        probe_partition_fs(reader, p);
        res.partitions.push_back(p);
    }

    mark_overlaps(res.partitions);
    return res;
}

} // namespace pdr::fs
