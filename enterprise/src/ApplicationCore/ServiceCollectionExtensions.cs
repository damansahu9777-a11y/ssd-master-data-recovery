using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using PartitionDataRecovery.Database;
using PartitionDataRecovery.FileSystemEngine;
using PartitionDataRecovery.Logging;
using PartitionDataRecovery.RecoveryEngine;
using PartitionDataRecovery.RecoveryServices;
using PartitionDataRecovery.StorageAccess;

namespace PartitionDataRecovery.ApplicationCore;

public static class ServiceCollectionExtensions
{
    public static IServiceCollection AddPartitionDataRecovery(
        this IServiceCollection services,
        string? configFilePath = null,
        Action<AppConfiguration>? configureOverrides = null)
    {
        var configSvc = new JsonConfigurationService(configFilePath);
        if (configureOverrides is not null)
        {
            configureOverrides(configSvc.Current);
        }
        var cfg = configSvc.Current;

        services.AddSingleton<IConfigurationService>(configSvc);
        services.AddSingleton<ILogStore>(_ => new RotatingJsonFileLogStore(cfg.CustomLogDirectory));
        services.AddLogging(builder =>
        {
            builder.ClearProviders();
            builder.SetMinimumLevel(LogLevel.Information);
        });
        services.AddSingleton<ILoggerProvider>(sp => new StructuredLoggerProvider(sp.GetRequiredService<ILogStore>()));

        services.AddSingleton<IRecoveryDatabase>(_ => new SqliteRecoveryDatabase(cfg.CustomDatabasePath));
        services.AddSingleton<INativeEngineHost>(_ => new NativeEngineHost(cfg.CustomNativeLibraryPath));
        services.AddSingleton<IStorageAccessService, NativeStorageAccessService>();
        services.AddSingleton<IFileSystemEngineService, NativeFileSystemEngineService>();
        services.AddSingleton<ISafetyGuardService, SafetyGuardService>();
        services.AddSingleton<ILicenseService>(sp => new EcdsaLicenseService(
            sp.GetRequiredService<IRecoveryDatabase>(),
            cfg.TrustedLicensePublicKeyPem));
        services.AddSingleton<IDashboardService, DashboardService>();
        services.AddSingleton<IPartitionInspectionService, PartitionInspectionService>();

        services.AddSingleton<IGlobalExceptionHandler, GlobalExceptionHandler>();
        services.AddSingleton<IShutdownCoordinator, ShutdownCoordinator>();
        services.AddSingleton<ICrashRecoveryService>(sp => new CrashRecoveryService(sp.GetRequiredService<IRecoveryDatabase>()));
        services.AddSingleton<IDiagnosticsService, DiagnosticsService>();

        return services;
    }
}
