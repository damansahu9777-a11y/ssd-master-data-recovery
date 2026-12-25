namespace PartitionDataRecovery.SharedModels;

public sealed record ErrorInfo(
    string Code,
    string Message,
    string? Details = null,
    bool IsRecoverable = true);

public sealed class Result<T>
{
    private Result(bool isSuccess, T? value, ErrorInfo? error)
    {
        IsSuccess = isSuccess;
        Value = value;
        Error = error;
    }

    public bool IsSuccess { get; }
    public bool IsFailure => !IsSuccess;
    public T? Value { get; }
    public ErrorInfo? Error { get; }

    public static Result<T> Ok(T value) => new(true, value, null);

    public static Result<T> Fail(string code, string message, string? details = null, bool isRecoverable = true) =>
        new(false, default, new ErrorInfo(code, message, details, isRecoverable));

    public static Result<T> Fail(ErrorInfo error) => new(false, default, error);

    public T GetValueOrThrow() =>
        IsSuccess && Value is not null
            ? Value
            : throw new InvalidOperationException(Error?.Message ?? "Result failed without error details.");
}

public static class SafetyRules
{
    public static readonly IReadOnlyList<string> MandatoryRules =
    [
        "Source drives are always opened strictly read-only.",
        "Never format, initialize, repair, or run CHKDSK on a source drive.",
        "BitLocker encryption is detected honestly and never bypassed.",
        "Recovered data must always be written to a different physical disk.",
        "Existing destination files are never silently overwritten.",
        "No software can recover TRIM-zeroed (0x00) or overwritten sectors."
    ];

    public static string FormatBytes(ulong bytes)
    {
        string[] units = ["B", "KB", "MB", "GB", "TB", "PB"];
        double value = bytes;
        int idx = 0;
        while (value >= 1024.0 && idx < units.Length - 1)
        {
            value /= 1024.0;
            idx++;
        }
        return idx == 0 ? $"{bytes} B" : $"{value:F2} {units[idx]}";
    }
}
