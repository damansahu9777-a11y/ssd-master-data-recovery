using System.Runtime.InteropServices;
using PartitionDataRecovery.RecoveryEngine;
using PartitionDataRecovery.SharedModels;

namespace PartitionDataRecovery.StorageAccess;

public interface IReadOnlyBlockReader : IDisposable
{
    string SourceId { get; }
    ulong SizeBytes { get; }
    uint SectorSize { get; }
    NativeReaderSafeHandle NativeHandle { get; }
    Result<byte[]> ReadAt(ulong offsetBytes, int lengthBytes, bool allowBadSectors = true);
    Result<IReadOnlyList<BadSectorDto>> GetBadSectors();
}

public interface IStorageAccessService
{
    Task<Result<IReadOnlyList<DiskInfoDto>>> EnumerateDisksAsync(CancellationToken cancellationToken = default);
    Result<IReadOnlyBlockReader> OpenImageReadOnly(string imagePath, uint sectorSize = 512, uint maxRetries = 2);
    Result<IReadOnlyBlockReader> OpenDeviceReadOnly(string devicePath, uint maxRetries = 2);
    Result<bool> IsDestinationOnSamePhysicalDisk(string sourceDeviceId, string destinationPath, out string detail);
}

internal sealed class NativeBlockReader : IReadOnlyBlockReader
{
    private readonly INativeEngineHost _host;
    private readonly NativeReaderSafeHandle _handle;
    private bool _disposed;

    public string SourceId { get; }
    public ulong SizeBytes { get; }
    public uint SectorSize { get; }
    public NativeReaderSafeHandle NativeHandle => _handle;

    public NativeBlockReader(INativeEngineHost host, NativeReaderSafeHandle handle, string sourceId, ulong sizeBytes, uint sectorSize)
    {
        _host = host;
        _handle = handle;
        SourceId = sourceId;
        SizeBytes = sizeBytes;
        SectorSize = sectorSize;
    }

    public Result<byte[]> ReadAt(ulong offsetBytes, int lengthBytes, bool allowBadSectors = true)
    {
        ObjectDisposedException.ThrowIf(_disposed, this);
        if (lengthBytes < 0) return Result<byte[]>.Fail("INVALID_ARG", "lengthBytes cannot be negative.");
        if (lengthBytes == 0) return Result<byte[]>.Ok([]);

        byte[] buf = new byte[lengthBytes];
        int st = NativeMethods.pdr_reader_read_at(
            _handle.DangerousGetHandle(), offsetBytes, buf, (nuint)lengthBytes,
            allowBadSectors ? 1 : 0, out nuint read);

        if ((NativeStatus)st != NativeStatus.Ok)
        {
            return Result<byte[]>.Fail(((NativeStatus)st).ToString(), _host.GetLastErrorMessage());
        }
        if ((int)read < buf.Length)
        {
            Array.Resize(ref buf, (int)read);
        }
        return Result<byte[]>.Ok(buf);
    }

    public Result<IReadOnlyList<BadSectorDto>> GetBadSectors()
    {
        ObjectDisposedException.ThrowIf(_disposed, this);
        int st = NativeMethods.pdr_reader_get_bad_sectors(_handle.DangerousGetHandle(), out nint ptr, out nuint count);
        if ((NativeStatus)st != NativeStatus.Ok)
        {
            return Result<IReadOnlyList<BadSectorDto>>.Fail(((NativeStatus)st).ToString(), _host.GetLastErrorMessage());
        }
        try
        {
            var list = new List<BadSectorDto>((int)count);
            int stride = Marshal.SizeOf<NativeMethods.PdrBadSector>();
            for (int i = 0; i < (int)count; i++)
            {
                var raw = Marshal.PtrToStructure<NativeMethods.PdrBadSector>(ptr + i * stride);
                list.Add(new BadSectorDto(
                    raw.OffsetBytes, raw.LengthBytes, raw.ErrorCode,
                    NativeMethods.DecodeFixedUtf8(raw.Message)));
            }
            return Result<IReadOnlyList<BadSectorDto>>.Ok(list);
        }
        finally
        {
            if (ptr != nint.Zero) NativeMethods.pdr_free_bad_sectors(ptr);
        }
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        _handle.Dispose();
    }
}

public sealed class NativeStorageAccessService : IStorageAccessService
{
    private readonly INativeEngineHost _host;

    public NativeStorageAccessService(INativeEngineHost host)
    {
        _host = host;
    }

