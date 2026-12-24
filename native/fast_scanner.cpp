/*
 * fast_scanner.cpp - High-performance C++17 block scanner for SSD MASTER DATA RECOVERY.
 *
 * Accelerates two hot paths during Deep Scan of large 256GB+ SSDs:
 *   1. Counting all-zero (TRIM-erased) 4KB blocks in a buffer.
 *   2. Fast multi-pattern first-byte + full-prefix matching for file signatures
 *      and boot sector markers ("NTFS    ", "EXFAT   ", "FAT32   ", "FILE").
 *
 * Build on Linux:
 *   g++ -O3 -shared -fPIC native/fast_scanner.cpp -o native/libfast_scanner.so
 * Build on Windows (MinGW-w64):
 *   g++ -O3 -shared native/fast_scanner.cpp -o native/fast_scanner.dll -static-libgcc -static-libstdc++
 * Build on Windows (MSVC):
 *   cl /O2 /LD /EHsc native/fast_scanner.cpp /Fe:native/fast_scanner.dll
 */

#include <cstdint>
#include <cstddef>
#include <cstring>
#include <array>

#if defined(_WIN32)
  #define EXPORT_API extern "C" __declspec(dllexport)
#else
  #define EXPORT_API extern "C" __attribute__((visibility("default")))
#endif

EXPORT_API int fast_scanner_version() {
    return 100;
}

EXPORT_API int64_t count_zero_blocks(
    const uint8_t* data,
    size_t length,
    size_t block_size
) {
    if (!data || length == 0 || block_size == 0) {
        return 0;
    }
    int64_t zero_count = 0;
    size_t offset = 0;
    while (offset < length) {
        size_t chunk = (length - offset < block_size) ? (length - offset) : block_size;
        bool all_zero = true;
        size_t i = 0;
        // Compare 8 bytes at a time for high throughput
        for (; i + 8 <= chunk; i += 8) {
            uint64_t v;
            std::memcpy(&v, data + offset + i, 8);
            if (v != 0ULL) {
                all_zero = false;
                break;
            }
        }
        if (all_zero) {
            for (; i < chunk; ++i) {
                if (data[offset + i] != 0) {
                    all_zero = false;
                    break;
                }
            }
        }
        if (all_zero) {
            zero_count++;
        }
        offset += chunk;
    }
    return zero_count;
}

struct SignatureHit {
    uint64_t offset;
    int32_t sig_id;
    int32_t reserved;
};

/*
 * Scan a buffer for an array of byte signatures at a given stride (e.g. 512 for
 * sector-aligned boot/file hits, or 1 for arbitrary offset hits).
 *
 * Returns number of hits written (capped at max_hits).
 */
EXPORT_API int64_t scan_signatures(
    const uint8_t* data,
    size_t length,
    const uint8_t** patterns,
    const size_t* pattern_lens,
    const int32_t* sig_ids,
    size_t num_patterns,
    size_t stride,
    SignatureHit* out_hits,
    size_t max_hits
) {
    if (!data || length == 0 || !patterns || !pattern_lens || !sig_ids || !out_hits || max_hits == 0) {
        return 0;
    }
    if (stride == 0) {
        stride = 1;
    }

    // Build first-byte lookup table for O(1) rejection on most positions
    std::array<bool, 256> first_byte_mask{};
    size_t min_len = length + 1;
    for (size_t p = 0; p < num_patterns; ++p) {
        if (pattern_lens[p] > 0 && patterns[p] != nullptr) {
            first_byte_mask[patterns[p][0]] = true;
            if (pattern_lens[p] < min_len) {
                min_len = pattern_lens[p];
            }
        }
    }
    if (min_len > length) {
        return 0;
    }

    int64_t hit_count = 0;
    const size_t limit = length;

    for (size_t pos = 0; pos + min_len <= limit; pos += stride) {
        uint8_t b = data[pos];
        if (!first_byte_mask[b]) {
            continue;
        }
        // Skip obviously all-zero padded areas quickly when stride == 512
        for (size_t p = 0; p < num_patterns; ++p) {
            size_t plen = pattern_lens[p];
            if (plen == 0 || pos + plen > limit) {
                continue;
            }
            if (data[pos] != patterns[p][0]) {
                continue;
            }
            if (plen == 1 || std::memcmp(data + pos + 1, patterns[p] + 1, plen - 1) == 0) {
                out_hits[hit_count].offset = static_cast<uint64_t>(pos);
                out_hits[hit_count].sig_id = sig_ids[p];
                out_hits[hit_count].reserved = 0;
                hit_count++;
                if (static_cast<size_t>(hit_count) >= max_hits) {
                    return hit_count;
                }
            }
        }
    }
    return hit_count;
}
