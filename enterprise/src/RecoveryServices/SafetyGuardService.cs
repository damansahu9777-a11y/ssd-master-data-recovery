using System.Text.RegularExpressions;
using PartitionDataRecovery.SharedModels;
using PartitionDataRecovery.StorageAccess;

namespace PartitionDataRecovery.RecoveryServices;

public interface ISafetyGuardService
{
    Result<string> ValidateDestination(DiskInfoDto sourceDisk, string destinationPath, ulong requiredBytes = 0);
    string SanitizeFileName(string rawName, string fallback = "recovered_file");
    string GetNonOverwritingPath(string desiredPath);
}

public sealed partial class SafetyGuardService : ISafetyGuardService
{
    private static readonly HashSet<string> WindowsReserved = new(StringComparer.OrdinalIgnoreCase)
    {
        "CON", "PRN", "AUX", "NUL",
        "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
        "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"
    };

    private readonly IStorageAccessService _storage;

    public SafetyGuardService(IStorageAccessService storage)
    {
        _storage = storage;
    }

    public Result<string> ValidateDestination(DiskInfoDto sourceDisk, string destinationPath, ulong requiredBytes = 0)
    {
        if (string.IsNullOrWhiteSpace(destinationPath))
            return Result<string>.Fail("DEST_EMPTY", "Destination path is required.");

        string fullDest = Path.GetFullPath(destinationPath);

        // 1. Check same physical disk via fail-closed native engine
        var check = _storage.IsDestinationOnSamePhysicalDisk(sourceDisk.DeviceId, fullDest, out string detail);
        if (check.IsFailure)
            return Result<string>.Fail(check.Error!);
        if (check.Value)
            return Result<string>.Fail("SAFETY_BLOCK_SAME_DISK", detail);

        // 2. Check free space when known
        if (requiredBytes > 0)
        {
            string probe = fullDest;
            while (!Directory.Exists(probe))
            {
                string? parent = Path.GetDirectoryName(probe);
                if (string.IsNullOrEmpty(parent) || parent == probe) break;
                probe = parent;
            }
            try
            {
                var root = Path.GetPathRoot(probe);
                if (!string.IsNullOrEmpty(root))
                {
                    var di = new DriveInfo(root);
                    if (di.IsReady && (ulong)di.AvailableFreeSpace < requiredBytes)
                    {
                        return Result<string>.Fail(
                            "INSUFFICIENT_SPACE",
                            $"Destination has {SafetyRules.FormatBytes((ulong)di.AvailableFreeSpace)} free, but {SafetyRules.FormatBytes(requiredBytes)} is required.");
                    }
                }
            }
            catch (IOException ex)
            {
                return Result<string>.Fail("SPACE_CHECK_FAILED", $"Could not verify destination free space: {ex.Message}");
            }
        }

        return Result<string>.Ok(detail);
    }

    public string SanitizeFileName(string rawName, string fallback = "recovered_file")
    {
        if (string.IsNullOrWhiteSpace(rawName)) return fallback;
        string cleaned = rawName.Replace('\\', '_').Replace('/', '_').Replace("\0", string.Empty);
        cleaned = InvalidCharsRegex().Replace(cleaned, "_").Trim(' ', '.');
        if (string.IsNullOrEmpty(cleaned) || cleaned is "." or "..") return fallback;

        string stem = Path.GetFileNameWithoutExtension(cleaned);
        if (WindowsReserved.Contains(stem)) cleaned = "_" + cleaned;
        if (cleaned.Length > 180)
        {
            string ext = Path.GetExtension(cleaned);
            if (ext.Length > 20) ext = ext[..20];
            cleaned = cleaned[..(180 - ext.Length)] + ext;
        }
        return cleaned;
    }

    public string GetNonOverwritingPath(string desiredPath)
    {
        if (!File.Exists(desiredPath)) return desiredPath;
        string dir = Path.GetDirectoryName(desiredPath) ?? string.Empty;
        string stem = Path.GetFileNameWithoutExtension(desiredPath);
        string ext = Path.GetExtension(desiredPath);
        for (int i = 1; i < 1_000_000; i++)
        {
            string candidate = Path.Combine(dir, $"{stem}_recovered_{i}{ext}");
            if (!File.Exists(candidate)) return candidate;
        }
        throw new IOException($"Unable to allocate non-overwriting path for '{desiredPath}'.");
    }

    [GeneratedRegex("[<>:\"|?*]")]
    private static partial Regex InvalidCharsRegex();
}