    public Task<Result<IReadOnlyList<DiskInfoDto>>> EnumerateDisksAsync(CancellationToken cancellationToken = default)
    {
        return Task.Run(() =>
        {
            cancellationToken.ThrowIfCancellationRequested();
            if (!_host.IsAvailable)
            {
                return Result<IReadOnlyList<DiskInfoDto>>.Fail(
                    "NATIVE_UNAVAILABLE", _host.LoadError ?? "Native storage engine is not loaded.");
            }
            int st = NativeMethods.pdr_list_disks(_host.GetEngineHandle().DangerousGetHandle(), out nint ptr, out nuint count);
            if ((NativeStatus)st != NativeStatus.Ok)
            {
                return Result<IReadOnlyList<DiskInfoDto>>.Fail(((NativeStatus)st).ToString(), _host.GetLastErrorMessage());
            }
            try
            {
                var list = new List<DiskInfoDto>((int)count);
                int stride = Marshal.SizeOf<NativeMethods.PdrDiskInfo>();
                for (int i = 0; i < (int)count; i++)
                {
                    var raw = Marshal.PtrToStructure<NativeMethods.PdrDiskInfo>(ptr + i * stride);
                    var mountsRaw = NativeMethods.DecodeFixedUtf8(raw.MountPoints);
                    var mounts = string.IsNullOrWhiteSpace(mountsRaw)
                        ? Array.Empty<string>()
                        : mountsRaw.Split(',', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries);
                    bool? trim = raw.TrimSupported < 0 ? null : raw.TrimSupported != 0;
                    list.Add(new DiskInfoDto(
                        DeviceId: NativeMethods.DecodeFixedUtf8(raw.DeviceId),
                        Model: NativeMethods.DecodeFixedUtf8(raw.Model),
                        Serial: NativeMethods.DecodeFixedUtf8(raw.Serial),
                        BusType: NativeMethods.DecodeFixedUtf8(raw.BusType),
                        PartitionScheme: NativeMethods.DecodeFixedUtf8(raw.PartitionScheme),
                        MountPoints: mounts,
                        AvailabilityNote: NativeMethods.DecodeFixedUtf8(raw.AvailabilityNote),
                        SizeBytes: raw.SizeBytes,
                        LogicalSectorSize: raw.LogicalSectorSize,
                        PhysicalSectorSize: raw.PhysicalSectorSize,
                        MediaType: Enum.IsDefined(typeof(MediaType), raw.MediaType) ? (MediaType)raw.MediaType : MediaType.Unknown,
                        IsRemovable: raw.IsRemovable != 0,
                        IsSystem: raw.IsSystem != 0,
                        IsAccessible: raw.IsAccessible != 0,
                        TrimSupported: trim,
                        IsImage: false));
                }
                return Result<IReadOnlyList<DiskInfoDto>>.Ok(list);
            }
            finally
            {
                if (ptr != nint.Zero) NativeMethods.pdr_free_disk_list(ptr);
            }
        }, cancellationToken);
    }

    public Result<IReadOnlyBlockReader> OpenImageReadOnly(string imagePath, uint sectorSize = 512, uint maxRetries = 2)
    {
        if (!_host.IsAvailable)
            return Result<IReadOnlyBlockReader>.Fail("NATIVE_UNAVAILABLE", _host.LoadError ?? "Native engine unavailable.");
        if (string.IsNullOrWhiteSpace(imagePath))
            return Result<IReadOnlyBlockReader>.Fail("INVALID_ARG", "Image path cannot be empty.");

        int st = NativeMethods.pdr_reader_open_image(
            _host.GetEngineHandle().DangerousGetHandle(), imagePath, sectorSize, maxRetries, out nint rawReader);
        if ((NativeStatus)st != NativeStatus.Ok || rawReader == nint.Zero)
        {
            return Result<IReadOnlyBlockReader>.Fail(((NativeStatus)st).ToString(), _host.GetLastErrorMessage());
        }
        var safeHandle = new NativeReaderSafeHandle(rawReader);
        int infoSt = NativeMethods.pdr_reader_get_info(rawReader, out ulong sz, out uint sec);
        if ((NativeStatus)infoSt != NativeStatus.Ok)
        {
            safeHandle.Dispose();
            return Result<IReadOnlyBlockReader>.Fail(((NativeStatus)infoSt).ToString(), _host.GetLastErrorMessage());
        }
        return Result<IReadOnlyBlockReader>.Ok(new NativeBlockReader(_host, safeHandle, Path.GetFullPath(imagePath), sz, sec));
    }

    public Result<IReadOnlyBlockReader> OpenDeviceReadOnly(string devicePath, uint maxRetries = 2)
    {
        if (!_host.IsAvailable)
            return Result<IReadOnlyBlockReader>.Fail("NATIVE_UNAVAILABLE", _host.LoadError ?? "Native engine unavailable.");
        if (string.IsNullOrWhiteSpace(devicePath))
            return Result<IReadOnlyBlockReader>.Fail("INVALID_ARG", "Device path cannot be empty.");

        int st = NativeMethods.pdr_reader_open_device(
            _host.GetEngineHandle().DangerousGetHandle(), devicePath, maxRetries, out nint rawReader);
        if ((NativeStatus)st != NativeStatus.Ok || rawReader == nint.Zero)
        {
            return Result<IReadOnlyBlockReader>.Fail(((NativeStatus)st).ToString(), _host.GetLastErrorMessage());
        }
        var safeHandle = new NativeReaderSafeHandle(rawReader);
        int infoSt = NativeMethods.pdr_reader_get_info(rawReader, out ulong sz, out uint sec);
        if ((NativeStatus)infoSt != NativeStatus.Ok)
        {
            safeHandle.Dispose();
            return Result<IReadOnlyBlockReader>.Fail(((NativeStatus)infoSt).ToString(), _host.GetLastErrorMessage());
        }
        return Result<IReadOnlyBlockReader>.Ok(new NativeBlockReader(_host, safeHandle, devicePath, sz, sec));
    }

    public Result<bool> IsDestinationOnSamePhysicalDisk(string sourceDeviceId, string destinationPath, out string detail)
    {
        detail = string.Empty;
        if (!_host.IsAvailable)
        {
            detail = "Native engine unavailable — fail-closed safety block.";
            return Result<bool>.Fail("NATIVE_UNAVAILABLE", detail);
        }
        byte[] detailBuf = new byte[512];
        int st = NativeMethods.pdr_check_same_physical_disk(
            sourceDeviceId, destinationPath, out int isSame, detailBuf, (nuint)detailBuf.Length);
        detail = NativeMethods.DecodeFixedUtf8(detailBuf);
        if ((NativeStatus)st != NativeStatus.Ok)
        {
            return Result<bool>.Fail(((NativeStatus)st).ToString(), string.IsNullOrEmpty(detail) ? _host.GetLastErrorMessage() : detail);
        }
        return Result<bool>.Ok(isSame != 0);
    }
}
