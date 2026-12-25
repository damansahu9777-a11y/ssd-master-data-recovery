using System.Runtime.InteropServices;

namespace PartitionDataRecovery.RecoveryEngine;

#pragma warning disable CA1707, CA1401, CA2101, CA1720 // Mirrors stable C ABI symbols shared across engine wrapper assemblies.
public static class NativeMethods
{
    public const string LibraryName = "pdr_recovery_engine";

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Ansi)]
    public struct PdrDiskInfo
    {
        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 260)]
        public byte[] DeviceId;

        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 128)]
        public byte[] Model;

        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 128)]
        public byte[] Serial;

        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 32)]
        public byte[] BusType;

        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 32)]
        public byte[] PartitionScheme;

        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 512)]
        public byte[] MountPoints;

        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 256)]
        public byte[] AvailabilityNote;

        public ulong SizeBytes;
        public uint LogicalSectorSize;
        public uint PhysicalSectorSize;
        public int MediaType;
        public int IsRemovable;
        public int IsSystem;
        public int IsAccessible;
        public int TrimSupported;
        public int Reserved;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct PdrBadSector
    {
        public ulong OffsetBytes;
        public ulong LengthBytes;
        public int ErrorCode;

        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 128)]
        public byte[] Message;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct PdrPartitionInfo
    {
        public uint Index;
        public uint SectorSize;
        public ulong StartLba;
        public ulong EndLba;
        public ulong SizeBytes;
        public int Scheme;
        public int Filesystem;
        public int Confidence;
        public int IsBootable;
        public int IsLogical;
        public int IsLostCandidate;
        public int OverlapsAnother;
        public int IsEncrypted;

        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 64)]
        public byte[] Label;

        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 64)]
        public byte[] TypeName;

        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 48)]
        public byte[] Guid;

        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 48)]
        public byte[] Status;

        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 256)]
        public byte[] Evidence;

        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 256)]
        public byte[] Limitations;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct PdrBootInfo
    {
        public int Filesystem;
        public int IsBackup;
        public int Confidence;
        public int ChecksumValid;
        public ulong StartOffset;
        public ulong SizeBytes;
        public uint SectorSize;
        public uint ClusterSize;
        public ulong MftOffset;

        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 64)]
        public byte[] Label;

        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 128)]
        public byte[] Evidence;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct PdrSignatureHit
    {
        public ulong Offset;
        public int SigId;
        public int Reserved;
    }

    public static string DecodeFixedUtf8(byte[]? buffer)
    {
        if (buffer is null || buffer.Length == 0) return string.Empty;
        int zero = Array.IndexOf(buffer, (byte)0);
        int len = zero >= 0 ? zero : buffer.Length;
        return len == 0 ? string.Empty : System.Text.Encoding.UTF8.GetString(buffer, 0, len);
    }

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern uint pdr_get_abi_version();

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern nint pdr_get_engine_version();

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern nint pdr_last_error_message();

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern int pdr_engine_create(out nint outEngine);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern void pdr_engine_destroy(nint engine);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern int pdr_list_disks(nint engine, out nint outDisks, out nuint outCount);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern void pdr_free_disk_list(nint disks);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern int pdr_check_same_physical_disk(
        [MarshalAs(UnmanagedType.LPUTF8Str)] string sourceDeviceId,
        [MarshalAs(UnmanagedType.LPUTF8Str)] string destinationPath,
        out int outIsSame,
        byte[]? outDetail,
        nuint detailCap);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern int pdr_reader_open_image(
        nint engine,
        [MarshalAs(UnmanagedType.LPUTF8Str)] string imagePathUtf8,
        uint sectorSize,
        uint maxRetries,
        out nint outReader);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern int pdr_reader_open_device(
        nint engine,
        [MarshalAs(UnmanagedType.LPUTF8Str)] string devicePathUtf8,
        uint maxRetries,
        out nint outReader);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern void pdr_reader_close(nint reader);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern int pdr_reader_get_info(nint reader, out ulong outSizeBytes, out uint outSectorSize);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern int pdr_reader_read_at(
        nint reader,
        ulong offsetBytes,
        [Out] byte[] outBuffer,
        nuint lengthBytes,
        int allowBadSectors,
        out nuint outBytesRead);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern int pdr_reader_get_bad_sectors(nint reader, out nint outEntries, out nuint outCount);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern void pdr_free_bad_sectors(nint entries);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern int pdr_analyze_partitions(
        nint reader,
        out int outScheme,
        out nint outPartitions,
        out nuint outCount);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern void pdr_free_partition_list(nint partitions);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern int pdr_probe_boot_sector(
        byte[] sectorData,
        nuint sectorLen,
        ulong sectorOffset,
        ulong diskSize,
        int isBackup,
        out PdrBootInfo outInfo);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern long pdr_count_zero_blocks(byte[] data, nuint length, nuint blockSize);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern unsafe long pdr_scan_signatures(
        byte* data,
        nuint length,
        byte** patterns,
        nuint* patternLens,
        int* sigIds,
        nuint numPatterns,
        nuint stride,
        PdrSignatureHit* outHits,
        nuint maxHits);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern int pdr_sha256_buffer(byte[]? data, nuint length, byte[] outHex);

    [DllImport(LibraryName, CallingConvention = CallingConvention.Cdecl)]
    public static extern int pdr_sha256_file([MarshalAs(UnmanagedType.LPUTF8Str)] string filePathUtf8, byte[] outHex);
}
#pragma warning restore CA1707, CA1401, CA2101, CA1720
