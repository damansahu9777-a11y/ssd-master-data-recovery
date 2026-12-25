cmake_minimum_required(VERSION 3.20)
project(PartitionDataRecoveryNative VERSION 5.0.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

option(PDR_BUILD_TESTS "Build C++20 native unit tests" ON)
option(PDR_ENABLE_SANITIZERS "Enable ASan/UBSan in Debug builds on non-MSVC" OFF)

if(MSVC)
    add_compile_options(/W4 /permissive- /EHsc /utf-8)
    add_compile_definitions(NOMINMAX WIN32_LEAN_AND_MEAN _CRT_SECURE_NO_WARNINGS)
else()
    add_compile_options(-Wall -Wextra -Wpedantic -Wconversion -Wshadow)
    if(PDR_ENABLE_SANITIZERS AND CMAKE_BUILD_TYPE STREQUAL "Debug")
        add_compile_options(-fsanitize=address,undefined -fno-omit-frame-pointer)
        add_link_options(-fsanitize=address,undefined)
    endif()
endif()

# 1. StorageAccess (strictly read-only block I/O, disk enumeration, BitLocker detection, retry policy)
add_library(pdr_storage_access STATIC
    storage_access/block_reader.cpp
    storage_access/image_reader.cpp
    storage_access/disk_enumerator.cpp
)
target_include_directories(pdr_storage_access
    PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/include
        ${CMAKE_CURRENT_SOURCE_DIR}/storage_access
)
if(WIN32)
    target_link_libraries(pdr_storage_access PUBLIC setupapi)
endif()

# 2. FileSystemEngine (overflow-safe math, MBR/EBR/GPT CRC32 + overlap, NTFS/FAT16/FAT32/exFAT/BitLocker boot validators)
add_library(pdr_filesystem_engine STATIC
    filesystem_engine/crc32.cpp
    filesystem_engine/partition_analyzer.cpp
    filesystem_engine/boot_sector_validator.cpp
)
target_include_directories(pdr_filesystem_engine
    PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/include
        ${CMAKE_CURRENT_SOURCE_DIR}/filesystem_engine
)
target_link_libraries(pdr_filesystem_engine PUBLIC pdr_storage_access)

# 3. RecoveryEngine (Stable C ABI shared library: pdr_recovery_engine.dll / libpdr_recovery_engine.so)
add_library(pdr_recovery_engine SHARED
    recovery_engine/sha256.cpp
    recovery_engine/fast_scanner.cpp
    recovery_engine/pdr_c_api.cpp
)
target_compile_definitions(pdr_recovery_engine PRIVATE PDR_ENGINE_EXPORTS)
target_include_directories(pdr_recovery_engine
    PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/include
    PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/recovery_engine
)
target_link_libraries(pdr_recovery_engine
    PRIVATE
        pdr_storage_access
        pdr_filesystem_engine
)
set_target_properties(pdr_recovery_engine PROPERTIES
    OUTPUT_NAME "pdr_recovery_engine"
    C_VISIBILITY_PRESET hidden
    CXX_VISIBILITY_PRESET hidden
    VISIBILITY_INLINES_HIDDEN ON
    VERSION ${PROJECT_VERSION}
    SOVERSION 1
)

if(MINGW)
    target_link_options(pdr_recovery_engine PRIVATE -static-libgcc -static-libstdc++)
endif()

if(PDR_BUILD_TESTS)
    enable_testing()
    add_executable(pdr_native_tests
        tests/native_tests.cpp
    )
    target_link_libraries(pdr_native_tests
        PRIVATE
            pdr_recovery_engine
            pdr_storage_access
            pdr_filesystem_engine
    )
    target_include_directories(pdr_native_tests
        PRIVATE
            ${CMAKE_CURRENT_SOURCE_DIR}/include
            ${CMAKE_CURRENT_SOURCE_DIR}/recovery_engine
    )
    add_test(NAME pdr_native_tests COMMAND pdr_native_tests)
endif()
