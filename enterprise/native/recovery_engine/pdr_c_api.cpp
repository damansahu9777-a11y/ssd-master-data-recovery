#include "pdr_c_api.h"

#include <algorithm>
#include <cstring>
#include <fstream>
#include <memory>
#include <new>
#include <string>
#include <vector>

#include "block_reader.hpp"
#include "boot_sector_validator.hpp"
#include "disk_enumerator.hpp"
#include "fast_scanner.hpp"
#include "image_reader.hpp"
#include "partition_analyzer.hpp"
#include "sha256.hpp"

struct pdr_engine_s {
    uint32_t abi_version = PDR_ABI_VERSION;
};

struct pdr_reader_s {
    std::unique_ptr<pdr::storage::ReadOnlyBlockReader> impl;
};

namespace {

thread_local std::string g_last_error;

void set_error(const std::string& msg) noexcept {
    try {
        g_last_error = msg;
    } catch (...) {
        // Never allow allocation errors to cross C ABI.
    }
}

void clear_error() noexcept {
    g_last_error.clear();
}

void copy_detail(char* dst, size_t cap, const std::string& src) noexcept {
    if (!dst || cap == 0) return;
    size_t n = std::min(cap - 1, src.size());
    std::memcpy(dst, src.data(), n);
    dst[n] = '\0';
}

} // namespace

