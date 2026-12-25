#include "block_reader.hpp"

#include <algorithm>
#include <cstring>

namespace pdr::storage {

ReadOnlyBlockReader::ReadOnlyBlockReader(std::string device_id, uint64_t size_bytes, uint32_t sector_size, uint32_t max_retries)
    : device_id_(std::move(device_id)),
      size_bytes_(size_bytes),
      sector_size_(std::max<uint32_t>(512u, sector_size)),
      max_retries_(std::min<uint32_t>(max_retries, 16u)) {
    // Enforce power-of-two sector size fallback
    if ((sector_size_ & (sector_size_ - 1u)) != 0u) {
        sector_size_ = 512u;
    }
}

void ReadOnlyBlockReader::record_bad_sector_locked(uint64_t offset, uint64_t length, int32_t code, const std::string& msg) {
    if (bad_sectors_.size() < 100000u) {
        bad_sectors_.push_back(BadSectorRecord{offset, length, code, msg});
    }
}

std::vector<BadSectorRecord> ReadOnlyBlockReader::get_bad_sectors() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return bad_sectors_;
}

ReadResult ReadOnlyBlockReader::read_at(uint64_t offset, uint8_t* out_buffer, size_t length, bool allow_bad_sectors) {
    if (!out_buffer && length > 0) {
        return {PDR_ERR_INVALID_ARG, 0, "Output buffer is null."};
    }
    if (length == 0) {
        return {PDR_OK, 0, {}};
    }

    uint64_t end_req = 0;
    if (!safe_add_u64(offset, static_cast<uint64_t>(length), end_req)) {
        return {PDR_ERR_OVERFLOW, 0, "Read offset + length overflows 64-bit range."};
    }

    std::lock_guard<std::mutex> lock(mutex_);
    if (closed_) {
        return {PDR_ERR_IO_ERROR, 0, "Block reader is closed."};
    }
    if (size_bytes_ > 0 && offset >= size_bytes_) {
        return {PDR_OK, 0, {}};
    }

    size_t clamped_len = length;
    if (size_bytes_ > 0 && end_req > size_bytes_) {
        clamped_len = static_cast<size_t>(size_bytes_ - offset);
    }

    ReadResult res = read_aligned_locked(offset, out_buffer, clamped_len);
    if (res.status == PDR_OK || !allow_bad_sectors) {
        return res;
    }
    if (res.status == PDR_ERR_DEVICE_DISCONNECTED || res.status == PDR_ERR_ACCESS_DENIED) {
        return res;
    }
    return read_resilient_locked(offset, out_buffer, clamped_len, res);
}

ReadResult ReadOnlyBlockReader::read_aligned_locked(uint64_t offset, uint8_t* out_buffer, size_t length) {
    const uint64_t sec = sector_size_;
    const uint64_t aligned_start = (offset / sec) * sec;
    const uint64_t pad_front = offset - aligned_start;

    uint64_t total_needed = 0;
    if (!safe_add_u64(pad_front, static_cast<uint64_t>(length), total_needed)) {
        return {PDR_ERR_OVERFLOW, 0, "Aligned read length overflows."};
    }

    uint64_t rounded_add = 0;
    if (!safe_add_u64(total_needed, sec - 1u, rounded_add)) {
        return {PDR_ERR_OVERFLOW, 0, "Aligned round-up overflows."};
    }
    uint64_t aligned_len = (rounded_add / sec) * sec;

    if (size_bytes_ > 0 && aligned_start < size_bytes_) {
        uint64_t aligned_end = 0;
        if (!safe_add_u64(aligned_start, aligned_len, aligned_end) || aligned_end > size_bytes_) {
            const uint64_t remaining = size_bytes_ - aligned_start;
            if ((size_bytes_ % sec) == 0) {
                aligned_len = std::max<uint64_t>(sec, ((remaining + sec - 1u) / sec) * sec);
            } else {
                aligned_len = remaining;
            }
        }
    }

    // Fast path: already aligned
    if (pad_front == 0 && aligned_len == length) {
        return read_raw_locked(aligned_start, out_buffer, length);
    }

    if (aligned_len > static_cast<uint64_t>(256u * 1024u * 1024u)) {
        return {PDR_ERR_OUT_OF_RANGE, 0, "Single aligned read exceeds 256 MB safety cap."};
    }

    std::vector<uint8_t> temp(static_cast<size_t>(aligned_len));
    ReadResult raw = read_raw_locked(aligned_start, temp.data(), temp.size());
    if (raw.status != PDR_OK) {
        return raw;
    }
    if (raw.bytes_read <= static_cast<size_t>(pad_front)) {
        return {PDR_OK, 0, {}};
    }
    const size_t available = raw.bytes_read - static_cast<size_t>(pad_front);
    const size_t to_copy = std::min(available, length);
    std::memcpy(out_buffer, temp.data() + static_cast<size_t>(pad_front), to_copy);
    return {PDR_OK, to_copy, {}};
}

ReadResult ReadOnlyBlockReader::read_resilient_locked(
    uint64_t offset, uint8_t* out_buffer, size_t length, const ReadResult& initial_err
) {
    const size_t sec = sector_size_;
    if (length <= sec) {
        ReadResult last_err = initial_err;
        for (uint32_t attempt = 0; attempt < max_retries_; ++attempt) {
            ReadResult retry = read_aligned_locked(offset, out_buffer, length);
            if (retry.status == PDR_OK) {
                return retry;
            }
            last_err = retry;
        }
        std::memset(out_buffer, 0, length);
        record_bad_sector_locked(offset, length, static_cast<int32_t>(last_err.status), last_err.error_message);
        return {PDR_OK, length, {}};
    }

    size_t mid = ((length / 2u) / sec) * sec;
    if (mid == 0) {
        mid = sec;
    }

    ReadResult left = read_aligned_locked(offset, out_buffer, mid);
    if (left.status != PDR_OK) {
        if (left.status == PDR_ERR_DEVICE_DISCONNECTED || left.status == PDR_ERR_ACCESS_DENIED) {
            return left;
        }
        left = read_resilient_locked(offset, out_buffer, mid, left);
        if (left.status != PDR_OK) {
            return left;
        }
    }

    ReadResult right = read_aligned_locked(offset + mid, out_buffer + mid, length - mid);
    if (right.status != PDR_OK) {
        if (right.status == PDR_ERR_DEVICE_DISCONNECTED || right.status == PDR_ERR_ACCESS_DENIED) {
            return right;
        }
        right = read_resilient_locked(offset + mid, out_buffer + mid, length - mid, right);
        if (right.status != PDR_OK) {
            return right;
        }
    }

    return {PDR_OK, left.bytes_read + right.bytes_read, {}};
}

} // namespace pdr::storage
