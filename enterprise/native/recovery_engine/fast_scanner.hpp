#pragma once

#include <cstddef>
#include <cstdint>

#include "pdr_c_api.h"

namespace pdr::scan {

int64_t count_zero_blocks_impl(const uint8_t* data, size_t length, size_t block_size) noexcept;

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
) noexcept;

} // namespace pdr::scan
