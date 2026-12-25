using System.Text.Json;
using Microsoft.Extensions.Logging;

namespace PartitionDataRecovery.Logging;

public sealed record StructuredLogEvent(
    DateTimeOffset Timestamp,
    string Level,
    string Category,
    string Message,
    string? SessionId = null,
    string? CorrelationId = null,
    string? ExceptionType = null,
    string? ExceptionDetails = null);

public interface ILogStore
{
    string LogDirectory { get; }
    string CurrentLogFilePath { get; }
    IReadOnlyList<StructuredLogEvent> GetRecentEvents(int maxCount = 200);
    event Action<StructuredLogEvent>? EventRecorded;
    void Record(StructuredLogEvent evt);
    void Flush();
}

/// <summary>
/// Thread-safe structured JSON-Lines rotating file logger with bounded in-memory ring buffer.
/// </summary>
public sealed class RotatingJsonFileLogStore : ILogStore, IDisposable
{
    private readonly Lock _lock = new();
    private readonly Queue<StructuredLogEvent> _ring = new();
    private readonly int _maxRingItems;
    private readonly long _maxFileBytes;
    private readonly int _maxBackupFiles;
    private StreamWriter? _writer;
    private long _currentSizeBytes;
    private bool _disposed;

    public string LogDirectory { get; }
    public string CurrentLogFilePath { get; }
    public event Action<StructuredLogEvent>? EventRecorded;

    public RotatingJsonFileLogStore(
        string? logDirectory = null,
        long maxFileBytes = 5 * 1024 * 1024,
        int maxBackupFiles = 5,
        int maxRingItems = 2000)
    {
        LogDirectory = string.IsNullOrWhiteSpace(logDirectory)
            ? Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "PartitionDataRecovery",
                "Enterprise",
                "Logs")
            : logDirectory;
        Directory.CreateDirectory(LogDirectory);
        CurrentLogFilePath = Path.Combine(LogDirectory, "pdr-enterprise.jsonl");
        _maxFileBytes = Math.Max(64 * 1024, maxFileBytes);
        _maxBackupFiles = Math.Max(1, maxBackupFiles);
        _maxRingItems = Math.Max(100, maxRingItems);
        OpenWriterLocked();
    }

    private void OpenWriterLocked()
    {
        var fi = new FileInfo(CurrentLogFilePath);
        _currentSizeBytes = fi.Exists ? fi.Length : 0;
        var fs = new FileStream(CurrentLogFilePath, FileMode.Append, FileAccess.Write, FileShare.ReadWrite);
        _writer = new StreamWriter(fs) { AutoFlush = false };
    }

    private void RotateIfNeededLocked(int nextLineBytes)
    {
        if (_currentSizeBytes + nextLineBytes <= _maxFileBytes) return;

        _writer?.Flush();
        _writer?.Dispose();
        _writer = null;

        for (int i = _maxBackupFiles; i >= 1; i--)
        {
            string src = i == 1 ? CurrentLogFilePath : $"{CurrentLogFilePath}.{i - 1}";
            string dst = $"{CurrentLogFilePath}.{i}";
            if (File.Exists(src))
            {
                File.Move(src, dst, overwrite: true);
            }
        }
        OpenWriterLocked();
    }

    public void Record(StructuredLogEvent evt)
    {
        Action<StructuredLogEvent>? handler;
        lock (_lock)
        {
            if (_disposed) return;
            _ring.Enqueue(evt);
            while (_ring.Count > _maxRingItems) _ring.Dequeue();

            string json = JsonSerializer.Serialize(evt);
            int lineBytes = System.Text.Encoding.UTF8.GetByteCount(json) + Environment.NewLine.Length;
            try
            {
                RotateIfNeededLocked(lineBytes);
                _writer?.WriteLine(json);
                _writer?.Flush();
                _currentSizeBytes += lineBytes;
            }
            catch (IOException)
            {
                // Avoid recursive crash if disk becomes full during logging.
            }
            handler = EventRecorded;
        }
        handler?.Invoke(evt);
    }

    public IReadOnlyList<StructuredLogEvent> GetRecentEvents(int maxCount = 200)
    {
        lock (_lock)
        {
            if (maxCount <= 0) return [];
            return _ring.TakeLast(maxCount).ToList();
        }
    }

    public void Flush()
    {
        lock (_lock)
        {
            _writer?.Flush();
        }
    }

    public void Dispose()
    {
        lock (_lock)
        {
            if (_disposed) return;
            _disposed = true;
            try
            {
                _writer?.Flush();
                _writer?.Dispose();
            }
            catch (IOException)
            {
                // Safe shutdown best effort.
            }
            _writer = null;
        }
    }
}

public sealed class StructuredLoggerProvider : ILoggerProvider
{
    private readonly ILogStore _store;
    private readonly LogLevel _minLevel;

    public StructuredLoggerProvider(ILogStore store, LogLevel minLevel = LogLevel.Information)
    {
        _store = store;
        _minLevel = minLevel;
    }

    public ILogger CreateLogger(string categoryName) => new StructuredLogger(_store, categoryName, _minLevel);

    public void Dispose()
    {
        _store.Flush();
    }

    private sealed class StructuredLogger : ILogger
    {
        private readonly ILogStore _store;
        private readonly string _category;
        private readonly LogLevel _minLevel;

        public StructuredLogger(ILogStore store, string category, LogLevel minLevel)
        {
            _store = store;
            _category = category;
            _minLevel = minLevel;
        }

        public IDisposable? BeginScope<TState>(TState state) where TState : notnull => null;

        public bool IsEnabled(LogLevel logLevel) => logLevel >= _minLevel && logLevel != LogLevel.None;

        public void Log<TState>(
            LogLevel logLevel,
            EventId eventId,
            TState state,
            Exception? exception,
            Func<TState, Exception?, string> formatter)
        {
            if (!IsEnabled(logLevel)) return;
            string msg = formatter(state, exception);
            _store.Record(new StructuredLogEvent(
                Timestamp: DateTimeOffset.UtcNow,
                Level: logLevel.ToString(),
                Category: _category,
                Message: msg,
                ExceptionType: exception?.GetType().FullName,
                ExceptionDetails: exception?.ToString()));
        }
    }
}
