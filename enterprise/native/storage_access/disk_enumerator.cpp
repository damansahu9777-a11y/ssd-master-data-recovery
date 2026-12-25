#include "disk_enumerator.hpp"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <map>
#include <sstream>

#if defined(_WIN32)
  #include <windows.h>
  #include <setupapi.h>
  #include <winioctl.h>
#else
  #include <sys/stat.h>
  #include <sys/sysmacros.h>
#endif

namespace pdr::storage {

namespace {

void copy_str(char* dst, size_t cap, const std::string& src) {
    if (!dst || cap == 0) return;
    size_t n = std::min(cap - 1, src.size());
    std::memcpy(dst, src.data(), n);
    dst[n] = '\0';
}

std::string trim(std::string s) {
    while (!s.empty() && std::isspace(static_cast<unsigned char>(s.front()))) s.erase(s.begin());
    while (!s.empty() && std::isspace(static_cast<unsigned char>(s.back()))) s.pop_back();
    return s;
}

#if defined(_WIN32)
std::string to_lower(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) {
        return static_cast<char>(std::tolower(c));
    });
    return s;
}

std::wstring utf8_to_wide(const std::string& s) {
    if (s.empty()) return {};
    int needed = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), static_cast<int>(s.size()), nullptr, 0);
    if (needed <= 0) return {};
    std::wstring w(static_cast<size_t>(needed), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.c_str(), static_cast<int>(s.size()), w.data(), needed);
    return w;
}

std::string wide_to_utf8(const std::wstring& w) {
    if (w.empty()) return {};
    int needed = WideCharToMultiByte(CP_UTF8, 0, w.c_str(), static_cast<int>(w.size()), nullptr, 0, nullptr, nullptr);
    if (needed <= 0) return {};
    std::string s(static_cast<size_t>(needed), '\0');
    WideCharToMultiByte(CP_UTF8, 0, w.c_str(), static_cast<int>(w.size()), s.data(), needed, nullptr, nullptr);
    return s;
}

std::string bus_type_name(STORAGE_BUS_TYPE bus) {
    switch (bus) {
        case BusTypeScsi: return "SCSI";
        case BusTypeAtapi: return "ATAPI";
        case BusTypeAta: return "ATA";
        case BusType1394: return "IEEE 1394";
        case BusTypeUsb: return "USB";
        case BusTypeRAID: return "RAID";
        case BusTypeiScsi: return "iSCSI";
        case BusTypeSas: return "SAS";
        case BusTypeSata: return "SATA";
        case BusTypeSd: return "SD";
        case BusTypeMmc: return "MMC";
        case BusTypeVirtual:
        case BusTypeFileBackedVirtual: return "Virtual";
        case BusTypeNvme: return "NVMe";
        default: return "Unknown";
    }
}

std::vector<DWORD> get_volume_disk_numbers(const std::wstring& volume_path) {
    std::vector<DWORD> disks;
    HANDLE h = CreateFileW(
        volume_path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
        nullptr, OPEN_EXISTING, 0, nullptr
    );
    if (h == INVALID_HANDLE_VALUE) {
        return disks;
    }
    DWORD buf_size = 1024;
    for (int attempt = 0; attempt < 6; ++attempt) {
        std::vector<uint8_t> buf(buf_size, 0);
        DWORD returned = 0;
        if (DeviceIoControl(h, IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS, nullptr, 0,
                            buf.data(), buf_size, &returned, nullptr)) {
            const auto* extents = reinterpret_cast<const VOLUME_DISK_EXTENTS*>(buf.data());
            for (DWORD i = 0; i < extents->NumberOfDiskExtents; ++i) {
                disks.push_back(extents->Extents[i].DiskNumber);
            }
            break;
        }
        if (GetLastError() == ERROR_MORE_DATA) {
            buf_size *= 2;
            continue;
        }
        break;
    }
    CloseHandle(h);
    return disks;
}

std::map<DWORD, std::vector<std::string>> build_drive_letter_map() {
    std::map<DWORD, std::vector<std::string>> map;
    DWORD mask = GetLogicalDrives();
    for (int i = 0; i < 26; ++i) {
        if ((mask & (1u << i)) == 0) continue;
        wchar_t letter = static_cast<wchar_t>(L'A' + i);
        std::wstring vol = L"\\\\.\\";
        vol.push_back(letter);
        vol.push_back(L':');
        std::string mount;
        mount.push_back(static_cast<char>('A' + i));
        mount += ":\\";
        for (DWORD disk_num : get_volume_disk_numbers(vol)) {
            map[disk_num].push_back(mount);
        }
    }
    return map;
}
#else
std::string read_small_file(const std::filesystem::path& p) {
    std::ifstream ifs(p);
    if (!ifs) return {};
    std::string line;
    std::getline(ifs, line);
    return trim(line);
}

