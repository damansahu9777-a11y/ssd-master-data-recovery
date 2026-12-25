#include "image_reader.hpp"

#include <cerrno>
#include <cstring>
#include <limits>

#if defined(_WIN32)
  #include <windows.h>
  #include <winioctl.h>
#else
  #include <fcntl.h>
  #include <sys/ioctl.h>
  #include <sys/stat.h>
  #include <unistd.h>
  #if defined(__linux__)
    #include <linux/fs.h>
  #endif
#endif

namespace pdr::storage {

namespace {
#if defined(_WIN32)
std::wstring utf8_to_wide(const std::string& s) {
    if (s.empty()) return {};
    int needed = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), static_cast<int>(s.size()), nullptr, 0);
    if (needed <= 0) return {};
    std::wstring w(static_cast<size_t>(needed), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.c_str(), static_cast<int>(s.size()), w.data(), needed);
    return w;
}

pdr_status_t win32_err_to_status(DWORD err) {
    if (err == ERROR_ACCESS_DENIED) return PDR_ERR_ACCESS_DENIED;
    if (err == ERROR_FILE_NOT_FOUND || err == ERROR_PATH_NOT_FOUND) return PDR_ERR_NOT_FOUND;
    if (err == ERROR_DEVICE_NOT_CONNECTED || err == ERROR_NO_SUCH_DEVICE || err == ERROR_BAD_UNIT) {
        return PDR_ERR_DEVICE_DISCONNECTED;
    }
    return PDR_ERR_IO_ERROR;
}
#else
pdr_status_t errno_to_status(int err) {
    if (err == EACCES || err == EPERM) return PDR_ERR_ACCESS_DENIED;
    if (err == ENOENT) return PDR_ERR_NOT_FOUND;
    if (err == ENODEV || err == ENXIO) return PDR_ERR_DEVICE_DISCONNECTED;
    return PDR_ERR_IO_ERROR;
}
#endif
} // namespace

RawImageReader::RawImageReader(
    std::string path,
    uint64_t size_bytes,
    uint32_t sector_size,
    uint32_t max_retries,
    void* os_handle,
    std::vector<std::pair<uint64_t, uint64_t>> sim_bad
)
    : ReadOnlyBlockReader(std::move(path), size_bytes, sector_size, max_retries),
      os_handle_(os_handle),
      sim_bad_(std::move(sim_bad)) {}

RawImageReader::~RawImageReader() {
    close();
}

std::unique_ptr<RawImageReader> RawImageReader::open(
    const std::string& path_utf8,
    uint32_t sector_size,
    uint32_t max_retries,
    pdr_status_t& out_status,
    std::string& out_error,
    std::vector<std::pair<uint64_t, uint64_t>> simulated_bad_ranges
) {
    if (path_utf8.empty()) {
        out_status = PDR_ERR_INVALID_ARG;
        out_error = "Image path is empty.";
        return nullptr;
    }

#if defined(_WIN32)
    std::wstring wpath = utf8_to_wide(path_utf8);
    // CRITICAL SAFETY: Strictly GENERIC_READ only.
    HANDLE h = CreateFileW(
        wpath.c_str(),
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        nullptr,
        OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL | FILE_FLAG_RANDOM_ACCESS,
        nullptr
    );
    if (h == INVALID_HANDLE_VALUE) {
        DWORD err = GetLastError();
        out_status = win32_err_to_status(err);
        out_error = "Failed to open image read-only (Win32 error " + std::to_string(err) + ").";
        return nullptr;
    }
    LARGE_INTEGER fsize{};
    if (!GetFileSizeEx(h, &fsize) || fsize.QuadPart < 0) {
        DWORD err = GetLastError();
        CloseHandle(h);
        out_status = win32_err_to_status(err);
        out_error = "Failed to query image file size.";
        return nullptr;
    }
    out_status = PDR_OK;
    return std::unique_ptr<RawImageReader>(new RawImageReader(
        path_utf8, static_cast<uint64_t>(fsize.QuadPart), sector_size, max_retries,
        reinterpret_cast<void*>(h), std::move(simulated_bad_ranges)
    ));
#else
    // CRITICAL SAFETY: Strictly O_RDONLY only.
    int fd = ::open(path_utf8.c_str(), O_RDONLY);
    if (fd < 0) {
        int err = errno;
        out_status = errno_to_status(err);
        out_error = std::string("Failed to open image read-only: ") + std::strerror(err);
        return nullptr;
    }
    struct stat st{};
    if (::fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size < 0) {
        int err = errno;
        ::close(fd);
        out_status = !S_ISREG(st.st_mode) ? PDR_ERR_INVALID_ARG : errno_to_status(err);
        out_error = !S_ISREG(st.st_mode) ? "Target path is not a regular image file." : "fstat failed.";
        return nullptr;
    }
    out_status = PDR_OK;
    return std::unique_ptr<RawImageReader>(new RawImageReader(
        path_utf8, static_cast<uint64_t>(st.st_size), sector_size, max_retries,
        reinterpret_cast<void*>(static_cast<intptr_t>(fd)), std::move(simulated_bad_ranges)
    ));
#endif
}

