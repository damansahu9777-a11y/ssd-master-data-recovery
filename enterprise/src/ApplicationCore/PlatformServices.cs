using System.Diagnostics;
using System.Runtime.InteropServices;
using Microsoft.Extensions.Logging;
using PartitionDataRecovery.Database;
using PartitionDataRecovery.Logging;
using PartitionDataRecovery.RecoveryEngine;
using PartitionDataRecovery.SharedModels;

namespace PartitionDataRecovery.ApplicationCore;

public interface IGlobalExceptionHandler
{
    event Action<Exception, string>? ExceptionCaptured;
    void Handle(Exception exception, string source);
}

public sealed class GlobalExceptionHandler : IGlobalExceptionHandler
{
    private readonly ILogger<GlobalExceptionHandler> _logger;
    private readonly IRecoveryDatabase _db;

    public event Action<Exception, string>? ExceptionCaptured;

    public GlobalExceptionHandler(ILogger<GlobalExceptionHandler> logger, IRecoveryDatabase db)
    {
        _logger = logger;
        _db = db;
    }

    public void Handle(Exception exception, string source)
    {
        _logger.LogError(exception, "Unhandled exception captured in {Source}", source);
        try
        {
            _db.AppendErrorLog(source, exception.GetType().Name, exception.Message, exception.ToString());
        }
        catch (Exception dbEx) when (dbEx is ObjectDisposedException or InvalidOperationException)
        {
            // DB may already be closing during fatal teardown.
        }
        ExceptionCaptured?.Invoke(exception, source);
    }
}

public interface IShutdownCoordinator
{
    CancellationToken AppShutdownToken { get; }
    void TrackTask(Task task);
    Task ShutdownAsync(TimeSpan timeout);
}

/// <summary>
/// Ensures all background scan/recovery/imaging tasks are cancelled and drained
/// before closing SQLite and native engine handles.
/// </summary>
public sealed class ShutdownCoordinator : IShutdownCoordinator, IDisposable
{
    private readonly CancellationTokenSource _cts = new();
    private readonly Lock _lock = new();
    private readonly List<Task> _tracked = [];
    private bool _disposed;

    public CancellationToken AppShutdownToken => _cts.Token;

    public void TrackTask(Task task)
    {
        lock (_lock)
        {
            _tracked.RemoveAll(t => t.IsCompleted);
            if (!task.IsCompleted) _tracked.Add(task);
        }
    }

    public async Task ShutdownAsync(TimeSpan timeout)
    {
        await _cts.CancelAsync().ConfigureAwait(false);
        Task[] snapshot;
        lock (_lock)
        {
            snapshot = [.. _tracked.Where(t => !t.IsCompleted)];
        }
        if (snapshot.Length == 0) return;

        var waitAll = Task.WhenAll(snapshot);
        try
        {
            await waitAll.WaitAsync(timeout).ConfigureAwait(false);
        }
        catch (Exception ex) when (ex is OperationCanceledException or TimeoutException)
        {
            // Bounded wait prevents hanging shutdown while letting cooperative tasks finish.
        }
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        _cts.Dispose();
    }
}

public interface ICrashRecoveryService
{
    bool PreviousRunCrashed { get; }
    void MarkSessionStarted();
    void MarkCleanShutdown();
}

public sealed class CrashRecoveryService : ICrashRecoveryService
{
    private readonly string _sentinelPath;
    private readonly IRecoveryDatabase _db;

    public bool PreviousRunCrashed { get; private set; }

    public CrashRecoveryService(IRecoveryDatabase db, string? sentinelDirectory = null)
    {
        _db = db;
        string dir = string.IsNullOrWhiteSpace(sentinelDirectory)
            ? Path.GetDirectoryName(db.DatabasePath) ?? AppContext.BaseDirectory
            : sentinelDirectory;
        Directory.CreateDirectory(dir);
        _sentinelPath = Path.Combine(dir, ".running.lock");
    }

    public void MarkSessionStarted()
    {
        PreviousRunCrashed = File.Exists(_sentinelPath);
        if (PreviousRunCrashed)
        {
            _db.AppendAuditLog("CrashRecovery", "UncleanShutdownDetected", "Warning",
                "Previous application run did not shut down cleanly. Check Scan History for resumable sessions.");
        }
        File.WriteAllText(_sentinelPath, $"{Environment.ProcessId}|{DateTimeOffset.UtcNow:O}");
    }

    public void MarkCleanShutdown()
    {
        try
        {
            if (File.Exists(_sentinelPath)) File.Delete(_sentinelPath);
        }
        catch (IOException)
        {
            // Best effort cleanup.
        }
    }
}

public interface IDiagnosticsService
{
    DiagnosticsSnapshotDto CaptureSnapshot();
}

public sealed class DiagnosticsService : IDiagnosticsService
{
    private readonly INativeEngineHost _nativeHost;
    private readonly IRecoveryDatabase _db;
    private readonly ILogStore _logStore;

    public DiagnosticsService(INativeEngineHost nativeHost, IRecoveryDatabase db, ILogStore logStore)
    {
        _nativeHost = nativeHost;
        _db = db;
        _logStore = logStore;
    }

    public DiagnosticsSnapshotDto CaptureSnapshot()
    {
        using var proc = Process.GetCurrentProcess();
        return new DiagnosticsSnapshotDto(
            Version: AppVersionInfo.Current,
            OsDescription: RuntimeInformation.OSDescription,
            ProcessArchitecture: RuntimeInformation.ProcessArchitecture.ToString(),
            NativeEngineAvailable: _nativeHost.IsAvailable,
            NativeAbiVersion: _nativeHost.AbiVersion,
            NativeEngineVersion: _nativeHost.EngineVersion,
            NativeLibraryPath: _nativeHost.LoadedLibraryPath,
            DatabasePath: _db.DatabasePath,
            DatabaseSchemaVersion: _db.SchemaVersion,
            LogDirectory: _logStore.LogDirectory,
            WorkingSetBytes: proc.WorkingSet64,
            CapturedAt: DateTimeOffset.UtcNow);
    }
}
