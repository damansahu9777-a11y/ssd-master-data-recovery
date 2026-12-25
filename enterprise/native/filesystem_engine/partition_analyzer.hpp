#pragma once

#include <string>
#include <vector>

#include "block_reader.hpp"
#include "pdr_c_api.h"

namespace pdr::fs {

struct PartitionAnalysisResult {
    pdr_partition_scheme_t scheme = PDR_SCHEME_UNKNOWN;
    std::vector<pdr_partition_info_t> partitions;
};

/*
 * Strictly read-only MBR / EBR / Primary & Backup GPT partition analyzer with
 * header/entry CRC32 validation, usable-LBA bounds checking, overlap detection,
 * BitLocker signature detection, evidence reporting, and confidence scoring.
 */
PartitionAnalysisResult analyze_partitions(
    pdr::storage::ReadOnlyBlockReader& reader,
    pdr_status_t& out_status,
    std::string& out_error
);

} // namespace pdr::fs
