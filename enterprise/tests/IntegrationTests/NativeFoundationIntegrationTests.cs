using System.Buffers.Binary;
using System.Text;
using Microsoft.Extensions.DependencyInjection;
using PartitionDataRecovery.ApplicationCore;
using PartitionDataRecovery.Database;
using PartitionDataRecovery.FileSystemEngine;
using PartitionDataRecovery.RecoveryEngine;
using PartitionDataRecovery.RecoveryServices;
using PartitionDataRecovery.SharedModels;
using PartitionDataRecovery.StorageAccess;
using Xunit;

namespace PartitionDataRecovery.IntegrationTests;

public sealed class NativeFoundationIntegrationTests : IDisposable
{
    private readonly string _tempDir;

    public NativeFoundationIntegrationTests()
    {
        _tempDir = Path.Combine(Path.GetTempPath(), $"pdr_int_{Guid.NewGuid():N}");
        Directory.CreateDirectory(_tempDir);
    }

    public void Dispose()
    {
        if (Directory.Exists(_tempDir))
        {
            Directory.Delete(_tempDir, recursive: true);
        }
    }

    private ServiceProvider CreateProvider()
    {
        var sc = new ServiceCollection();
        sc.AddPartitionDataRecovery(Path.Combine(_tempDir, "config.json"), cfg =>
        {
            cfg.CustomDatabasePath = Path.Combine(_tempDir, "pdr.db");
            cfg.CustomLogDirectory = Path.Combine(_tempDir, "logs");
        });
        return sc.BuildServiceProvider();
    }

    private string CreateMbrNtfsTestImage()
    {
        string path = Path.Combine(_tempDir, "mbr_ntfs_test.img");
        const int sec = 512;
        const int totalSectors = 4096; // 2 MB
        byte[] img = new byte[totalSectors * sec];

        // MBR Partition 1: NTFS starting at LBA 64, length 2048 sectors (1 MB)
        img[446] = 0x80; // bootable
        img[446 + 4] = 0x07; // NTFS / exFAT
        BinaryPrimitives.WriteUInt32LittleEndian(img.AsSpan(446 + 8, 4), 64);
        BinaryPrimitives.WriteUInt32LittleEndian(img.AsSpan(446 + 12, 4), 2048);

        // MBR Partition 2: intentionally overlapping NTFS/BitLocker starting at LBA 1024, length 1024 sectors
        img[462 + 4] = 0x07;
        BinaryPrimitives.WriteUInt32LittleEndian(img.AsSpan(462 + 8, 4), 1024);
        BinaryPrimitives.WriteUInt32LittleEndian(img.AsSpan(462 + 12, 4), 1024);
        img[510] = 0x55;
        img[511] = 0xAA;

        // Partition 1 boot sector: NTFS
        int p1 = 64 * sec;
        Encoding.ASCII.GetBytes("NTFS    ").CopyTo(img, p1 + 3);
        BinaryPrimitives.WriteUInt16LittleEndian(img.AsSpan(p1 + 0x0B, 2), sec);
        img[p1 + 0x0D] = 8; // 4KB clusters
        BinaryPrimitives.WriteUInt64LittleEndian(img.AsSpan(p1 + 0x28, 8), 2047);
        BinaryPrimitives.WriteUInt64LittleEndian(img.AsSpan(p1 + 0x30, 8), 4);
        img[p1 + 510] = 0x55;
        img[p1 + 511] = 0xAA;

        // Partition 2 boot sector: BitLocker signature (-FVE-FS-)
        int p2 = 1024 * sec;
        Encoding.ASCII.GetBytes("-FVE-FS-").CopyTo(img, p2 + 3);

        // Embed JPEG & PNG headers near end of image for signature scanner test
        int jpgOff = 3000 * sec;
        img[jpgOff] = 0xFF; img[jpgOff + 1] = 0xD8; img[jpgOff + 2] = 0xFF;
        int pngOff = 3100 * sec;
        Encoding.ASCII.GetBytes("\x89PNG").CopyTo(img, pngOff);
        img[pngOff] = 0x89;

        File.WriteAllBytes(path, img);
        return path;
    }

