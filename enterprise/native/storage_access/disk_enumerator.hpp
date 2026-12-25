#pragma once

#include <string>
#include <vector>

#include "pdr_c_api.h"

namespace pdr::storage {

std::vector<pdr_disk_info_t> enumerate_physical_disks(pdr_status_t& out_status, std::string& out_error);

/*
 * Check whether destination_path resides on the same physical disk as source_device_id.
 * Fail-closed when uncertain for physical drives (returns is_same=1 with explanation).
 */
pdr_status_t check_same_physical_disk(
    const std::string& source_device_id,
    const std::string& destination_path,
    bool& out_is_same_or_unsafe,
    std::string& out_detail
);

} // namespace pdr::storage
