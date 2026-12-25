using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using PartitionDataRecovery.ApplicationCore;
using PartitionDataRecovery.Database;
using PartitionDataRecovery.Logging;
using PartitionDataRecovery.RecoveryServices;
using PartitionDataRecovery.SharedModels;
using Xunit;

namespace PartitionDataRecovery.UnitTests;

public sealed class FoundationUnitTests : IDisposable
{
    private readonly string _tempDir;

    public FoundationUnitTests()
    {
        _tempDir = Path.Combine(Path.GetTempPath(), $"pdr_unit_{Guid.NewGuid():N}");
        Directory.CreateDirectory(_tempDir);
    }

    public void Dispose()
    {
        if (Directory.Exists(_tempDir))
        {
            Directory.Delete(_tempDir, recursive: true);
        }
    }

    [Fact]
    public void AppVersionInfo_MatchesEnterpriseIdentity()
    {
        var info = AppVersionInfo.Current;
        Assert.Equal("Partition Data Recovery", info.ProductName);
        Assert.Equal("Enterprise", info.Edition);
        Assert.Equal(1u, info.ExpectedNativeAbiVersion);
        Assert.StartsWith("5.0.0", info.Version);
    }

    [Fact]
    public void RotatingJsonFileLogStore_WritesStructuredEvents()
    {
        string logDir = Path.Combine(_tempDir, "logs");
        using var store = new RotatingJsonFileLogStore(logDir);
        using var provider = new StructuredLoggerProvider(store, LogLevel.Information);
        var logger = provider.CreateLogger("UnitTest");
        logger.LogInformation("Foundation log entry {Value}", 42);
        store.Flush();

        string logFilePath = store.CurrentLogFilePath;
        var recent = store.GetRecentEvents(10);
        Assert.Single(recent);
        Assert.Contains("42", recent[0].Message);
        Assert.True(File.Exists(logFilePath));
        using var fs = new FileStream(logFilePath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
        using var sr = new StreamReader(fs);
        var line = sr.ReadToEnd().Trim();
        var parsed = JsonSerializer.Deserialize<StructuredLogEvent>(line);
        Assert.NotNull(parsed);
        Assert.Equal("Information", parsed.Level);
    }

    [Fact]
    public void SqliteMigrations_ApplyCleanlyAndPersistData()
    {
        string dbPath = Path.Combine(_tempDir, "test.db");
        using (var db = new SqliteRecoveryDatabase(dbPath))
        {
            Assert.Equal(SchemaMigrationRunner.LatestVersion, db.SchemaVersion);
            db.SetSetting("theme", "Light");
            Assert.Equal("Light", db.GetSetting("theme"));

            db.AppendAuditLog("Safety", "ReadOnlyOpen", "Information", "Opened test image read-only");
            Assert.Single(db.GetRecentAuditLogs());

            db.AppendErrorLog("UnitTest", "ERR_SAMPLE", "Sample logged error");
            Assert.Single(db.GetRecentErrorLogs());

            long sid = db.CreateScanSession("/tmp/img.dd", "Test Image", 4096, 512, ScanMode.Quick);
            Assert.Equal(1, db.GetActiveScanJobsCount());
            db.UpdateScanSessionCheckpoint(sid, "Completed", 100.0, 4096, 4096, 0, 0.25, 0, 0);
            Assert.Equal(0, db.GetActiveScanJobsCount());
            Assert.Equal(0, db.GetTotalRecoveredFilesCount());
        }

        // Re-open to verify idempotency of migrations and persistence
        using (var db2 = new SqliteRecoveryDatabase(dbPath))
        {
            Assert.Equal(SchemaMigrationRunner.LatestVersion, db2.SchemaVersion);
            Assert.Equal("Light", db2.GetSetting("theme"));
        }
    }

    [Fact]
    public void JsonConfigurationService_RecoversFromCorruptFile()
    {
        string cfgPath = Path.Combine(_tempDir, "config.json");
        File.WriteAllText(cfgPath, "{ broken json !!!");
        var svc = new JsonConfigurationService(cfgPath);
        Assert.Equal("DarkNavy", svc.Current.Theme);
        Assert.True(Directory.GetFiles(_tempDir, "config.json.corrupt-*").Length == 1);

        svc.Current.Theme = "Light";
        svc.Save(svc.Current);
        var svc2 = new JsonConfigurationService(cfgPath);
        Assert.Equal("Light", svc2.Current.Theme);
    }

    [Fact]
    public void EcdsaLicenseService_AcceptsValidSignatureAndRejectsTampering()
    {
        using var ecdsa = ECDsa.Create(ECCurve.NamedCurves.nistP256);
        string pubPem = ecdsa.ExportSubjectPublicKeyInfoPem();

        string dbPath = Path.Combine(_tempDir, "lic.db");
        using var db = new SqliteRecoveryDatabase(dbPath);
        var licSvc = new EcdsaLicenseService(db, pubPem);

        Assert.Equal(LicenseStatus.Unlicensed, licSvc.GetCurrentState().Status);

        var payload = new LicensePayload("KEY-001", "Enterprise Lab", "Enterprise", DateTimeOffset.UtcNow.AddYears(1));
        byte[] payloadBytes = Encoding.UTF8.GetBytes(JsonSerializer.Serialize(payload));
        byte[] sig = ecdsa.SignData(payloadBytes, HashAlgorithmName.SHA256);
        string validToken = $"{EcdsaLicenseService.EncodeBase64Url(payloadBytes)}.{EcdsaLicenseService.EncodeBase64Url(sig)}";

        var ok = licSvc.ActivateSignedLicense(validToken);
        Assert.True(ok.IsSuccess);
        Assert.Equal(LicenseStatus.Activated, ok.Value!.Status);
        Assert.Equal("Enterprise Lab", licSvc.GetCurrentState().Licensee);

        // Tampered payload must fail
        var tamperedPayload = new LicensePayload("KEY-001", "Attacker", "Enterprise", DateTimeOffset.UtcNow.AddYears(10));
        byte[] tamperedBytes = Encoding.UTF8.GetBytes(JsonSerializer.Serialize(tamperedPayload));
        string forgedToken = $"{EcdsaLicenseService.EncodeBase64Url(tamperedBytes)}.{EcdsaLicenseService.EncodeBase64Url(sig)}";
        var bad = licSvc.ActivateSignedLicense(forgedToken);
        Assert.True(bad.IsFailure);
        Assert.Equal("INVALID_SIGNATURE", bad.Error!.Code);
    }

    [Fact]
    public async Task DependencyInjection_CrashRecovery_And_ShutdownCoordinator_Work()
    {
        string dbPath = Path.Combine(_tempDir, "di.db");
        string logDir = Path.Combine(_tempDir, "di_logs");
        string cfgPath = Path.Combine(_tempDir, "di_cfg.json");

        var sc = new ServiceCollection();
        sc.AddPartitionDataRecovery(cfgPath, cfg =>
        {
            cfg.CustomDatabasePath = dbPath;
            cfg.CustomLogDirectory = logDir;
        });

        await using var sp = sc.BuildServiceProvider();
        var crash = sp.GetRequiredService<ICrashRecoveryService>();
        crash.MarkSessionStarted();
        Assert.False(crash.PreviousRunCrashed);

        var shutdown = sp.GetRequiredService<IShutdownCoordinator>();
        bool cancelled = false;
        var bg = Task.Run(async () =>
        {
            try
            {
                await Task.Delay(TimeSpan.FromSeconds(10), shutdown.AppShutdownToken);
            }
            catch (OperationCanceledException)
            {
                cancelled = true;
            }
        });
        shutdown.TrackTask(bg);
        await shutdown.ShutdownAsync(TimeSpan.FromSeconds(2));
        Assert.True(cancelled);

        crash.MarkCleanShutdown();

        var exHandler = sp.GetRequiredService<IGlobalExceptionHandler>();
        exHandler.Handle(new InvalidOperationException("Boom"), "UnitTest");
        var db = sp.GetRequiredService<IRecoveryDatabase>();
        Assert.Single(db.GetRecentErrorLogs());
    }
}