extern "C" {

PDR_API uint32_t PDR_CALL pdr_get_abi_version(void) {
    return PDR_ABI_VERSION;
}

PDR_API const char* PDR_CALL pdr_get_engine_version(void) {
    return PDR_ENGINE_VERSION_STR;
}

PDR_API const char* PDR_CALL pdr_last_error_message(void) {
    return g_last_error.c_str();
}

PDR_API pdr_status_t PDR_CALL pdr_engine_create(pdr_engine_handle* out_engine) {
    if (!out_engine) {
        set_error("out_engine pointer is null.");
        return PDR_ERR_INVALID_ARG;
    }
    *out_engine = nullptr;
    try {
        *out_engine = new pdr_engine_s();
        clear_error();
        return PDR_OK;
    } catch (const std::exception& ex) {
        set_error(ex.what());
        return PDR_ERR_INTERNAL;
    } catch (...) {
        set_error("Unknown native error creating engine.");
        return PDR_ERR_INTERNAL;
    }
}

PDR_API void PDR_CALL pdr_engine_destroy(pdr_engine_handle engine) {
    delete engine;
}

PDR_API pdr_status_t PDR_CALL pdr_list_disks(
    pdr_engine_handle engine,
    pdr_disk_info_t** out_disks,
    size_t* out_count
) {
    if (!engine || !out_disks || !out_count) {
        set_error("Invalid argument to pdr_list_disks.");
        return PDR_ERR_INVALID_ARG;
    }
    *out_disks = nullptr;
    *out_count = 0;
    try {
        pdr_status_t st = PDR_OK;
        std::string err;
        auto list = pdr::storage::enumerate_physical_disks(st, err);
        if (st != PDR_OK) {
            set_error(err);
            return st;
        }
        if (!list.empty()) {
            auto* arr = new pdr_disk_info_t[list.size()];
            std::memcpy(arr, list.data(), list.size() * sizeof(pdr_disk_info_t));
            *out_disks = arr;
            *out_count = list.size();
        }
        clear_error();
        return PDR_OK;
    } catch (const std::exception& ex) {
        set_error(ex.what());
        return PDR_ERR_INTERNAL;
    } catch (...) {
        set_error("Unknown native error enumerating disks.");
        return PDR_ERR_INTERNAL;
    }
}

PDR_API void PDR_CALL pdr_free_disk_list(pdr_disk_info_t* disks) {
    delete[] disks;
}

PDR_API pdr_status_t PDR_CALL pdr_check_same_physical_disk(
    const char* source_device_id,
    const char* destination_path,
    int32_t* out_is_same,
    char* out_detail,
    size_t detail_cap
) {
    if (!source_device_id || !destination_path || !out_is_same) {
        set_error("Invalid argument to pdr_check_same_physical_disk.");
        return PDR_ERR_INVALID_ARG;
    }
    *out_is_same = 1; // Fail-closed
    try {
        bool is_same = true;
        std::string detail;
        pdr_status_t st = pdr::storage::check_same_physical_disk(source_device_id, destination_path, is_same, detail);
        *out_is_same = is_same ? 1 : 0;
        copy_detail(out_detail, detail_cap, detail);
        if (st != PDR_OK) set_error(detail);
        else clear_error();
        return st;
    } catch (const std::exception& ex) {
        set_error(ex.what());
        copy_detail(out_detail, detail_cap, ex.what());
        return PDR_ERR_INTERNAL;
    } catch (...) {
        set_error("Unknown native error checking destination disk.");
        return PDR_ERR_INTERNAL;
    }
}

PDR_API pdr_status_t PDR_CALL pdr_reader_open_image(
    pdr_engine_handle engine,
    const char* image_path_utf8,
    uint32_t sector_size,
    uint32_t max_retries,
    pdr_reader_handle* out_reader
) {
    if (!engine || !image_path_utf8 || !out_reader) {
        set_error("Invalid argument to pdr_reader_open_image.");
        return PDR_ERR_INVALID_ARG;
    }
    *out_reader = nullptr;
    try {
        pdr_status_t st = PDR_OK;
        std::string err;
        auto impl = pdr::storage::RawImageReader::open(image_path_utf8, sector_size, max_retries, st, err);
        if (!impl || st != PDR_OK) {
            set_error(err);
            return st == PDR_OK ? PDR_ERR_IO_ERROR : st;
        }
        *out_reader = new pdr_reader_s{std::move(impl)};
        clear_error();
        return PDR_OK;
    } catch (const std::exception& ex) {
        set_error(ex.what());
        return PDR_ERR_INTERNAL;
    } catch (...) {
        set_error("Unknown native error opening image.");
        return PDR_ERR_INTERNAL;
    }
}

PDR_API pdr_status_t PDR_CALL pdr_reader_open_device(
    pdr_engine_handle engine,
    const char* device_path_utf8,
    uint32_t max_retries,
    pdr_reader_handle* out_reader
) {
    if (!engine || !device_path_utf8 || !out_reader) {
        set_error("Invalid argument to pdr_reader_open_device.");
        return PDR_ERR_INVALID_ARG;
    }
    *out_reader = nullptr;
    try {
        pdr_status_t st = PDR_OK;
        std::string err;
        auto impl = pdr::storage::PhysicalDeviceReader::open(device_path_utf8, max_retries, st, err);
        if (!impl || st != PDR_OK) {
            set_error(err);
            return st == PDR_OK ? PDR_ERR_IO_ERROR : st;
        }
        *out_reader = new pdr_reader_s{std::move(impl)};
        clear_error();
        return PDR_OK;
    } catch (const std::exception& ex) {
        set_error(ex.what());
        return PDR_ERR_INTERNAL;
    } catch (...) {
        set_error("Unknown native error opening physical device.");
        return PDR_ERR_INTERNAL;
    }
}

PDR_API void PDR_CALL pdr_reader_close(pdr_reader_handle reader) {
    if (reader) {
        if (reader->impl) reader->impl->close();
        delete reader;
    }
}

PDR_API pdr_status_t PDR_CALL pdr_reader_get_info(
    pdr_reader_handle reader,
    uint64_t* out_size_bytes,
    uint32_t* out_sector_size
) {
    if (!reader || !reader->impl || !out_size_bytes || !out_sector_size) {
        set_error("Invalid argument to pdr_reader_get_info.");
        return PDR_ERR_INVALID_ARG;
    }
    *out_size_bytes = reader->impl->size_bytes();
    *out_sector_size = reader->impl->sector_size();
    clear_error();
    return PDR_OK;
}

PDR_API pdr_status_t PDR_CALL pdr_reader_read_at(
    pdr_reader_handle reader,
    uint64_t offset_bytes,
    uint8_t* out_buffer,
    size_t length_bytes,
    int32_t allow_bad_sectors,
    size_t* out_bytes_read
) {
    if (!reader || !reader->impl || !out_bytes_read) {
        set_error("Invalid argument to pdr_reader_read_at.");
        return PDR_ERR_INVALID_ARG;
    }
    *out_bytes_read = 0;
    try {
        auto res = reader->impl->read_at(offset_bytes, out_buffer, length_bytes, allow_bad_sectors != 0);
        *out_bytes_read = res.bytes_read;
        if (res.status != PDR_OK) {
            set_error(res.error_message);
            return res.status;
        }
        clear_error();
        return PDR_OK;
    } catch (const std::exception& ex) {
        set_error(ex.what());
        return PDR_ERR_INTERNAL;
    } catch (...) {
        set_error("Unknown native error reading bytes.");
        return PDR_ERR_INTERNAL;
    }
}

PDR_API pdr_status_t PDR_CALL pdr_reader_get_bad_sectors(
    pdr_reader_handle reader,
    pdr_bad_sector_t** out_entries,
    size_t* out_count
) {
    if (!reader || !reader->impl || !out_entries || !out_count) {
        set_error("Invalid argument to pdr_reader_get_bad_sectors.");
        return PDR_ERR_INVALID_ARG;
    }
    *out_entries = nullptr;
    *out_count = 0;
    try {
        auto list = reader->impl->get_bad_sectors();
        if (!list.empty()) {
            auto* arr = new pdr_bad_sector_t[list.size()];
            for (size_t i = 0; i < list.size(); ++i) {
                arr[i] = pdr_bad_sector_t{};
                arr[i].offset_bytes = list[i].offset_bytes;
                arr[i].length_bytes = list[i].length_bytes;
                arr[i].error_code = list[i].error_code;
                copy_detail(arr[i].message, sizeof(arr[i].message), list[i].message);
            }
            *out_entries = arr;
            *out_count = list.size();
        }
        clear_error();
        return PDR_OK;
    } catch (const std::exception& ex) {
        set_error(ex.what());
        return PDR_ERR_INTERNAL;
    } catch (...) {
        set_error("Unknown native error getting bad sectors.");
        return PDR_ERR_INTERNAL;
    }
}

PDR_API void PDR_CALL pdr_free_bad_sectors(pdr_bad_sector_t* entries) {
    delete[] entries;
}

PDR_API pdr_status_t PDR_CALL pdr_analyze_partitions(
    pdr_reader_handle reader,
    int32_t* out_scheme,
    pdr_partition_info_t** out_partitions,
    size_t* out_count
) {
    if (!reader || !reader->impl || !out_scheme || !out_partitions || !out_count) {
        set_error("Invalid argument to pdr_analyze_partitions.");
        return PDR_ERR_INVALID_ARG;
    }
    *out_scheme = PDR_SCHEME_UNKNOWN;
    *out_partitions = nullptr;
    *out_count = 0;
    try {
        pdr_status_t st = PDR_OK;
        std::string err;
        auto res = pdr::fs::analyze_partitions(*reader->impl, st, err);
        if (st != PDR_OK) {
            set_error(err);
            return st;
        }
        *out_scheme = static_cast<int32_t>(res.scheme);
        if (!res.partitions.empty()) {
            auto* arr = new pdr_partition_info_t[res.partitions.size()];
            std::memcpy(arr, res.partitions.data(), res.partitions.size() * sizeof(pdr_partition_info_t));
            *out_partitions = arr;
            *out_count = res.partitions.size();
        }
        clear_error();
        return PDR_OK;
    } catch (const std::exception& ex) {
        set_error(ex.what());
        return PDR_ERR_INTERNAL;
    } catch (...) {
        set_error("Unknown native error analyzing partitions.");
        return PDR_ERR_INTERNAL;
    }
}

PDR_API void PDR_CALL pdr_free_partition_list(pdr_partition_info_t* partitions) {
    delete[] partitions;
}

PDR_API pdr_status_t PDR_CALL pdr_probe_boot_sector(
    const uint8_t* sector_data,
    size_t sector_len,
    uint64_t sector_offset,
    uint64_t disk_size,
    int32_t is_backup,
    pdr_boot_info_t* out_info
) {
    if (!sector_data || !out_info) {
        set_error("Invalid argument to pdr_probe_boot_sector.");
        return PDR_ERR_INVALID_ARG;
    }
    *out_info = pdr_boot_info_t{};
    bool ok = pdr::fs::validate_boot_sector(sector_data, sector_len, sector_offset, disk_size, is_backup != 0, *out_info);
    clear_error();
    return ok ? PDR_OK : PDR_ERR_NOT_FOUND;
}

PDR_API int64_t PDR_CALL pdr_count_zero_blocks(
    const uint8_t* data,
    size_t length,
    size_t block_size
) {
    return pdr::scan::count_zero_blocks_impl(data, length, block_size);
}

PDR_API int64_t PDR_CALL pdr_scan_signatures(
    const uint8_t* data,
    size_t length,
    const uint8_t* const* patterns,
    const size_t* pattern_lens,
    const int32_t* sig_ids,
    size_t num_patterns,
    size_t stride,
    pdr_signature_hit_t* out_hits,
    size_t max_hits
) {
    return pdr::scan::scan_signatures_impl(
        data, length, patterns, pattern_lens, sig_ids, num_patterns, stride, out_hits, max_hits
    );
}

PDR_API pdr_status_t PDR_CALL pdr_sha256_buffer(
    const uint8_t* data,
    size_t length,
    char out_hex[65]
) {
    if ((!data && length > 0) || !out_hex) {
        set_error("Invalid argument to pdr_sha256_buffer.");
        return PDR_ERR_INVALID_ARG;
    }
    try {
        pdr::crypto::Sha256 hasher;
        if (length > 0) hasher.update(data, length);
        auto hex = pdr::crypto::Sha256::to_hex(hasher.finalize());
        std::memcpy(out_hex, hex.c_str(), 65);
        clear_error();
        return PDR_OK;
    } catch (const std::exception& ex) {
        set_error(ex.what());
        return PDR_ERR_INTERNAL;
    } catch (...) {
        set_error("Unknown native error hashing buffer.");
        return PDR_ERR_INTERNAL;
    }
}

PDR_API pdr_status_t PDR_CALL pdr_sha256_file(
    const char* file_path_utf8,
    char out_hex[65]
) {
    if (!file_path_utf8 || !out_hex) {
        set_error("Invalid argument to pdr_sha256_file.");
        return PDR_ERR_INVALID_ARG;
    }
    try {
        std::ifstream ifs(file_path_utf8, std::ios::binary);
        if (!ifs) {
            set_error("Failed to open file for SHA-256 read-only.");
            return PDR_ERR_NOT_FOUND;
        }
        pdr::crypto::Sha256 hasher;
        std::vector<uint8_t> buf(1024u * 1024u);
        while (ifs) {
            ifs.read(reinterpret_cast<char*>(buf.data()), static_cast<std::streamsize>(buf.size()));
            std::streamsize got = ifs.gcount();
            if (got > 0) hasher.update(buf.data(), static_cast<size_t>(got));
        }
        if (ifs.bad()) {
            set_error("I/O error reading file for SHA-256.");
            return PDR_ERR_IO_ERROR;
        }
        auto hex = pdr::crypto::Sha256::to_hex(hasher.finalize());
        std::memcpy(out_hex, hex.c_str(), 65);
        clear_error();
        return PDR_OK;
    } catch (const std::exception& ex) {
        set_error(ex.what());
        return PDR_ERR_INTERNAL;
    } catch (...) {
        set_error("Unknown native error hashing file.");
        return PDR_ERR_INTERNAL;
    }
}

} // extern "C"