std::map<std::string, std::vector<std::string>> read_linux_mounts() {
    std::map<std::string, std::vector<std::string>> result;
    std::ifstream ifs("/proc/mounts");
    std::string dev, mp;
    while (ifs >> dev >> mp) {
        std::string rest;
        std::getline(ifs, rest);
        if (dev.rfind("/dev/", 0) != 0) continue;
        std::string base = dev.substr(5);
        // Map partition back to whole disk via sysfs if present
        std::error_code ec;
        auto sys_entry = std::filesystem::path("/sys/class/block") / base;
        if (std::filesystem::exists(sys_entry / "partition", ec)) {
            auto real = std::filesystem::canonical(sys_entry, ec);
            if (!ec) {
                std::string disk_name = real.parent_path().filename().string();
                result["/dev/" + disk_name].push_back(mp);
                continue;
            }
        }
        result[dev].push_back(mp);
    }
    return result;
}
#endif

} // namespace

std::vector<pdr_disk_info_t> enumerate_physical_disks(pdr_status_t& out_status, std::string& out_error) {
    std::vector<pdr_disk_info_t> result;
    out_status = PDR_OK;
    out_error.clear();

#if defined(_WIN32)
    auto mount_map = build_drive_letter_map();
    HDEVINFO hdev = SetupDiGetClassDevsW(
        &GUID_DEVINTERFACE_DISK, nullptr, nullptr, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    );
    if (hdev == INVALID_HANDLE_VALUE) {
        out_status = PDR_ERR_IO_ERROR;
        out_error = "SetupDiGetClassDevsW failed (Win32 error " + std::to_string(GetLastError()) + ").";
        return result;
    }

    SP_DEVICE_INTERFACE_DATA if_data{};
    if_data.cbSize = sizeof(if_data);

    for (DWORD idx = 0; SetupDiEnumDeviceInterfaces(hdev, nullptr, &GUID_DEVINTERFACE_DISK, idx, &if_data); ++idx) {
        DWORD needed = 0;
        SetupDiGetDeviceInterfaceDetailW(hdev, &if_data, nullptr, 0, &needed, nullptr);
        if (needed == 0) continue;

        std::vector<uint8_t> detail_buf(needed, 0);
        auto* detail = reinterpret_cast<SP_DEVICE_INTERFACE_DETAIL_DATA_W*>(detail_buf.data());
        detail->cbSize = sizeof(SP_DEVICE_INTERFACE_DETAIL_DATA_W);
        if (!SetupDiGetDeviceInterfaceDetailW(hdev, &if_data, detail, needed, nullptr, nullptr)) {
            continue;
        }

        // Open interface strictly read-only to query disk number, geometry, layout, and descriptors.
        HANDLE h = CreateFileW(
            detail->DevicePath, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
            nullptr, OPEN_EXISTING, 0, nullptr
        );
        pdr_disk_info_t info{};
        info.trim_supported = -1;
        info.logical_sector_size = 512;
        info.physical_sector_size = 512;

        if (h == INVALID_HANDLE_VALUE) {
            DWORD err = GetLastError();
            info.is_accessible = 0;
            copy_str(info.device_id, sizeof(info.device_id), wide_to_utf8(detail->DevicePath));
            copy_str(info.model, sizeof(info.model), "Inaccessible Storage Device");
            copy_str(info.availability_note, sizeof(info.availability_note),
                     err == ERROR_ACCESS_DENIED ? "Access Denied (Run as Administrator)" : "Open failed: " + std::to_string(err));
            result.push_back(info);
            continue;
        }

        info.is_accessible = 1;
        DWORD returned = 0;
        STORAGE_DEVICE_NUMBER sdn{};
        DWORD disk_num = idx;
        if (DeviceIoControl(h, IOCTL_STORAGE_GET_DEVICE_NUMBER, nullptr, 0, &sdn, sizeof(sdn), &returned, nullptr)) {
            disk_num = sdn.DeviceNumber;
        }
        copy_str(info.device_id, sizeof(info.device_id), "\\\\.\\PhysicalDrive" + std::to_string(disk_num));

        // Length info
        GET_LENGTH_INFORMATION len_info{};
        if (DeviceIoControl(h, IOCTL_DISK_GET_LENGTH_INFO, nullptr, 0, &len_info, sizeof(len_info), &returned, nullptr)) {
            if (len_info.Length.QuadPart > 0) {
                info.size_bytes = static_cast<uint64_t>(len_info.Length.QuadPart);
            }
        }

        // Alignment descriptor (logical + physical sector sizes)
        STORAGE_PROPERTY_QUERY align_q{};
        align_q.PropertyId = StorageAccessAlignmentProperty;
        align_q.QueryType = PropertyStandardQuery;
        STORAGE_ACCESS_ALIGNMENT_DESCRIPTOR align_d{};
        if (DeviceIoControl(h, IOCTL_STORAGE_QUERY_PROPERTY, &align_q, sizeof(align_q),
                            &align_d, sizeof(align_d), &returned, nullptr)) {
            if (align_d.BytesPerLogicalSector >= 512) info.logical_sector_size = align_d.BytesPerLogicalSector;
            if (align_d.BytesPerPhysicalSector >= info.logical_sector_size) info.physical_sector_size = align_d.BytesPerPhysicalSector;
        }

        // Device descriptor (vendor/product/serial/bus)
        STORAGE_PROPERTY_QUERY dev_q{};
        dev_q.PropertyId = StorageDeviceProperty;
        dev_q.QueryType = PropertyStandardQuery;
        std::vector<uint8_t> desc_buf(4096, 0);
        if (DeviceIoControl(h, IOCTL_STORAGE_QUERY_PROPERTY, &dev_q, sizeof(dev_q),
                            desc_buf.data(), static_cast<DWORD>(desc_buf.size()), &returned, nullptr) &&
            returned >= sizeof(STORAGE_DEVICE_DESCRIPTOR)) {
            const auto* dd = reinterpret_cast<const STORAGE_DEVICE_DESCRIPTOR*>(desc_buf.data());
            auto get_cstr = [&](DWORD off) -> std::string {
                if (off == 0 || off >= returned) return {};
                const char* base = reinterpret_cast<const char*>(desc_buf.data() + off);
                size_t max_len = returned - off;
                return trim(std::string(base, strnlen(base, max_len)));
            };
            std::string vendor = get_cstr(dd->VendorIdOffset);
            std::string product = get_cstr(dd->ProductIdOffset);
            std::string model = trim(vendor + (vendor.empty() || product.empty() ? "" : " ") + product);
            copy_str(info.model, sizeof(info.model), model.empty() ? ("PhysicalDrive" + std::to_string(disk_num)) : model);
            copy_str(info.serial, sizeof(info.serial), get_cstr(dd->SerialNumberOffset));
            std::string bus = bus_type_name(dd->BusType);
            copy_str(info.bus_type, sizeof(info.bus_type), bus);
            info.is_removable = dd->RemovableMedia || dd->BusType == BusTypeUsb ? 1 : 0;
            if (dd->BusType == BusTypeNvme) info.media_type = PDR_MEDIA_NVME;
            else if (dd->BusType == BusTypeUsb) info.media_type = PDR_MEDIA_USB;
        }

        // Seek penalty query (SSD vs HDD)
        STORAGE_PROPERTY_QUERY sp_q{};
        sp_q.PropertyId = StorageDeviceSeekPenaltyProperty;
        sp_q.QueryType = PropertyStandardQuery;
        DEVICE_SEEK_PENALTY_DESCRIPTOR sp_d{};
        if (DeviceIoControl(h, IOCTL_STORAGE_QUERY_PROPERTY, &sp_q, sizeof(sp_q),
                            &sp_d, sizeof(sp_d), &returned, nullptr) && info.media_type == PDR_MEDIA_UNKNOWN) {
            info.media_type = sp_d.IncursSeekPenalty ? PDR_MEDIA_HDD : PDR_MEDIA_SSD;
        }

        // TRIM descriptor
        STORAGE_PROPERTY_QUERY trim_q{};
        trim_q.PropertyId = StorageDeviceTrimProperty;
        trim_q.QueryType = PropertyStandardQuery;
        DEVICE_TRIM_DESCRIPTOR trim_d{};
        if (DeviceIoControl(h, IOCTL_STORAGE_QUERY_PROPERTY, &trim_q, sizeof(trim_q),
                            &trim_d, sizeof(trim_d), &returned, nullptr)) {
            info.trim_supported = trim_d.TrimEnabled ? 1 : 0;
        }

        // Partition layout scheme (GPT / MBR / RAW)
        std::vector<uint8_t> layout_buf(4096, 0);
        if (DeviceIoControl(h, IOCTL_DISK_GET_DRIVE_LAYOUT_EX, nullptr, 0,
                            layout_buf.data(), static_cast<DWORD>(layout_buf.size()), &returned, nullptr)) {
            const auto* layout = reinterpret_cast<const DRIVE_LAYOUT_INFORMATION_EX*>(layout_buf.data());
            if (layout->PartitionStyle == PARTITION_STYLE_GPT) copy_str(info.partition_scheme, sizeof(info.partition_scheme), "GPT");
            else if (layout->PartitionStyle == PARTITION_STYLE_MBR) copy_str(info.partition_scheme, sizeof(info.partition_scheme), "MBR");
            else copy_str(info.partition_scheme, sizeof(info.partition_scheme), "RAW");
        } else {
            copy_str(info.partition_scheme, sizeof(info.partition_scheme), "Unknown");
        }

        // Mount points & system disk flag
        auto it = mount_map.find(disk_num);
        if (it != mount_map.end()) {
            std::string joined;
            for (const auto& mp : it->second) {
                if (!joined.empty()) joined += ", ";
                joined += mp;
                if (to_lower(mp).rfind("c:", 0) == 0) info.is_system = 1;
            }
            copy_str(info.mount_points, sizeof(info.mount_points), joined);
        }

        copy_str(info.availability_note, sizeof(info.availability_note),
                 info.media_type == PDR_MEDIA_USB
                     ? "USB bridge detected (some enclosures mask SMART/TRIM)."
                     : "Ready (Read-Only)");
        CloseHandle(h);
        result.push_back(info);
    }

    SetupDiDestroyDeviceInfoList(hdev);
#else
    auto mounts = read_linux_mounts();
    std::error_code ec;
    const std::filesystem::path sys_block("/sys/block");
    if (!std::filesystem::exists(sys_block, ec)) {
        return result;
    }

    for (const auto& entry : std::filesystem::directory_iterator(sys_block, ec)) {
        const std::string name = entry.path().filename().string();
        if (name.rfind("loop", 0) == 0 || name.rfind("ram", 0) == 0 || name.rfind("dm-", 0) == 0) {
            continue;
        }
        std::string sectors_str = read_small_file(entry.path() / "size");
        if (sectors_str.empty()) continue;
        uint64_t sectors_512 = 0;
        try {
            sectors_512 = std::stoull(sectors_str);
        } catch (...) {
            continue;
        }
        if (sectors_512 == 0) continue;

        pdr_disk_info_t info{};
        std::string dev_path = "/dev/" + name;
        copy_str(info.device_id, sizeof(info.device_id), dev_path);
        info.size_bytes = sectors_512 * 512ULL;

        std::string model = read_small_file(entry.path() / "device/model");
        if (model.empty()) model = name;
        copy_str(info.model, sizeof(info.model), model);
        copy_str(info.serial, sizeof(info.serial), read_small_file(entry.path() / "device/serial"));

        std::string log_sec = read_small_file(entry.path() / "queue/logical_block_size");
        std::string phys_sec = read_small_file(entry.path() / "queue/physical_block_size");
        info.logical_sector_size = !log_sec.empty() ? static_cast<uint32_t>(std::stoul(log_sec)) : 512u;
        info.physical_sector_size = !phys_sec.empty() ? static_cast<uint32_t>(std::stoul(phys_sec)) : info.logical_sector_size;

        std::string rm = read_small_file(entry.path() / "removable");
        info.is_removable = (rm == "1") ? 1 : 0;

        std::string rota = read_small_file(entry.path() / "queue/rotational");
        if (name.rfind("nvme", 0) == 0) {
            info.media_type = PDR_MEDIA_NVME;
            copy_str(info.bus_type, sizeof(info.bus_type), "NVMe");
        } else if (rota == "1") {
            info.media_type = PDR_MEDIA_HDD;
            copy_str(info.bus_type, sizeof(info.bus_type), "SATA/SCSI");
        } else {
            info.media_type = PDR_MEDIA_SSD;
            copy_str(info.bus_type, sizeof(info.bus_type), "SATA/Virtual");
        }

        std::string disc_max = read_small_file(entry.path() / "queue/discard_max_bytes");
        info.trim_supported = (!disc_max.empty() && disc_max != "0") ? 1 : 0;

        auto mit = mounts.find(dev_path);
        if (mit != mounts.end()) {
            std::string joined;
            for (const auto& mp : mit->second) {
                if (!joined.empty()) joined += ", ";
                joined += mp;
                if (mp == "/") info.is_system = 1;
            }
            copy_str(info.mount_points, sizeof(info.mount_points), joined);
        }

        copy_str(info.partition_scheme, sizeof(info.partition_scheme), "Unknown");
        std::error_code aec;
        if (std::ifstream probe(dev_path, std::ios::binary); probe.good()) {
            info.is_accessible = 1;
            copy_str(info.availability_note, sizeof(info.availability_note), "Ready (Read-Only)");
        } else {
            info.is_accessible = 0;
            copy_str(info.availability_note, sizeof(info.availability_note), "Permission denied or inaccessible without root privileges");
        }
        (void)aec;
        result.push_back(info);
    }
#endif

    return result;
}