    [Fact]
    public async Task NativeEngine_LoadsViaCAbi_AndComputesSha256AndSignatures()
    {
        await using var sp = CreateProvider();
        var host = sp.GetRequiredService<INativeEngineHost>();
        Assert.True(host.IsAvailable, host.LoadError);
        Assert.Equal(1u, host.AbiVersion);
        Assert.NotNull(host.LoadedLibraryPath);

        var hash = host.ComputeSha256(Encoding.UTF8.GetBytes("abc"));
        Assert.True(hash.IsSuccess);
        Assert.Equal("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad", hash.Value);

        byte[] buf = new byte[4096 * 2];
        buf[4096] = 0xFF; buf[4097] = 0xD8; buf[4098] = 0xFF;
        Assert.Equal(1L, host.CountZeroBlocks(buf, 4096).Value);

        var hits = host.ScanSignatures(buf, [(1, [0xFF, 0xD8, 0xFF])], stride: 512);
        Assert.True(hits.IsSuccess);
        Assert.Single(hits.Value!);
        Assert.Equal(4096UL, hits.Value![0].Offset);
    }

    [Fact]
    public async Task EndToEnd_InspectMbrImage_DetectsNtfs_BitLocker_Overlaps_And_PersistsToSqlite()
    {
        await using var sp = CreateProvider();
        string imgPath = CreateMbrNtfsTestImage();

        var inspector = sp.GetRequiredService<IPartitionInspectionService>();
        var res = await inspector.InspectImagePartitionsAsync(imgPath);
        Assert.True(res.IsSuccess, res.Error?.Message);
        Assert.Equal(PartitionScheme.Mbr, res.Value!.Scheme);
        Assert.Equal(2, res.Value.Partitions.Count);

        var p1 = res.Value.Partitions[0];
        var p2 = res.Value.Partitions[1];
        Assert.Equal(FilesystemType.Ntfs, p1.Filesystem);
        Assert.True(p1.IsBootable);
        Assert.True(p1.OverlapsAnother);

        Assert.Equal(FilesystemType.BitLocker, p2.Filesystem);
        Assert.True(p2.IsEncrypted);
        Assert.True(p2.OverlapsAnother);

        var db = sp.GetRequiredService<IRecoveryDatabase>();
        Assert.Single(db.ListScanSessions());
        Assert.Equal(2, db.CountLatestDetectedPartitions());

        var safety = sp.GetRequiredService<ISafetyGuardService>();
        var imgDisk = new DiskInfoDto(
            imgPath, "TestImg", "IMG", "Image", "MBR", [], "Ready",
            (ulong)new FileInfo(imgPath).Length, 512, 512, MediaType.DiskImage,
            false, false, true, null, IsImage: true);
        Assert.True(safety.ValidateDestination(imgDisk, imgPath).IsFailure);
        Assert.True(safety.ValidateDestination(imgDisk, _tempDir).IsSuccess);

        var diag = sp.GetRequiredService<IDiagnosticsService>().CaptureSnapshot();
        Assert.True(diag.NativeEngineAvailable);
        Assert.Equal(SchemaMigrationRunner.LatestVersion, diag.DatabaseSchemaVersion);
    }

    [Fact]
    public async Task StorageAccess_RealDiskEnumeration_And_NonExistentImageErrorsSafely()
    {
        await using var sp = CreateProvider();
        var storage = sp.GetRequiredService<IStorageAccessService>();

        var disksRes = await storage.EnumerateDisksAsync();
        Assert.True(disksRes.IsSuccess, disksRes.Error?.Message);
        Assert.NotNull(disksRes.Value);

        var badOpen = storage.OpenImageReadOnly(Path.Combine(_tempDir, "does_not_exist.img"));
        Assert.True(badOpen.IsFailure);
        Assert.Equal("NotFound", badOpen.Error!.Code);
    }
}
