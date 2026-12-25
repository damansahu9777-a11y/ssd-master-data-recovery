#include "crc32.hpp"

#include <array>

namespace pdr::fs {

namespace {
constexpr std::array<uint32_t, 256> make_crc_table() noexcept {
    std::array<uint32_t, 256> table{};
    for (uint32_t i = 0; i < 256; ++i) {
        uint32_t c = i;
        for (int j = 0; j < 8; ++j) {
            c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
        }
        table[i] = c;
    }
    return table;
}

constexpr auto kCrcTable = make_crc_table();
} // namespace

uint32_t crc32_ieee(const uint8_t* data, size_t length, uint32_t seed) noexcept {
    if (!data || length == 0) return seed;
    uint32_t c = ~seed;
    for (size_t i = 0; i < length; ++i) {
        c = kCrcTable[(c ^ data[i]) & 0xFFu] ^ (c >> 8);
    }
    return ~c;
}

} // namespace pdr::fs