pdr_status_t check_same_physical_disk(
    const std::string& source_device_id,
    const std::string& destination_path,
    bool& out_is_same_or_unsafe,
    std::string& out_detail
) {
    out_is_same_or_unsafe = true; // Fail-closed default!
    if (source_device_id.empty() || destination_path.empty()) {
        out_detail = "Source device or destination path is empty.";
        return PDR_ERR_INVALID_ARG;
    }

    std::error_code ec;
    auto dest_abs = std::filesystem::weakly_canonical(std::filesystem::path(destination_path), ec);
    if (ec) {
        dest_abs = std::filesystem::path(destination_path);
    }

    // If source is a regular file (disk image), only reject writing onto the image file itself.
    std::error_code src_ec;
    if (std::filesystem::is_regular_file(std::filesystem::path(source_device_id), src_ec)) {
        auto src_abs = std::filesystem::weakly_canonical(std::filesystem::path(source_device_id), src_ec);
        if (dest_abs == src_abs) {
            out_is_same_or_unsafe = true;
            out_detail = "SAFETY BLOCK: Destination cannot be the source disk image file itself.";
            return PDR_OK;
        }
        out_is_same_or_unsafe = false;
        out_detail = "Verified: destination is separate from source disk image.";
        return PDR_OK;
    }

#if defined(_WIN32)
    std::wstring wdest = utf8_to_wide(dest_abs.string());
    if (wdest.size() < 2 || wdest[1] != L':') {
        out_is_same_or_unsafe = true;
        out_detail = "SAFETY BLOCK: Could not determine Windows volume letter for destination path.";
        return PDR_OK;
    }
    std::wstring vol = L"\\\\.\\" + wdest.substr(0, 2);
    auto dest_disks = get_volume_disk_numbers(vol);
    if (dest_disks.empty()) {
        out_is_same_or_unsafe = true;
        out_detail = "SAFETY BLOCK: Unable to resolve physical disk extents for destination volume (fail-closed).";
        return PDR_OK;
    }
    std::string src_low = to_lower(source_device_id);
    for (DWORD dn : dest_disks) {
        std::string cand = "\\\\.\\physicaldrive" + std::to_string(dn);
        if (src_low == cand) {
            out_is_same_or_unsafe = true;
            out_detail = "SAFETY BLOCK: Destination resides on the SAME physical disk (" + cand + ") as source media.";
            return PDR_OK;
        }
    }
    out_is_same_or_unsafe = false;
    out_detail = "Verified: destination physical disk extent(s) are separate from " + source_device_id + ".";
    return PDR_OK;
#else
    auto probe = dest_abs;
    while (!std::filesystem::exists(probe, ec) && probe.has_parent_path() && probe != probe.parent_path()) {
        probe = probe.parent_path();
    }
    struct stat st{};
    if (::stat(probe.c_str(), &st) != 0) {
        out_is_same_or_unsafe = true;
        out_detail = "SAFETY BLOCK: Could not stat destination path to confirm physical device (fail-closed).";
        return PDR_OK;
    }
    unsigned int maj = major(st.st_dev);
    unsigned int min = minor(st.st_dev);
    auto sys_dev = std::filesystem::path("/sys/dev/block") / (std::to_string(maj) + ":" + std::to_string(min));
    auto real_sys = std::filesystem::canonical(sys_dev, ec);
    if (ec) {
        out_is_same_or_unsafe = true;
        out_detail = "SAFETY BLOCK: Unable to map destination filesystem to a physical block device (fail-closed).";
        return PDR_OK;
    }
    std::string dest_disk = "/dev/" + real_sys.parent_path().filename().string();
    std::string dest_part = "/dev/" + real_sys.filename().string();
    if (dest_disk == source_device_id || dest_part == source_device_id) {
        out_is_same_or_unsafe = true;
        out_detail = "SAFETY BLOCK: Destination resides on the SAME physical device (" + source_device_id + ").";
        return PDR_OK;
    }
    out_is_same_or_unsafe = false;
    out_detail = "Verified: destination (" + dest_disk + ") is separate from source (" + source_device_id + ").";
    return PDR_OK;
#endif
}

} // namespace pdr::storage
