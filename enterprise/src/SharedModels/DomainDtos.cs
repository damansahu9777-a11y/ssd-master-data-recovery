namespace PartitionDataRecovery.SharedModels;

public sealed record DiskInfoDto(
    string DeviceId,
    string Model,
    string Serial,
    string BusType,
    string PartitionScheme,
    IReadOnlyList<string> MountPoints,
    string AvailabilityNote,
    ulong SizeBytes,
    uint LogicalSectorSize,
    uint PhysicalSectorSize,
    MediaType MediaType,
    bool IsRemovable,
    bool IsSystem,
    bool IsAccessible,
    bool? TrimSupported,
    bool IsImage = false);

public sealed record PartitionInfoDto(
    uint Index,
    uint SectorSize,
    ulong StartLba,
    ulong EndLba,
    ulong SizeBytes,
    PartitionScheme Scheme,
    FilesystemType Filesystem,
    int Confidence,
    bool IsBootable,
    bool IsLogical,
    bool IsLostCandidate,
    bool OverlapsAnother,
    bool IsEncrypted,
    string Label,
    string TypeName,
    string Guid,
    string Status,
    string Evidence,
    string Limitations);

public sealed record BootInfoDto(
    FilesystemType Filesystem,
    bool IsBackup,
    int Confidence,
    bool? ChecksumValid,
    ulong StartOffset,
    ulong SizeBytes,
    uint SectorSize,
    uint ClusterSize,
    ulong MftOffset,
    string Label,
    string Evidence);

public sealed record BadSectorDto(
    ulong OffsetBytes,
    ulong LengthBytes,
    int ErrorCode,
    string Message);

public sealed record ScanSessionDto(
    long Id,
    string DeviceId,
    string DeviceModel,
    ulong DiskSizeBytes,
    uint SectorSize,
    ScanMode Mode,
    string Status,
    double ProgressPercent,
    ulong LastScannedOffset,
    ulong TotalBytesScanned,
    long BadSectorsCount,
    double ZeroedRatio,
    long FoundFilesCount,
    long RecoverableFilesCount,
    DateTimeOffset StartedAt,
    DateTimeOffset? FinishedAt,
    string NotesJson);

public sealed record RecoverableFileDto(
    long Id,
    long SessionId,
    string Name,
    string Extension,
    FileCategory Category,
    string OriginalPath,
    ulong SizeBytes,
    RecoveryMethod Method,
    FilesystemType Filesystem,
    string Status,
    int Confidence,
    bool IsDeleted,
    ulong DiskOffset,
    ulong PartitionOffset,
    string ModifiedTime,
    string Notes,
    string Sha256Expected);

public sealed record RecoveryLogEntryDto(
    long Id,
    long SessionId,
    long? FileId,
    string SourceName,
    string DestinationPath,
    RecoveryIntegrityStatus IntegrityStatus,
    ulong BytesExpected,
    ulong BytesWritten,
    string Sha256Actual,
    string Message,
    DateTimeOffset CreatedAt);

public sealed record AuditLogEntryDto(
    long Id,
    DateTimeOffset Timestamp,
    string Category,
    string Action,
    string Severity,
    string Message,
    string MetadataJson);

public sealed record ErrorLogEntryDto(
    long Id,
    DateTimeOffset Timestamp,
    string Source,
    string ErrorCode,
    string Message,
    string StackTrace);

public sealed record ImagingSessionDto(
    long Id,
    string SourceDeviceId,
    string OutputPath,
    ulong TotalBytes,
    ulong BytesCopied,
    uint SectorSize,
    uint MaxRetries,
    string Status,
    string SourceSha256,
    string OutputSha256,
    DateTimeOffset StartedAt,
    DateTimeOffset? FinishedAt);

public sealed record LicenseStateDto(
    LicenseStatus Status,
    string Licensee,
    string Edition,
    string KeyId,
    DateTimeOffset? ExpiresAt,
    string Message);

public sealed record DashboardSnapshotDto(
    int ConnectedDrivesCount,
    ulong TotalStorageBytes,
    int DetectedPartitionsCount,
    int LostPartitionCandidatesCount,
    int ActiveScanJobsCount,
    long RecoveredFilesCount,
    IReadOnlyList<AuditLogEntryDto> RecentActivity,
    DateTimeOffset CapturedAt);

public sealed record DiagnosticsSnapshotDto(
    AppVersionInfo Version,
    string OsDescription,
    string ProcessArchitecture,
    bool NativeEngineAvailable,
    uint? NativeAbiVersion,
    string? NativeEngineVersion,
    string? NativeLibraryPath,
    string DatabasePath,
    int DatabaseSchemaVersion,
    string LogDirectory,
    long WorkingSetBytes,
    DateTimeOffset CapturedAt);