ReadResult RawImageReader::read_raw_locked(uint64_t aligned_offset, uint8_t* out_buffer, size_t aligned_length) {
    if (!sim_bad_.empty()) {
        uint64_t req_end = 0;
        if (safe_add_u64(aligned_offset, static_cast<uint64_t>(aligned_length), req_end)) {
            for (const auto& [bad_start, bad_len] : sim_bad_) {
                uint64_t bad_end = 0;
                if (safe_add_u64(bad_start, bad_len, bad_end) && bad_start < req_end && bad_end > aligned_offset) {
                    return {PDR_ERR_IO_ERROR, 0, "Simulated bad sector I/O error."};
                }
            }
        }
    }

#if defined(_WIN32)
    HANDLE h = reinterpret_cast<HANDLE>(os_handle_);
    LARGE_INTEGER pos{};
    pos.QuadPart = static_cast<LONGLONG>(aligned_offset);
    if (!SetFilePointerEx(h, pos, nullptr, FILE_BEGIN)) {
        DWORD err = GetLastError();
        return {win32_err_to_status(err), 0, "SetFilePointerEx failed (error " + std::to_string(err) + ")."};
    }
    size_t total = 0;
    while (total < aligned_length) {
        DWORD chunk = static_cast<DWORD>(std::min<size_t>(aligned_length - total, 16u * 1024u * 1024u));
        DWORD read_now = 0;
        if (!ReadFile(h, out_buffer + total, chunk, &read_now, nullptr)) {
            DWORD err = GetLastError();
            return {win32_err_to_status(err), total, "ReadFile failed (error " + std::to_string(err) + ")."};
        }
        if (read_now == 0) break;
        total += read_now;
    }
    return {PDR_OK, total, {}};
#else
    int fd = static_cast<int>(reinterpret_cast<intptr_t>(os_handle_));
    if (aligned_offset > static_cast<uint64_t>(std::numeric_limits<off_t>::max())) {
        return {PDR_ERR_OUT_OF_RANGE, 0, "Offset exceeds off_t limit."};
    }
    size_t total = 0;
    while (total < aligned_length) {
        ssize_t got = ::pread(fd, out_buffer + total, aligned_length - total, static_cast<off_t>(aligned_offset + total));
        if (got < 0) {
            if (errno == EINTR) continue;
            int err = errno;
            return {errno_to_status(err), total, std::string("pread failed: ") + std::strerror(err)};
        }
        if (got == 0) break;
        total += static_cast<size_t>(got);
    }
    return {PDR_OK, total, {}};
#endif
}

void RawImageReader::close() noexcept {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!closed_) {
        closed_ = true;
#if defined(_WIN32)
        if (os_handle_ != nullptr) {
            CloseHandle(reinterpret_cast<HANDLE>(os_handle_));
            os_handle_ = nullptr;
        }
#else
        int fd = static_cast<int>(reinterpret_cast<intptr_t>(os_handle_));
        if (fd >= 0) {
            ::close(fd);
        }
        os_handle_ = reinterpret_cast<void*>(static_cast<intptr_t>(-1));
#endif
    }
}

PhysicalDeviceReader::PhysicalDeviceReader(
    std::string device_path,
    uint64_t size_bytes,
    uint32_t sector_size,
    uint32_t max_retries,
    void* os_handle
)
    : ReadOnlyBlockReader(std::move(device_path), size_bytes, sector_size, max_retries),
      os_handle_(os_handle) {}

PhysicalDeviceReader::~PhysicalDeviceReader() {
    close();
}

