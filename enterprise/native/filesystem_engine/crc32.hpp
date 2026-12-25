#pragma once

#include <cstddef>
#include <cstdint>

namespace pdr::fs {

uint32_t crc32_ieee(const uint8_t* data, size_t length, uint32_t seed = 0) noexcept;

} // namespace pdr::fs
