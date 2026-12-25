#pragma once

#include <cstdint>
#include <cstddef>
#include <limits>
#include <mutex>
#include <string>
#include <vector>

#include "pdr_c_api.h"

namespace pdr::storage {

inline bool safe_add_u64(uint64_t a, uint64_t b, uint64_t& out) noexcept {
    if (a > std::numeric_limits<uint64_t>::max() - b) {
        return false;
    }
    out = a + b;
    return true;
}

inline bool safe_mul_u64(uint64_t a, uint64_t b, uint64_t& out) noexcept {
    if (a != 0 && b > std::numeric_limits<uint64_t>::max() / a) {
        return false;
    }
    out = a * b;
    return true;
}

struct BadSectorRecord {
    uint64_t offset_bytes = 0;
    uint64_t length_bytes = 0;
    int32_t error_code = 0;
    std::string message;
};

struct ReadResult {
    pdr_status_t status = PDR_OK;
    size_t bytes_read = 0;
    std::string error_message;
};

/*
 * Strictly read-only, thread-safe, sector-aligned block reader base class.
 * Never opens devices or files with write permissions.
 */
class ReadOnlyBlockReader {
public:
    ReadOnlyBlockReader(std::string device_id, uint64_t size_bytes, uint32_t sector_size, uint32_t max_retries = 2);
    virtual ~ReadOnlyBlockReader() = default;

    ReadOnlyBlockReader(const ReadOnlyBlockReader&) = delete;
    ReadOnlyBlockReader& operator=(const ReadOnlyBlockReader&) = delete;

    const std::string& device_id() const noexcept { return device_id_; }
    uint64_t size_bytes() const noexcept { return size_bytes_; }
    uint32_t sector_size() const noexcept { return sector_size_; }

    ReadResult read_at(uint64_t offset, uint8_t* out_buffer, size_t length, bool allow_bad_sectors);
    std::vector<BadSectorRecord> get_bad_sectors() const;
    virtual void close() noexcept = 0;

protected:
    virtual ReadResult read_raw_locked(uint64_t aligned_offset, uint8_t* out_buffer, size_t aligned_length) = 0;
    void record_bad_sector_locked(uint64_t offset, uint64_t length, int32_t code, const std::string& msg);

    std::string device_id_;
    uint64_t size_bytes_ = 0;
    uint32_t sector_size_ = 512;
    uint32_t max_retries_ = 2;
    bool closed_ = false;
    mutable std::mutex mutex_;
    std::vector<BadSectorRecord> bad_sectors_;

private:
    ReadResult read_aligned_locked(uint64_t offset, uint8_t* out_buffer, size_t length);
    ReadResult read_resilient_locked(uint64_t offset, uint8_t* out_buffer, size_t length, const ReadResult& initial_err);
};

} // namespace pdr::storage
