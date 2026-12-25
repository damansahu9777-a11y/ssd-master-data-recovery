#pragma once

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include "block_reader.hpp"

namespace pdr::storage {

class RawImageReader final : public ReadOnlyBlockReader {
public:
    static std::unique_ptr<RawImageReader> open(
        const std::string& path_utf8,
        uint32_t sector_size,
        uint32_t max_retries,
        pdr_status_t& out_status,
        std::string& out_error,
        std::vector<std::pair<uint64_t, uint64_t>> simulated_bad_ranges = {}
    );

    ~RawImageReader() override;
    void close() noexcept override;

protected:
    ReadResult read_raw_locked(uint64_t aligned_offset, uint8_t* out_buffer, size_t aligned_length) override;

private:
    RawImageReader(
        std::string path,
        uint64_t size_bytes,
        uint32_t sector_size,
        uint32_t max_retries,
        void* os_handle,
        std::vector<std::pair<uint64_t, uint64_t>> sim_bad
    );

    void* os_handle_ = nullptr;
    std::vector<std::pair<uint64_t, uint64_t>> sim_bad_;
};

class PhysicalDeviceReader final : public ReadOnlyBlockReader {
public:
    static std::unique_ptr<PhysicalDeviceReader> open(
        const std::string& device_path_utf8,
        uint32_t max_retries,
        pdr_status_t& out_status,
        std::string& out_error
    );

    ~PhysicalDeviceReader() override;
    void close() noexcept override;

protected:
    ReadResult read_raw_locked(uint64_t aligned_offset, uint8_t* out_buffer, size_t aligned_length) override;

private:
    PhysicalDeviceReader(
        std::string device_path,
        uint64_t size_bytes,
        uint32_t sector_size,
        uint32_t max_retries,
        void* os_handle
    );

    void* os_handle_ = nullptr;
};

} // namespace pdr::storage
