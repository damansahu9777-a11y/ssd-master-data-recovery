using System.Runtime.InteropServices;
using PartitionDataRecovery.RecoveryEngine;
using PartitionDataRecovery.SharedModels;
using PartitionDataRecovery.StorageAccess;

namespace PartitionDataRecovery.FileSystemEngine;

public sealed record PartitionAnalysisReport(
    PartitionScheme Scheme,
    IReadOnlyList<PartitionInfoDto> Partitions);

public interface IFileSystemEngineService
{
    Result<PartitionAnalysisReport> AnalyzePartitions(IReadOnlyBlockReader reader);
    Result<BootInfoDto> ProbeBootSector(byte[] sectorData, ulong sectorOffset, ulong diskSize, bool isBackup = false);
}

public sealed class NativeFileSystemEngineService : IFileSystemEngineService
{
    private readonly INativeEngineHost _host;

    public NativeFileSystemEngineService(INativeEngineHost host)
    {
        _host = host;
    }

    public Result<PartitionAnalysisReport> AnalyzePartitions(IReadOnlyBlockReader reader)
    {
        if (!_host.IsAvailable)
            return Result<PartitionAnalysisReport>.Fail("NATIVE_UNAVAILABLE", _host.LoadError ?? "Native engine unavailable.");

        int st = NativeMethods.pdr_analyze_partitions(
            reader.NativeHandle.DangerousGetHandle(), out int schemeRaw, out nint ptr, out nuint count);
        if ((NativeStatus)st != NativeStatus.Ok)
        {
            return Result<PartitionAnalysisReport>.Fail(((NativeStatus)st).ToString(), _host.GetLastErrorMessage());
        }
        try
        {
            var list = new List<PartitionInfoDto>((int)count);
            int stride = Marshal.SizeOf<NativeMethods.PdrPartitionInfo>();
            for (int i = 0; i < (int)count; i++)
            {
                var raw = Marshal.PtrToStructure<NativeMethods.PdrPartitionInfo>(ptr + i * stride);
                list.Add(new PartitionInfoDto(
                    Index: raw.Index,
                    SectorSize: raw.SectorSize,
                    StartLba: raw.StartLba,
                    EndLba: raw.EndLba,
                    SizeBytes: raw.SizeBytes,
                    Scheme: Enum.IsDefined(typeof(PartitionScheme), raw.Scheme) ? (PartitionScheme)raw.Scheme : PartitionScheme.Unknown,
                    Filesystem: Enum.IsDefined(typeof(FilesystemType), raw.Filesystem) ? (FilesystemType)raw.Filesystem : FilesystemType.Unknown,
                    Confidence: raw.Confidence,
                    IsBootable: raw.IsBootable != 0,
                    IsLogical: raw.IsLogical != 0,
                    IsLostCandidate: raw.IsLostCandidate != 0,
                    OverlapsAnother: raw.OverlapsAnother != 0,
                    IsEncrypted: raw.IsEncrypted != 0,
                    Label: NativeMethods.DecodeFixedUtf8(raw.Label),
                    TypeName: NativeMethods.DecodeFixedUtf8(raw.TypeName),
                    Guid: NativeMethods.DecodeFixedUtf8(raw.Guid),
                    Status: NativeMethods.DecodeFixedUtf8(raw.Status),
                    Evidence: NativeMethods.DecodeFixedUtf8(raw.Evidence),
                    Limitations: NativeMethods.DecodeFixedUtf8(raw.Limitations)));
            }
            var scheme = Enum.IsDefined(typeof(PartitionScheme), schemeRaw)
                ? (PartitionScheme)schemeRaw
                : PartitionScheme.Unknown;
            return Result<PartitionAnalysisReport>.Ok(new PartitionAnalysisReport(scheme, list));
        }
        finally
        {
            if (ptr != nint.Zero) NativeMethods.pdr_free_partition_list(ptr);
        }
    }

    public Result<BootInfoDto> ProbeBootSector(byte[] sectorData, ulong sectorOffset, ulong diskSize, bool isBackup = false)
    {
        if (!_host.IsAvailable)
            return Result<BootInfoDto>.Fail("NATIVE_UNAVAILABLE", _host.LoadError ?? "Native engine unavailable.");

        int st = NativeMethods.pdr_probe_boot_sector(
            sectorData, (nuint)sectorData.Length, sectorOffset, diskSize, isBackup ? 1 : 0, out var raw);
        if ((NativeStatus)st != NativeStatus.Ok)
        {
            return Result<BootInfoDto>.Fail(((NativeStatus)st).ToString(), "No valid NTFS, FAT16, FAT32, exFAT, or BitLocker signature recognized.");
        }
        bool? csum = raw.ChecksumValid < 0 ? null : raw.ChecksumValid != 0;
        return Result<BootInfoDto>.Ok(new BootInfoDto(
            Filesystem: Enum.IsDefined(typeof(FilesystemType), raw.Filesystem) ? (FilesystemType)raw.Filesystem : FilesystemType.Unknown,
            IsBackup: raw.IsBackup != 0,
            Confidence: raw.Confidence,
            ChecksumValid: csum,
            StartOffset: raw.StartOffset,
            SizeBytes: raw.SizeBytes,
            SectorSize: raw.SectorSize,
            ClusterSize: raw.ClusterSize,
            MftOffset: raw.MftOffset,
            Label: NativeMethods.DecodeFixedUtf8(raw.Label),
            Evidence: NativeMethods.DecodeFixedUtf8(raw.Evidence)));
    }
}
