using System.Text.Json;

namespace PartitionDataRecovery.ApplicationCore;

public sealed class AppConfiguration
{
    public string Theme { get; set; } = "DarkNavy";
    public string Language { get; set; } = "English";
    public int ScanBlockSizeBytes { get; set; } = 16 * 1024 * 1024;
    public uint MaxReadRetries { get; set; } = 2;
    public bool HideWindowsOsFiles { get; set; } = true;
    public bool HideDuplicateCarvedFiles { get; set; }
    public bool EnableNotifications { get; set; } = true;
    public string? CustomDatabasePath { get; set; }
    public string? CustomLogDirectory { get; set; }
    public string? CustomNativeLibraryPath { get; set; }
    public string? TrustedLicensePublicKeyPem { get; set; }
}

public interface IConfigurationService
{
    string ConfigFilePath { get; }
    AppConfiguration Current { get; }
    AppConfiguration Load();
    void Save(AppConfiguration config);
}

public sealed class JsonConfigurationService : IConfigurationService
{
    private static readonly JsonSerializerOptions JsonOptions = new() { WriteIndented = true };
    private readonly Lock _lock = new();

    public string ConfigFilePath { get; }
    public AppConfiguration Current { get; private set; } = new();

    public JsonConfigurationService(string? configFilePath = null)
    {
        ConfigFilePath = string.IsNullOrWhiteSpace(configFilePath)
            ? Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "PartitionDataRecovery",
                "Enterprise",
                "config.json")
            : configFilePath;
        Current = Load();
    }

    public AppConfiguration Load()
    {
        lock (_lock)
        {
            if (!File.Exists(ConfigFilePath))
            {
                Current = new AppConfiguration();
                return Current;
            }
            try
            {
                string json = File.ReadAllText(ConfigFilePath);
                Current = JsonSerializer.Deserialize<AppConfiguration>(json) ?? new AppConfiguration();
            }
            catch (Exception ex) when (ex is JsonException or IOException)
            {
                // Preserve corrupt config safely for diagnostics and fall back to defaults.
                TryBackupCorruptConfig();
                Current = new AppConfiguration();
            }
            return Current;
        }
    }

    public void Save(AppConfiguration config)
    {
        lock (_lock)
        {
            string? dir = Path.GetDirectoryName(ConfigFilePath);
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);

            string tmp = $"{ConfigFilePath}.tmp";
            string json = JsonSerializer.Serialize(config, JsonOptions);
            File.WriteAllText(tmp, json);
            File.Move(tmp, ConfigFilePath, overwrite: true);
            Current = config;
        }
    }

    private void TryBackupCorruptConfig()
    {
        try
        {
            string backup = $"{ConfigFilePath}.corrupt-{DateTimeOffset.UtcNow:yyyyMMddHHmmss}";
            File.Copy(ConfigFilePath, backup, overwrite: true);
        }
        catch (IOException)
        {
            // Best effort backup.
        }
    }
}
