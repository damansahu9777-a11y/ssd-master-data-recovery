#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

#include "crc32.hpp"
#include "image_reader.hpp"
#include "pdr_c_api.h"

namespace {

void require(bool cond, const char* expr, int line) {
    if (!cond) {
        std::cerr << "TEST FAILED at line " << line << ": " << expr << std::endl;
        std::abort();
    }
}

#define PDR_CHECK(expr) require((expr), #expr, __LINE__)

void write_u16(std::vector<uint8_t>& b, size_t off, uint16_t v) {
    b[off] = static_cast<uint8_t>(v & 0xFFu);
    b[off + 1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
}

void write_u32(std::vector<uint8_t>& b, size_t off, uint32_t v) {
    for (size_t i = 0; i < 4; ++i) b[off + i] = static_cast<uint8_t>((v >> (i * 8)) & 0xFFu);
}

void write_u64(std::vector<uint8_t>& b, size_t off, uint64_t v) {
    for (size_t i = 0; i < 8; ++i) b[off + i] = static_cast<uint8_t>((v >> (i * 8)) & 0xFFu);
}

void test_abi_and_sha256() {
    PDR_CHECK(pdr_get_abi_version() == PDR_ABI_VERSION);
    PDR_CHECK(std::strlen(pdr_get_engine_version()) > 0);

    const uint8_t msg[] = "abc";
    char hex[65]{};
    PDR_CHECK(pdr_sha256_buffer(msg, 3, hex) == PDR_OK);
    PDR_CHECK(std::string(hex) == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");

    PDR_CHECK(pdr_sha256_buffer(nullptr, 0, hex) == PDR_OK);
    PDR_CHECK(std::string(hex) == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
}

void test_zero_blocks_and_signatures() {
    std::vector<uint8_t> buf(4096 * 3, 0);
    buf[4096] = 0xFF;
    buf[4097] = 0xD8;
    buf[4098] = 0xFF;
    buf[4096 + 512] = 0x89;
    buf[4096 + 513] = 'P';
    buf[4096 + 514] = 'N';
    buf[4096 + 515] = 'G';

    PDR_CHECK(pdr_count_zero_blocks(buf.data(), buf.size(), 4096) == 2);

    const uint8_t p_jpg[] = {0xFF, 0xD8, 0xFF};
    const uint8_t p_png[] = {0x89, 'P', 'N', 'G'};
    const uint8_t* pats[] = {p_jpg, p_png};
    const size_t lens[] = {3, 4};
    const int32_t ids[] = {10, 20};
    pdr_signature_hit_t hits[8]{};
    int64_t n = pdr_scan_signatures(buf.data(), buf.size(), pats, lens, ids, 2, 512, hits, 8);
    PDR_CHECK(n == 2);
    PDR_CHECK(hits[0].offset == 4096 && hits[0].sig_id == 10);
    PDR_CHECK(hits[1].offset == 4608 && hits[1].sig_id == 20);
}

void test_boot_sector_validators() {
    std::vector<uint8_t> ntfs(512, 0);
    std::memcpy(ntfs.data() + 3, "NTFS    ", 8);
    write_u16(ntfs, 0x0B, 512);
    ntfs[0x0D] = 8;
    write_u64(ntfs, 0x28, 4095);
    write_u64(ntfs, 0x30, 4);
    ntfs[510] = 0x55;
    ntfs[511] = 0xAA;

    pdr_boot_info_t bi{};
    PDR_CHECK(pdr_probe_boot_sector(ntfs.data(), ntfs.size(), 0, 4096 * 512, 0, &bi) == PDR_OK);
    PDR_CHECK(bi.filesystem == PDR_FS_NTFS);
    PDR_CHECK(bi.cluster_size == 4096);
    PDR_CHECK(bi.mft_offset == 16384);

    std::vector<uint8_t> fat16(512, 0);
    fat16[0] = 0xEB; fat16[1] = 0x3C; fat16[2] = 0x90;
    write_u16(fat16, 0x0B, 512);
    fat16[0x0D] = 4;
    write_u16(fat16, 0x0E, 1);
    fat16[0x10] = 2;
    write_u16(fat16, 0x11, 512);
    write_u16(fat16, 0x13, 32768);
    write_u16(fat16, 0x16, 32);
    fat16[0x26] = 0x29;
    std::memcpy(fat16.data() + 0x2B, "DATA16     ", 11);
    std::memcpy(fat16.data() + 0x36, "FAT16   ", 8);
    fat16[510] = 0x55; fat16[511] = 0xAA;
    PDR_CHECK(pdr_probe_boot_sector(fat16.data(), fat16.size(), 0, 32768 * 512, 0, &bi) == PDR_OK);
    PDR_CHECK(bi.filesystem == PDR_FS_FAT16);
    PDR_CHECK(std::string(bi.label) == "DATA16");

    std::vector<uint8_t> bl(512, 0);
    std::memcpy(bl.data() + 3, "-FVE-FS-", 8);
    PDR_CHECK(pdr_probe_boot_sector(bl.data(), bl.size(), 0, 1024 * 1024, 0, &bi) == PDR_OK);
    PDR_CHECK(bi.filesystem == PDR_FS_BITLOCKER);
}

void test_backup_gpt_and_overlap_detection() {
    auto tmp = std::filesystem::temp_directory_path() / "pdr_native_gpt_test.img";
    const uint32_t sec = 512;
    const uint64_t total_lbas = 2048;
    std::vector<uint8_t> img(total_lbas * sec, 0);

    img[446 + 4] = 0xEE;
    img[510] = 0x55;
    img[511] = 0xAA;

    const uint64_t ent_lba = total_lbas - 33;
    std::vector<uint8_t> entries(128 * 128, 0);
    const uint8_t basic_guid[16] = {
        0xA2, 0xA0, 0xD0, 0xEB, 0xE5, 0xB9, 0x33, 0x44, 0x87, 0xC0, 0x68, 0xB6, 0xB7, 0x26, 0x99, 0xC7
    };
    std::memcpy(entries.data(), basic_guid, 16);
    entries[16] = 1;
    write_u64(entries, 32, 64);
    write_u64(entries, 40, 1024);
    const char* name = "OldData";
    for (size_t i = 0; name[i]; ++i) write_u16(entries, 56 + i * 2, static_cast<uint16_t>(name[i]));

    std::memcpy(entries.data() + 128, basic_guid, 16);
    entries[128 + 16] = 2;
    write_u64(entries, 128 + 32, 512);
    write_u64(entries, 128 + 40, 1500);

    std::memcpy(img.data() + ent_lba * sec, entries.data(), entries.size());
    uint32_t ent_crc = pdr::fs::crc32_ieee(entries.data(), entries.size());

    std::vector<uint8_t> hdr(sec, 0);
    std::memcpy(hdr.data(), "EFI PART", 8);
    write_u32(hdr, 12, 92);
    write_u64(hdr, 24, total_lbas - 1);
    write_u64(hdr, 32, 1);
    write_u64(hdr, 40, 34);
    write_u64(hdr, 48, total_lbas - 34);
    write_u64(hdr, 72, ent_lba);
    write_u32(hdr, 80, 128);
    write_u32(hdr, 84, 128);
    write_u32(hdr, 88, ent_crc);
    uint32_t hdr_crc = pdr::fs::crc32_ieee(hdr.data(), 92);
    write_u32(hdr, 16, hdr_crc);
    std::memcpy(img.data() + (total_lbas - 1) * sec, hdr.data(), sec);

    {
        std::ofstream ofs(tmp, std::ios::binary);
        ofs.write(reinterpret_cast<const char*>(img.data()), static_cast<std::streamsize>(img.size()));
    }

    pdr_engine_handle eng = nullptr;
    PDR_CHECK(pdr_engine_create(&eng) == PDR_OK);
    pdr_reader_handle rdr = nullptr;
    PDR_CHECK(pdr_reader_open_image(eng, tmp.string().c_str(), 512, 1, &rdr) == PDR_OK);

    int32_t scheme = 0;
    pdr_partition_info_t* parts = nullptr;
    size_t count = 0;
    PDR_CHECK(pdr_analyze_partitions(rdr, &scheme, &parts, &count) == PDR_OK);
    PDR_CHECK(scheme == PDR_SCHEME_GPT_BACKUP);
    PDR_CHECK(count == 2);
    PDR_CHECK(parts[0].is_lost_candidate == 1);
    PDR_CHECK(parts[0].overlaps_another == 1);
    PDR_CHECK(parts[1].overlaps_another == 1);
    PDR_CHECK(std::string(parts[0].label) == "OldData");

    pdr_free_partition_list(parts);
    pdr_reader_close(rdr);
    pdr_engine_destroy(eng);
    std::filesystem::remove(tmp);
}

void test_bad_sector_bisection() {
    auto tmp = std::filesystem::temp_directory_path() / "pdr_native_bad_sec.img";
    std::vector<uint8_t> img(4096, 0x42);
    {
        std::ofstream ofs(tmp, std::ios::binary);
        ofs.write(reinterpret_cast<const char*>(img.data()), static_cast<std::streamsize>(img.size()));
    }
    pdr_status_t st = PDR_OK;
    std::string err;
    auto rdr = pdr::storage::RawImageReader::open(tmp.string(), 512, 1, st, err, {{1024, 512}});
    PDR_CHECK(rdr && st == PDR_OK);

    std::vector<uint8_t> out(4096, 0xAA);
    auto r = rdr->read_at(0, out.data(), out.size(), true);
    PDR_CHECK(r.status == PDR_OK && r.bytes_read == 4096);
    PDR_CHECK(out[0] == 0x42);
    PDR_CHECK(out[1024] == 0x00);
    PDR_CHECK(out[2048] == 0x42);
    auto bad = rdr->get_bad_sectors();
    PDR_CHECK(bad.size() == 1);
    PDR_CHECK(bad[0].offset_bytes == 1024 && bad[0].length_bytes == 512);
    rdr->close();
    std::filesystem::remove(tmp);
}

} // namespace

int main() {
    test_abi_and_sha256();
    test_zero_blocks_and_signatures();
    test_boot_sector_validators();
    test_backup_gpt_and_overlap_detection();
    test_bad_sector_bisection();
    std::cout << "All C++20 native tests PASSED!" << std::endl;
    return 0;
}
