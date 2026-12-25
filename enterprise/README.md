# Partition Data Recovery — Enterprise Edition (`v5.0.0-m1`)

Enterprise Windows Desktop x64 architecture built with **C# WPF (.NET 10 LTS)**, **C++20**, **SQLite**, and a **Stable C ABI**.

> The legacy Python 3 / PySide6 `v3.1.0` application at the repository root remains untouched and preserved.

## Solution Structure (11 Projects + C++20 Native Targets)

- **Native C++20 (`native/`):**
  - `pdr_storage_access` (`storage_access/`) — Strictly read-only `ReadOnlyBlockReader`, `RawImageReader` (retry + bad-sector bisection), `PhysicalDeviceReader` (`GENERIC_READ` / `O_RDONLY`), Win32 `SetupDi` + `IOCTL_*` & Linux `sysfs` enumeration, fail-closed multi-extent same-disk safety guard.
  - `pdr_filesystem_engine` (`filesystem_engine/`) — IEEE CRC32, overflow-safe boot sector validators (**NTFS**, **FAT16**, **FAT32**, **exFAT**, **BitLocker `-FVE-FS-`** detection), MBR/EBR + Primary/Backup GPT analyzer with overlap & usable-LBA bounds checking.
  - `pdr_recovery_engine` (`recovery_engine/`, `include/pdr_c_api.h`) — Exception-safe **Stable C ABI** shared library (`pdr_recovery_engine.dll` / `libpdr_recovery_engine.so`), standalone FIPS 180-4 SHA-256, zero/TRIM block counter, thread-safe multi-signature scanner.
- **.NET 10 Projects (`src/` & `tests/`):**
  1. `SharedModels` — Immutable DTOs, enums, `Result<T>`, `AppVersionInfo`, safety rules.
  2. `Logging` — Thread-safe rotating JSON-Lines file logger + ring buffer + `ILoggerProvider`.
  3. `Database` — Thread-safe SQLite store (WAL, foreign keys) + versioned transactional migrations (`schema_migrations` v1–v2).
  4. `RecoveryEngine` — `NativeLibrary` resolver, ABI version handshake, `SafeHandle` lifetime wrappers, P/Invoke bindings.
  5. `StorageAccess` — Managed read-only storage & disk enumeration wrapper.
  6. `FileSystemEngine` — Managed partition analysis & boot-sector probing wrapper.
  7. `RecoveryServices` — Fail-closed `SafetyGuardService`, offline ECDSA P-256 `EcdsaLicenseService`, `DashboardService`, `PartitionInspectionService`.
  8. `ApplicationCore` — DI bootstrap (`AddPartitionDataRecovery`), atomic JSON config with corrupt-file backup, `GlobalExceptionHandler`, `ShutdownCoordinator`, `CrashRecoveryService`, `DiagnosticsService`.
  9. `DesktopApp` (`net10.0-windows`, WPF `win-x64`) — Dark Navy/Blue + Light Mode ResourceDictionaries, `requireAdministrator` manifest, 15-item sidebar MVVM shell wired to real M1 services.
  10. `UnitTests` (`xunit`) — Core foundation unit tests.
  11. `IntegrationTests` (`xunit`) — Real C++20 C ABI P/Invoke, MBR/NTFS/BitLocker/overlap analysis, SQLite persistence, and disk enumeration integration tests.

## Build & Test Commands

### Linux / Cross-Platform (C++20 + 10 Non-WPF .NET 10 Projects)
```bash
cmake -S native -B native/build-release -DCMAKE_BUILD_TYPE=Release -DPDR_BUILD_TESTS=ON
cmake --build native/build-release -j
ctest --test-dir native/build-release --output-on-failure

dotnet restore PartitionDataRecovery.Core.slnf
dotnet build PartitionDataRecovery.Core.slnf -c Release --no-restore
dotnet test PartitionDataRecovery.Core.slnf -c Release --no-build
```

### Windows x64 (Full 11 Projects Including WPF `DesktopApp`)
See `../.github/workflows/build-enterprise-windows.yml`, or run locally with VS 2022/2026 C++ Build Tools, CMake, and .NET 10 SDK:
```powershell
cmake -S native -B native/build -A x64 -DCMAKE_BUILD_TYPE=Release
cmake --build native/build --config Release
ctest --test-dir native/build -C Release --output-on-failure

dotnet build PartitionDataRecovery.sln -c Release
dotnet test PartitionDataRecovery.sln -c Release --no-build
dotnet publish src/DesktopApp/DesktopApp.csproj -c Release -r win-x64 --self-contained false
```

## Milestone 1 Verification Status
- **Completed & Verified on Linux VM:** C++20 Debug+ASan/UBSan + Release (`pdr_native_tests`: passed), `.NET 10` Debug + Release builds across all 10 non-WPF projects (0 errors), `UnitTests` (`6/6 passed`), `IntegrationTests` (`3/3 passed`).
- **Pending Verification on Windows:** WPF `DesktopApp` (`net10.0-windows`) compilation/UI launch, live Win32 `SetupDi`/`CreateFileW`/`IOCTL_*` hardware enumeration, multi-extent `IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS` testing.
- **Pending Future Milestones:** Full NTFS/FAT16/FAT32/exFAT file & directory parsers (M4), 4-mode Scan Engine with pause/resume/checkpoints (M5), Isolated Preview & Atomic Verified Recovery Center + Disk Imaging Error Map (M6), PDF/CSV/HTML/JSON reports & Performance Monitor (M7), Full 15-page WPF Views (M8), Installer/Uninstaller & User Manual (M9).