std::unique_ptr<PhysicalDeviceReader> PhysicalDeviceReader::open(
    const std::string& device_path_utf8,
    uint32_t max_retries,
    pdr_status_t& out_status,
    std::string& out_error
) {
    if (device_path_utf8.empty()) {
        out_status = PDR_ERR_INVALID_ARG;
        out_error = "Device path is empty.";
        return nullptr;
    }

#if defined(_WIN32)
    std::string lower = device_path_utf8;
    for (char& c : lower) {
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
    }
    if (lower.rfind("\\\\.\\physicaldrive", 0) != 0) {
        out_status = PDR_ERR_INVALID_ARG;
        out_error = "Refusing unexpected device path; expected \\\\.\\PhysicalDriveN.";
        return nullptr;
    }
    std::wstring wpath = utf8_to_wide(device_path_utf8);
    // CRITICAL SAFETY: Strictly GENERIC_READ only. Never requests write access.
    HANDLE h = CreateFileW(
        wpath.c_str(),
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        nullptr,
        OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL,
        nullptr
    );
    if (h == INVALID_HANDLE_VALUE) {
        DWORD err = GetLastError();
        out_status = win32_err_to_status(err);
        out_error = (err == ERROR_ACCESS_DENIED)
            ? "Access denied opening physical drive. Run Partition Data Recovery as Administrator."
            : "Failed to open physical drive read-only (Win32 error " + std::to_string(err) + ").";
        return nullptr;
    }
    uint64_t disk_size = 0;
    uint32_t sector_size = 512;
    DWORD returned = 0;
    GET_LENGTH_INFORMATION len_info{};
    if (DeviceIoControl(h, IOCTL_DISK_GET_LENGTH_INFO, nullptr, 0, &len_info, sizeof(len_info), &returned, nullptr)) {
        if (len_info.Length.QuadPart > 0) {
            disk_size = static_cast<uint64_t>(len_info.Length.QuadPart);
        }
    }
    DISK_GEOMETRY_EX geom{};
    if (DeviceIoControl(h, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, nullptr, 0, &geom, sizeof(geom), &returned, nullptr)) {
        if (geom.Geometry.BytesPerSector >= 512) {
            sector_size = geom.Geometry.BytesPerSector;
        }
        if (disk_size == 0 && geom.DiskSize.QuadPart > 0) {
            disk_size = static_cast<uint64_t>(geom.DiskSize.QuadPart);
        }
    }
    out_status = PDR_OK;
    return std::unique_ptr<PhysicalDeviceReader>(
        new PhysicalDeviceReader(device_path_utf8, disk_size, sector_size, max_retries, reinterpret_cast<void*>(h))
    );
#else
    if (device_path_utf8.rfind("/dev/", 0) != 0) {
        out_status = PDR_ERR_INVALID_ARG;
        out_error = "Refusing unexpected POSIX device path; expected /dev/*.";
        return nullptr;
    }
    // CRITICAL SAFETY: Strictly O_RDONLY only.
    int fd = ::open(device_path_utf8.c_str(), O_RDONLY);
    if (fd < 0) {
        int err = errno;
        out_status = errno_to_status(err);
        out_error = std::string("Failed to open device read-only: ") + std::strerror(err);
        return nullptr;
    }
    uint64_t size_bytes = 0;
    uint32_t sector_size = 512;
#if defined(__linux__)
    uint64_t blk_size = 0;
    if (::ioctl(fd, BLKGETSIZE64, &blk_size) == 0) {
        size_bytes = blk_size;
    }
    int ss = 0;
    if (::ioctl(fd, BLKSSZGET, &ss) == 0 && ss >= 512) {
        sector_size = static_cast<uint32_t>(ss);
    }
#endif
    out_status = PDR_OK;
    return std::unique_ptr<PhysicalDeviceReader>(
        new PhysicalDeviceReader(device_path_utf8, size_bytes, sector_size, max_retries,
            reinterpret_cast<void*>(static_cast<intptr_t>(fd)))
    );
#endif
}

ReadResult PhysicalDeviceReader::read_raw_locked(uint64_t aligned_offset, uint8_t* out_buffer, size_t aligned_length) {
#if defined(_WIN32)
    HANDLE h = reinterpret_cast<HANDLE>(os_handle_);
    LARGE_INTEGER pos{};
    pos.QuadPart = static_cast<LONGLONG>(aligned_offset);
    if (!SetFilePointerEx(h, pos, nullptr, FILE_BEGIN)) {
        DWORD err = GetLastError();
        return {win32_err_to_status(err), 0, "SetFilePointerEx failed (error " + std::to_string(err) + ")."};
    }
    DWORD read_now = 0;
    if (!ReadFile(h, out_buffer, static_cast<DWORD>(aligned_length), &read_now, nullptr)) {
        DWORD err = GetLastError();
        return {win32_err_to_status(err), 0, "ReadFile failed (error " + std::to_string(err) + ")."};
    }
    return {PDR_OK, read_now, {}};
#else
    int fd = static_cast<int>(reinterpret_cast<intptr_t>(os_handle_));
    if (aligned_offset > static_cast<uint64_t>(std::numeric_limits<off_t>::max())) {
        return {PDR_ERR_OUT_OF_RANGE, 0, "Offset exceeds off_t limit."};
    }
    size_t total = 0;
    while (total < aligned_length) {
        ssize_t got = ::pread(fd, out_buffer + total, aligned_length - total, static_cast<off_t>(aligned_offset + total));
        if (got < 0) {
            if (errno == EINTR) continue;
            int err = errno;
            return {errno_to_status(err), total, std::string("Device pread failed: ") + std::strerror(err)};
        }
        if (got == 0) break;
        total += static_cast<size_t>(got);
    }
    return {PDR_OK, total, {}};
#endif
}

void PhysicalDeviceReader::close() noexcept {
    std::lock_guard<std::mutex> lock(mutex_);
    if (!closed_) {
        closed_ = true;
#if defined(_WIN32)
        if (os_handle_ != nullptr) {
            CloseHandle(reinterpret_cast<HANDLE>(os_handle_));
            os_handle_ = nullptr;
        }
#else
        int fd = static_cast<int>(reinterpret_cast<intptr_t>(os_handle_));
        if (fd >= 0) {
            ::close(fd);
        }
        os_handle_ = reinterpret_cast<void*>(static_cast<intptr_t>(-1));
#endif
    }
}

} // namespace pdr::storage
