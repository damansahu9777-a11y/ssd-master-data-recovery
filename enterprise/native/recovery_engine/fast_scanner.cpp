#include "fast_scanner.hpp"

#include <array>
#include <cstring>

namespace pdr::scan {

int64_t count_zero_blocks_impl(const uint8_t* data, size_t length, size_t block_size) noexcept {
    if (!data || length == 0 || block_size == 0) {
        return 0;
    }
    int64_t zero_count = 0;
    size_t offset = 0;
    while (offset < length) {
        size_t chunk = (length - offset < block_size) ? (length - offset) : block_size;
        bool all_zero = true;
        size_t i = 0;
        for (; i + 8 <= chunk; i += 8) {
            uint64_t v = 0;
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
            ++zero_count;
        }
        offset += chunk;
    }
    return zero_count;
}

int64_t scan_signatures_impl(
    const uint8_t* data,
    size_t length,
    const uint8_t* const* patterns,
    const size_t* pattern_lens,
    const int32_t* sig_ids,
    size_t num_patterns,
    size_t stride,
    pdr_signature_hit_t* out_hits,
    size_t max_hits
) noexcept {
    if (!data || length == 0 || !patterns || !pattern_lens || !sig_ids || !out_hits || max_hits == 0 || num_patterns == 0) {
        return 0;
    }
    if (stride == 0) stride = 1;

    std::array<bool, 256> first_byte{};
    size_t min_len = length + 1;
    for (size_t p = 0; p < num_patterns; ++p) {
        if (patterns[p] && pattern_lens[p] > 0) {
            first_byte[patterns[p][0]] = true;
            if (pattern_lens[p] < min_len) min_len = pattern_lens[p];
        }
    }
    if (min_len > length) {
        return 0;
    }

    int64_t hit_count = 0;
    for (size_t pos = 0; pos + min_len <= length; pos += stride) {
        uint8_t b = data[pos];
        if (!first_byte[b]) continue;
        for (size_t p = 0; p < num_patterns; ++p) {
            size_t plen = pattern_lens[p];
            if (!patterns[p] || plen == 0 || plen > length - pos) continue;
            if (b != patterns[p][0]) continue;
            if (plen == 1 || std::memcmp(data + pos + 1, patterns[p] + 1, plen - 1) == 0) {
                out_hits[hit_count].offset = static_cast<uint64_t>(pos);
                out_hits[hit_count].sig_id = sig_ids[p];
                out_hits[hit_count].reserved = 0;
                ++hit_count;
                if (static_cast<size_t>(hit_count) >= max_hits) {
                    return hit_count;
                }
            }
        }
    }
    return hit_count;
}

} // namespace pdr::scan
