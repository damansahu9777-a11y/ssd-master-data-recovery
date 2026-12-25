#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <string>

namespace pdr::crypto {

class Sha256 {
public:
    Sha256() noexcept;
    void update(const uint8_t* data, size_t len) noexcept;
    std::array<uint8_t, 32> finalize() noexcept;
    static std::string to_hex(const std::array<uint8_t, 32>& digest);

private:
    void transform(const uint8_t block[64]) noexcept;

    uint64_t bit_len_ = 0;
    size_t buf_len_ = 0;
    uint8_t buf_[64]{};
    uint32_t state_[8]{};
};

} // namespace pdr::crypto
