using System.Reflection;

namespace PartitionDataRecovery.SharedModels;

/// <summary>
/// Centralized application identity and version information read from assembly metadata.
/// </summary>
public sealed record AppVersionInfo(
    string ProductName,
    string Edition,
    string Version,
    string InformationalVersion,
    uint ExpectedNativeAbiVersion)
{
    public const uint CurrentNativeAbiVersion = 1u;

    public static AppVersionInfo Current { get; } = CreateFromAssembly(typeof(AppVersionInfo).Assembly);

    public static AppVersionInfo CreateFromAssembly(Assembly assembly)
    {
        var ver = assembly.GetName().Version?.ToString(3) ?? "5.0.0";
        var infoVer = assembly.GetCustomAttribute<AssemblyInformationalVersionAttribute>()?.InformationalVersion
            ?? $"{ver}-m1+enterprise";
        return new AppVersionInfo(
            ProductName: "Partition Data Recovery",
            Edition: "Enterprise",
            Version: ver,
            InformationalVersion: infoVer,
            ExpectedNativeAbiVersion: CurrentNativeAbiVersion);
    }
}
