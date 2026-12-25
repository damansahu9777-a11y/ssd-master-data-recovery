using PartitionDataRecovery.Database;
using PartitionDataRecovery.FileSystemEngine;
using PartitionDataRecovery.SharedModels;
using PartitionDataRecovery.StorageAccess;

namespace PartitionDataRecovery.RecoveryServices;

public interface IDashboardService
{
    Task<DashboardSnapshotDto> GetSnapshotAsync(CancellationToken cancellationToken = default);
}

public sealed class DashboardService : IDashboardService
{
    private readonly IStorageAccessService _storage;
    private readonly IRecoveryDatabase _db;

    public DashboardService(IStorageAccessService storage, IRecoveryDatabase db)
    {
        _storage = storage;
        _db = db;
    }

    public async Task<DashboardSnapshotDto> GetSnapshotAsync(CancellationToken cancellationToken = default)
    {
        var disksRes = await _storage.EnumerateDisksAsync(cancellationToken).ConfigureAwait(false);
        var disks = disksRes.IsSuccess && disksRes.Value is not null ? disksRes.Value : [];

        ulong totalStorage = 0;
        foreach (var d in disks)
        {
            if (ulong.MaxValue - totalStorage >= d.SizeBytes)
                totalStorage += d.SizeBytes;
        }

        return new DashboardSnapshotDto(
            ConnectedDrivesCount: disks.Count,
            TotalStorageBytes: totalStorage,
            DetectedPartitionsCount: _db.CountLatestDetectedPartitions(),
            LostPartitionCandidatesCount: _db.CountLostPartitionCandidates(),
            ActiveScanJobsCount: _db.GetActiveScanJobsCount(),
            RecoveredFilesCount: _db.GetTotalRecoveredFilesCount(),
            RecentActivity: _db.GetRecentAuditLogs(15),
            CapturedAt: DateTimeOffset.UtcNow);
    }
}

public interface IPartitionInspectionService
{
    Task<Result<PartitionAnalysisReport>> InspectImagePartitionsAsync(string imagePath, uint sectorSize = 512, CancellationToken cancellationToken = default);
    Task<Result<PartitionAnalysisReport>> InspectDevicePartitionsAsync(string devicePath, CancellationToken cancellationToken = default);
}

public sealed class PartitionInspectionService : IPartitionInspectionService
{
    private readonly IStorageAccessService _storage;
    private readonly IFileSystemEngineService _fs;
    private readonly IRecoveryDatabase _db;

    public PartitionInspectionService(IStorageAccessService storage, IFileSystemEngineService fs, IRecoveryDatabase db)
    {
        _storage = storage;
        _fs = fs;
        _db = db;
    }

    public Task<Result<PartitionAnalysisReport>> InspectImagePartitionsAsync(string imagePath, uint sectorSize = 512, CancellationToken cancellationToken = default) =>
        Task.Run(() =>
        {
            cancellationToken.ThrowIfCancellationRequested();
            var readerRes = _storage.OpenImageReadOnly(imagePath, sectorSize);
            if (readerRes.IsFailure || readerRes.Value is null)
                return Result<PartitionAnalysisReport>.Fail(readerRes.Error!);

            using var reader = readerRes.Value;
            var res = _fs.AnalyzePartitions(reader);
            if (res.IsSuccess && res.Value is not null)
            {
                long sid = _db.CreateScanSession(reader.SourceId, Path.GetFileName(imagePath), reader.SizeBytes, reader.SectorSize, ScanMode.Quick);
                _db.SavePartitions(sid, res.Value.Partitions);
                _db.UpdateScanSessionCheckpoint(sid, "Completed", 100.0, reader.SizeBytes, reader.SizeBytes,
                    reader.GetBadSectors().Value?.Count ?? 0, 0.0, 0, 0);
                _db.AppendAuditLog("PartitionAnalysis", "AnalyzedImage", "Information",
                    $"Analyzed '{Path.GetFileName(imagePath)}' ({res.Value.Scheme}, {res.Value.Partitions.Count} partition(s)).");
            }
            return res;
        }, cancellationToken);

    public Task<Result<PartitionAnalysisReport>> InspectDevicePartitionsAsync(string devicePath, CancellationToken cancellationToken = default) =>
        Task.Run(() =>
        {
            cancellationToken.ThrowIfCancellationRequested();
            var readerRes = _storage.OpenDeviceReadOnly(devicePath);
            if (readerRes.IsFailure || readerRes.Value is null)
                return Result<PartitionAnalysisReport>.Fail(readerRes.Error!);

            using var reader = readerRes.Value;
            var res = _fs.AnalyzePartitions(reader);
            if (res.IsSuccess && res.Value is not null)
            {
                long sid = _db.CreateScanSession(reader.SourceId, devicePath, reader.SizeBytes, reader.SectorSize, ScanMode.Quick);
                _db.SavePartitions(sid, res.Value.Partitions);
                _db.UpdateScanSessionCheckpoint(sid, "Completed", 100.0, reader.SizeBytes, reader.SizeBytes,
                    reader.GetBadSectors().Value?.Count ?? 0, 0.0, 0, 0);
                _db.AppendAuditLog("PartitionAnalysis", "AnalyzedDevice", "Information",
                    $"Analyzed '{devicePath}' ({res.Value.Scheme}, {res.Value.Partitions.Count} partition(s)).");
            }
            return res;
        }, cancellationToken);
}
