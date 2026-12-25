#pragma once

#include <stddef.h>
#include <stdint.h>

#if defined(_WIN32) || defined(__CYGWIN__)
  #if defined(PDR_ENGINE_EXPORTS)
    #define PDR_API __declspec(dllexport)
  #else
    #define PDR_API __declspec(dllimport)
  #endif
  #define PDR_CALL __cdecl
#else
  #define PDR_API __attribute__((visibility("default")))
  #define PDR_CALL
#endif

#ifdef __cplusplus
extern "C" {
#endif

#define PDR_ABI_VERSION 1u
#define PDR_ENGINE_VERSION_STR "5.0.0-m1"

/* Opaque handles owned by the native engine. */
typedef struct pdr_engine_s* pdr_engine_handle;
typedef struct pdr_reader_s* pdr_reader_handle;

/* Stable C ABI status codes (exceptions never cross the boundary). */
typedef enum pdr_status_t {
    PDR_OK = 0,
    PDR_ERR_INVALID_ARG = 1,
    PDR_ERR_NOT_FOUND = 2,
    PDR_ERR_ACCESS_DENIED = 3,
    PDR_ERR_IO_ERROR = 4,
    PDR_ERR_DEVICE_DISCONNECTED = 5,
    PDR_ERR_UNSUPPORTED = 6,
    PDR_ERR_OUT_OF_RANGE = 7,
    PDR_ERR_OVERFLOW = 8,
    PDR_ERR_CORRUPT_METADATA = 9,
    PDR_ERR_BUFFER_TOO_SMALL = 10,
    PDR_ERR_INTERNAL = 11,
    PDR_ERR_CANCELLED = 12
} pdr_status_t;

typedef enum pdr_fs_type_t {
    PDR_FS_UNKNOWN = 0,
    PDR_FS_NTFS = 1,
    PDR_FS_FAT16 = 2,
    PDR_FS_FAT32 = 3,
    PDR_FS_EXFAT = 4,
    PDR_FS_BITLOCKER = 5
} pdr_fs_type_t;

typedef enum pdr_partition_scheme_t {
    PDR_SCHEME_UNKNOWN = 0,
    PDR_SCHEME_RAW = 1,
    PDR_SCHEME_MBR = 2,
    PDR_SCHEME_GPT = 3,
    PDR_SCHEME_GPT_BACKUP = 4
} pdr_partition_scheme_t;

typedef enum pdr_media_type_t {
    PDR_MEDIA_UNKNOWN = 0,
    PDR_MEDIA_HDD = 1,
    PDR_MEDIA_SSD = 2,
    PDR_MEDIA_NVME = 3,
    PDR_MEDIA_USB = 4,
    PDR_MEDIA_IMAGE = 5
} pdr_media_type_t;

typedef struct pdr_disk_info_t {
    char device_id[260];
    char model[128];
    char serial[128];
    char bus_type[32];
    char partition_scheme[32];
    char mount_points[512];
    char availability_note[256];
    uint64_t size_bytes;
    uint32_t logical_sector_size;
    uint32_t physical_sector_size;
    int32_t media_type;
    int32_t is_removable;
    int32_t is_system;
    int32_t is_accessible;
    int32_t trim_supported; /* -1 = unknown, 0 = no, 1 = yes */
    int32_t reserved;
} pdr_disk_info_t;

typedef struct pdr_bad_sector_t {
    uint64_t offset_bytes;
    uint64_t length_bytes;
    int32_t error_code;
    char message[128];
} pdr_bad_sector_t;

typedef struct pdr_partition_info_t {
    uint32_t index;
    uint32_t sector_size;
    uint64_t start_lba;
    uint64_t end_lba;
    uint64_t size_bytes;
    int32_t scheme;           /* pdr_partition_scheme_t */
    int32_t filesystem;       /* pdr_fs_type_t */
    int32_t confidence;       /* 0..100 */
    int32_t is_bootable;
    int32_t is_logical;
    int32_t is_lost_candidate;
    int32_t overlaps_another;
    int32_t is_encrypted;
    char label[64];
    char type_name[64];
    char guid[48];
    char status[48];
    char evidence[256];
    char limitations[256];
} pdr_partition_info_t;

typedef struct pdr_boot_info_t {
    int32_t filesystem;       /* pdr_fs_type_t */
    int32_t is_backup;
    int32_t confidence;       /* 0..100 */
    int32_t checksum_valid;   /* -1 = n/a, 0 = invalid, 1 = valid */
    uint64_t start_offset;
    uint64_t size_bytes;
    uint32_t sector_size;
    uint32_t cluster_size;
    uint64_t mft_offset;
    char label[64];
    char evidence[128];
} pdr_boot_info_t;

typedef struct pdr_signature_hit_t {
    uint64_t offset;
    int32_t sig_id;
    int32_t reserved;
} pdr_signature_hit_t;

/* Version & diagnostics */
PDR_API uint32_t PDR_CALL pdr_get_abi_version(void);
PDR_API const char* PDR_CALL pdr_get_engine_version(void);
PDR_API const char* PDR_CALL pdr_last_error_message(void);

/* Engine lifecycle */
PDR_API pdr_status_t PDR_CALL pdr_engine_create(pdr_engine_handle* out_engine);
PDR_API void PDR_CALL pdr_engine_destroy(pdr_engine_handle engine);

/* Physical disk enumeration (read-only) */
PDR_API pdr_status_t PDR_CALL pdr_list_disks(
    pdr_engine_handle engine,
    pdr_disk_info_t** out_disks,
    size_t* out_count
);
PDR_API void PDR_CALL pdr_free_disk_list(pdr_disk_info_t* disks);

/* Separate physical destination guard (checks mount/volume extents; 1 = same physical disk or unsafe). */
PDR_API pdr_status_t PDR_CALL pdr_check_same_physical_disk(
    const char* source_device_id,
    const char* destination_path,
    int32_t* out_is_same,
    char* out_detail,
    size_t detail_cap
);

/* Strictly read-only block reader lifecycle */
PDR_API pdr_status_t PDR_CALL pdr_reader_open_image(
    pdr_engine_handle engine,
    const char* image_path_utf8,
    uint32_t sector_size,
    uint32_t max_retries,
    pdr_reader_handle* out_reader
);
PDR_API pdr_status_t PDR_CALL pdr_reader_open_device(
    pdr_engine_handle engine,
    const char* device_path_utf8,
    uint32_t max_retries,
    pdr_reader_handle* out_reader
);
PDR_API void PDR_CALL pdr_reader_close(pdr_reader_handle reader);

PDR_API pdr_status_t PDR_CALL pdr_reader_get_info(
    pdr_reader_handle reader,
    uint64_t* out_size_bytes,
    uint32_t* out_sector_size
);

PDR_API pdr_status_t PDR_CALL pdr_reader_read_at(
    pdr_reader_handle reader,
    uint64_t offset_bytes,
    uint8_t* out_buffer,
    size_t length_bytes,
    int32_t allow_bad_sectors,
    size_t* out_bytes_read
);

PDR_API pdr_status_t PDR_CALL pdr_reader_get_bad_sectors(
    pdr_reader_handle reader,
    pdr_bad_sector_t** out_entries,
    size_t* out_count
);
PDR_API void PDR_CALL pdr_free_bad_sectors(pdr_bad_sector_t* entries);

/* Partition table analysis (MBR / EBR / Primary & Backup GPT + overlap & boundary validation) */
PDR_API pdr_status_t PDR_CALL pdr_analyze_partitions(
    pdr_reader_handle reader,
    int32_t* out_scheme,
    pdr_partition_info_t** out_partitions,
    size_t* out_count
);
PDR_API void PDR_CALL pdr_free_partition_list(pdr_partition_info_t* partitions);

/* Boot sector validator (NTFS, FAT16, FAT32, exFAT, BitLocker) */
PDR_API pdr_status_t PDR_CALL pdr_probe_boot_sector(
    const uint8_t* sector_data,
    size_t sector_len,
    uint64_t sector_offset,
    uint64_t disk_size,
    int32_t is_backup,
    pdr_boot_info_t* out_info
);

/* Fast zero/TRIM block counter & signature scanner */
PDR_API int64_t PDR_CALL pdr_count_zero_blocks(
    const uint8_t* data,
    size_t length,
    size_t block_size
);

PDR_API int64_t PDR_CALL pdr_scan_signatures(
    const uint8_t* data,
    size_t length,
    const uint8_t* const* patterns,
    const size_t* pattern_lens,
    const int32_t* sig_ids,
    size_t num_patterns,
    size_t stride,
    pdr_signature_hit_t* out_hits,
    size_t max_hits
);

/* Standalone FIPS 180-4 SHA-256 */
PDR_API pdr_status_t PDR_CALL pdr_sha256_buffer(
    const uint8_t* data,
    size_t length,
    char out_hex[65]
);

PDR_API pdr_status_t PDR_CALL pdr_sha256_file(
    const char* file_path_utf8,
    char out_hex[65]
);

#ifdef __cplusplus
}
#endif
