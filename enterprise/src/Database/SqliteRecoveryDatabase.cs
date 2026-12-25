using System.Globalization;
using Microsoft.Data.Sqlite;
using PartitionDataRecovery.SharedModels;

namespace PartitionDataRecovery.Database;

public interface IRecoveryDatabase : IDisposable
{
    string DatabasePath { get; }
    int SchemaVersion { get; }
    string GetSetting(string key, string defaultValue = "");
    void SetSetting(string key, string value);
    void AppendAuditLog(string category, string action, string severity, string message, string metadataJson = "{}");
    IReadOnlyList<AuditLogEntryDto> GetRecentAuditLogs(int limit = 50);
    void AppendErrorLog(string source, string errorCode, string message, string stackTrace = "");
    IReadOnlyList<ErrorLogEntryDto> GetRecentErrorLogs(int limit = 100);
    long CreateScanSession(string deviceId, string deviceModel, ulong diskSizeBytes, uint sectorSize, ScanMode mode);
    void UpdateScanSessionCheckpoint(long sessionId, string status, double progressPercent, ulong lastOffset, ulong bytesScanned, long badSectors, double zeroedRatio, long foundFiles, long recoverableFiles);
    IReadOnlyList<ScanSessionDto> ListScanSessions(int limit = 50);
    int GetActiveScanJobsCount();
    long GetTotalRecoveredFilesCount();
    void SavePartitions(long sessionId, IEnumerable<PartitionInfoDto> partitions);
    IReadOnlyList<PartitionInfoDto> GetPartitions(long sessionId);
    void LogRecovery(long sessionId, long? fileId, string sourceName, string destinationPath, RecoveryIntegrityStatus status, ulong bytesExpected, ulong bytesWritten, string sha256Actual, string message);
    IReadOnlyList<RecoveryLogEntryDto> GetRecoveryHistory(int limit = 200);
    void SaveLicenseBlob(string licensee, string edition, string keyId, string blob, LicenseStatus status, DateTimeOffset? expiresAt);
    (string Licensee, string Edition, string KeyId, string Blob, LicenseStatus Status, DateTimeOffset? ExpiresAt)? LoadLicenseBlob();
    int CountLostPartitionCandidates();
    int CountLatestDetectedPartitions();
}

/// <summary>
/// Thread-safe SQLite repository with WAL journaling, foreign keys, and versioned migrations.
/// </summary>
public sealed class SqliteRecoveryDatabase : IRecoveryDatabase
{
    private readonly Lock _lock = new();
    private readonly SqliteConnection _connection;
    private bool _disposed;

    public string DatabasePath { get; }
    public int SchemaVersion { get; }

    public SqliteRecoveryDatabase(string? databasePath = null)
    {
        DatabasePath = string.IsNullOrWhiteSpace(databasePath)
            ? Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "PartitionDataRecovery",
                "Enterprise",
                "pdr_enterprise.db")
            : databasePath;

        string? dir = Path.GetDirectoryName(DatabasePath);
        if (!string.IsNullOrEmpty(dir))
        {
            Directory.CreateDirectory(dir);
        }

        var csb = new SqliteConnectionStringBuilder
        {
            DataSource = DatabasePath,
            Mode = SqliteOpenMode.ReadWriteCreate,
            Cache = SqliteCacheMode.Shared,
            Pooling = false
        };

        _connection = new SqliteConnection(csb.ToString());
        _connection.Open();

        using (var pragma = _connection.CreateCommand())
        {
            pragma.CommandText = """
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=NORMAL;
                PRAGMA foreign_keys=ON;
                PRAGMA busy_timeout=5000;
                """;
            pragma.ExecuteNonQuery();
        }

        var runner = new SchemaMigrationRunner();
        SchemaVersion = runner.ApplyPendingMigrations(_connection);
    }

    private void ThrowIfDisposed()
    {
        ObjectDisposedException.ThrowIf(_disposed, this);
    }

    public string GetSetting(string key, string defaultValue = "")
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = "SELECT value FROM app_settings WHERE key = $key;";
            cmd.Parameters.AddWithValue("$key", key);
            var val = cmd.ExecuteScalar();
            return val is string s ? s : defaultValue;
        }
    }

    public void SetSetting(string key, string value)
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES ($key, $value, $now)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at;
                """;
            cmd.Parameters.AddWithValue("$key", key);
            cmd.Parameters.AddWithValue("$value", value);
            cmd.Parameters.AddWithValue("$now", DateTimeOffset.UtcNow.ToString("O"));
            cmd.ExecuteNonQuery();
        }
    }

    public void AppendAuditLog(string category, string action, string severity, string message, string metadataJson = "{}")
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = """
                INSERT INTO audit_logs (timestamp, category, action, severity, message, metadata_json)
                VALUES ($ts, $cat, $act, $sev, $msg, $meta);
                """;
            cmd.Parameters.AddWithValue("$ts", DateTimeOffset.UtcNow.ToString("O"));
            cmd.Parameters.AddWithValue("$cat", category);
            cmd.Parameters.AddWithValue("$act", action);
            cmd.Parameters.AddWithValue("$sev", severity);
            cmd.Parameters.AddWithValue("$msg", message);
            cmd.Parameters.AddWithValue("$meta", metadataJson);
            cmd.ExecuteNonQuery();
        }
    }

    public IReadOnlyList<AuditLogEntryDto> GetRecentAuditLogs(int limit = 50)
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            var list = new List<AuditLogEntryDto>();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = """
                SELECT id, timestamp, category, action, severity, message, metadata_json
                FROM audit_logs ORDER BY id DESC LIMIT $limit;
                """;
            cmd.Parameters.AddWithValue("$limit", Math.Clamp(limit, 1, 1000));
            using var r = cmd.ExecuteReader();
            while (r.Read())
            {
                list.Add(new AuditLogEntryDto(
                    r.GetInt64(0),
                    DateTimeOffset.Parse(r.GetString(1), CultureInfo.InvariantCulture),
                    r.GetString(2),
                    r.GetString(3),
                    r.GetString(4),
                    r.GetString(5),
                    r.GetString(6)));
            }
            return list;
        }
    }

    public void AppendErrorLog(string source, string errorCode, string message, string stackTrace = "")
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = """
                INSERT INTO error_logs (timestamp, source, error_code, message, stack_trace)
                VALUES ($ts, $src, $code, $msg, $stack);
                """;
            cmd.Parameters.AddWithValue("$ts", DateTimeOffset.UtcNow.ToString("O"));
            cmd.Parameters.AddWithValue("$src", source);
            cmd.Parameters.AddWithValue("$code", errorCode);
            cmd.Parameters.AddWithValue("$msg", message);
            cmd.Parameters.AddWithValue("$stack", stackTrace);
            cmd.ExecuteNonQuery();
        }
    }

    public IReadOnlyList<ErrorLogEntryDto> GetRecentErrorLogs(int limit = 100)
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            var list = new List<ErrorLogEntryDto>();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = """
                SELECT id, timestamp, source, error_code, message, stack_trace
                FROM error_logs ORDER BY id DESC LIMIT $limit;
                """;
            cmd.Parameters.AddWithValue("$limit", Math.Clamp(limit, 1, 1000));
            using var r = cmd.ExecuteReader();
            while (r.Read())
            {
                list.Add(new ErrorLogEntryDto(
                    r.GetInt64(0),
                    DateTimeOffset.Parse(r.GetString(1), CultureInfo.InvariantCulture),
                    r.GetString(2),
                    r.GetString(3),
                    r.GetString(4),
                    r.GetString(5)));
            }
            return list;
        }
    }

    public long CreateScanSession(string deviceId, string deviceModel, ulong diskSizeBytes, uint sectorSize, ScanMode mode)
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = """
                INSERT INTO scan_sessions (device_id, device_model, disk_size_bytes, sector_size, scan_mode, status, started_at)
                VALUES ($dev, $model, $size, $sec, $mode, 'Running', $now);
                SELECT last_insert_rowid();
                """;
            cmd.Parameters.AddWithValue("$dev", deviceId);
            cmd.Parameters.AddWithValue("$model", deviceModel);
            cmd.Parameters.AddWithValue("$size", unchecked((long)diskSizeBytes));
            cmd.Parameters.AddWithValue("$sec", (long)sectorSize);
            cmd.Parameters.AddWithValue("$mode", mode.ToString());
            cmd.Parameters.AddWithValue("$now", DateTimeOffset.UtcNow.ToString("O"));
            return Convert.ToInt64(cmd.ExecuteScalar(), CultureInfo.InvariantCulture);
        }
    }

    public void UpdateScanSessionCheckpoint(
        long sessionId, string status, double progressPercent, ulong lastOffset,
        ulong bytesScanned, long badSectors, double zeroedRatio, long foundFiles, long recoverableFiles)
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            using var cmd = _connection.CreateCommand();
            bool finished = status is "Completed" or "Stopped" or "Failed";
            cmd.CommandText = """
                UPDATE scan_sessions
                SET status = $st, progress_percent = $pct, last_scanned_offset = $off,
                    total_bytes_scanned = $scanned, bad_sectors_count = $bad, zeroed_ratio = $zero,
                    found_files_count = $found, recoverable_files_count = $rec,
                    finished_at = CASE WHEN $done = 1 THEN $now ELSE finished_at END
                WHERE id = $id;
                """;
            cmd.Parameters.AddWithValue("$st", status);
            cmd.Parameters.AddWithValue("$pct", Math.Clamp(progressPercent, 0.0, 100.0));
            cmd.Parameters.AddWithValue("$off", unchecked((long)lastOffset));
            cmd.Parameters.AddWithValue("$scanned", unchecked((long)bytesScanned));
            cmd.Parameters.AddWithValue("$bad", badSectors);
            cmd.Parameters.AddWithValue("$zero", zeroedRatio);
            cmd.Parameters.AddWithValue("$found", foundFiles);
            cmd.Parameters.AddWithValue("$rec", recoverableFiles);
            cmd.Parameters.AddWithValue("$done", finished ? 1 : 0);
            cmd.Parameters.AddWithValue("$now", DateTimeOffset.UtcNow.ToString("O"));
            cmd.Parameters.AddWithValue("$id", sessionId);
            cmd.ExecuteNonQuery();
        }
    }

    public IReadOnlyList<ScanSessionDto> ListScanSessions(int limit = 50)
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            var list = new List<ScanSessionDto>();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = """
                SELECT id, device_id, device_model, disk_size_bytes, sector_size, scan_mode, status,
                       progress_percent, last_scanned_offset, total_bytes_scanned, bad_sectors_count,
                       zeroed_ratio, found_files_count, recoverable_files_count, started_at, finished_at, notes_json
                FROM scan_sessions ORDER BY id DESC LIMIT $limit;
                """;
            cmd.Parameters.AddWithValue("$limit", Math.Clamp(limit, 1, 500));
            using var r = cmd.ExecuteReader();
            while (r.Read())
            {
                _ = Enum.TryParse<ScanMode>(r.GetString(5), true, out var mode);
                list.Add(new ScanSessionDto(
                    r.GetInt64(0),
                    r.GetString(1),
                    r.GetString(2),
                    unchecked((ulong)r.GetInt64(3)),
                    (uint)r.GetInt64(4),
                    mode,
                    r.GetString(6),
                    r.GetDouble(7),
                    unchecked((ulong)r.GetInt64(8)),
                    unchecked((ulong)r.GetInt64(9)),
                    r.GetInt64(10),
                    r.GetDouble(11),
                    r.GetInt64(12),
                    r.GetInt64(13),
                    DateTimeOffset.Parse(r.GetString(14), CultureInfo.InvariantCulture),
                    r.IsDBNull(15) ? null : DateTimeOffset.Parse(r.GetString(15), CultureInfo.InvariantCulture),
                    r.GetString(16)));
            }
            return list;
        }
    }

    public int GetActiveScanJobsCount()
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = "SELECT COUNT(*) FROM scan_sessions WHERE status IN ('Running', 'Paused');";
            return Convert.ToInt32(cmd.ExecuteScalar(), CultureInfo.InvariantCulture);
        }
    }

    public long GetTotalRecoveredFilesCount()
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = "SELECT COUNT(*) FROM recovery_log WHERE integrity_status = 'Verified';";
            return Convert.ToInt64(cmd.ExecuteScalar(), CultureInfo.InvariantCulture);
        }
    }

    public void SavePartitions(long sessionId, IEnumerable<PartitionInfoDto> partitions)
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            using var tx = _connection.BeginTransaction();
            foreach (var p in partitions)
            {
                using var cmd = _connection.CreateCommand();
                cmd.Transaction = tx;
                cmd.CommandText = """
                    INSERT INTO partitions (
                        session_id, part_index, start_lba, end_lba, sector_size, size_bytes,
                        scheme, filesystem, label, type_name, guid, status, confidence,
                        is_lost_candidate, overlaps_another, is_encrypted, evidence, limitations
                    ) VALUES (
                        $sid, $idx, $slba, $elba, $sec, $sz, $sch, $fs, $lbl, $type, $guid,
                        $st, $conf, $lost, $ovl, $enc, $ev, $lim
                    );
                    """;
                cmd.Parameters.AddWithValue("$sid", sessionId);
                cmd.Parameters.AddWithValue("$idx", (long)p.Index);
                cmd.Parameters.AddWithValue("$slba", unchecked((long)p.StartLba));
                cmd.Parameters.AddWithValue("$elba", unchecked((long)p.EndLba));
                cmd.Parameters.AddWithValue("$sec", (long)p.SectorSize);
                cmd.Parameters.AddWithValue("$sz", unchecked((long)p.SizeBytes));
                cmd.Parameters.AddWithValue("$sch", p.Scheme.ToString());
                cmd.Parameters.AddWithValue("$fs", p.Filesystem.ToString());
                cmd.Parameters.AddWithValue("$lbl", p.Label);
                cmd.Parameters.AddWithValue("$type", p.TypeName);
                cmd.Parameters.AddWithValue("$guid", p.Guid);
                cmd.Parameters.AddWithValue("$st", p.Status);
                cmd.Parameters.AddWithValue("$conf", p.Confidence);
                cmd.Parameters.AddWithValue("$lost", p.IsLostCandidate ? 1 : 0);
                cmd.Parameters.AddWithValue("$ovl", p.OverlapsAnother ? 1 : 0);
                cmd.Parameters.AddWithValue("$enc", p.IsEncrypted ? 1 : 0);
                cmd.Parameters.AddWithValue("$ev", p.Evidence);
                cmd.Parameters.AddWithValue("$lim", p.Limitations);
                cmd.ExecuteNonQuery();
            }
            tx.Commit();
        }
    }

    public IReadOnlyList<PartitionInfoDto> GetPartitions(long sessionId)
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            var list = new List<PartitionInfoDto>();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = """
                SELECT part_index, sector_size, start_lba, end_lba, size_bytes, scheme, filesystem,
                       confidence, is_lost_candidate, overlaps_another, is_encrypted,
                       label, type_name, guid, status, evidence, limitations
                FROM partitions WHERE session_id = $sid ORDER BY start_lba ASC;
                """;
            cmd.Parameters.AddWithValue("$sid", sessionId);
            using var r = cmd.ExecuteReader();
            while (r.Read())
            {
                _ = Enum.TryParse<PartitionScheme>(r.GetString(5), true, out var sch);
                _ = Enum.TryParse<FilesystemType>(r.GetString(6), true, out var fs);
                list.Add(new PartitionInfoDto(
                    (uint)r.GetInt64(0), (uint)r.GetInt64(1),
                    unchecked((ulong)r.GetInt64(2)), unchecked((ulong)r.GetInt64(3)), unchecked((ulong)r.GetInt64(4)),
                    sch, fs, r.GetInt32(7), false, false,
                    r.GetInt32(8) != 0, r.GetInt32(9) != 0, r.GetInt32(10) != 0,
                    r.GetString(11), r.GetString(12), r.GetString(13), r.GetString(14), r.GetString(15), r.GetString(16)));
            }
            return list;
        }
    }

    public int CountLatestDetectedPartitions()
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = "SELECT COUNT(*) FROM partitions;";
            return Convert.ToInt32(cmd.ExecuteScalar(), CultureInfo.InvariantCulture);
        }
    }

    public int CountLostPartitionCandidates()
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = "SELECT COUNT(*) FROM partitions WHERE is_lost_candidate = 1;";
            return Convert.ToInt32(cmd.ExecuteScalar(), CultureInfo.InvariantCulture);
        }
    }

    public void LogRecovery(
        long sessionId, long? fileId, string sourceName, string destinationPath,
        RecoveryIntegrityStatus status, ulong bytesExpected, ulong bytesWritten,
        string sha256Actual, string message)
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = """
                INSERT INTO recovery_log (
                    session_id, file_id, source_name, destination_path, integrity_status,
                    bytes_expected, bytes_written, sha256_actual, message, created_at
                ) VALUES ($sid, $fid, $src, $dst, $st, $exp, $wri, $sha, $msg, $now);
                """;
            cmd.Parameters.AddWithValue("$sid", sessionId);
            cmd.Parameters.AddWithValue("$fid", fileId.HasValue ? fileId.Value : DBNull.Value);
            cmd.Parameters.AddWithValue("$src", sourceName);
            cmd.Parameters.AddWithValue("$dst", destinationPath);
            cmd.Parameters.AddWithValue("$st", status.ToString());
            cmd.Parameters.AddWithValue("$exp", unchecked((long)bytesExpected));
            cmd.Parameters.AddWithValue("$wri", unchecked((long)bytesWritten));
            cmd.Parameters.AddWithValue("$sha", sha256Actual);
            cmd.Parameters.AddWithValue("$msg", message);
            cmd.Parameters.AddWithValue("$now", DateTimeOffset.UtcNow.ToString("O"));
            cmd.ExecuteNonQuery();
        }
    }

    public IReadOnlyList<RecoveryLogEntryDto> GetRecoveryHistory(int limit = 200)
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            var list = new List<RecoveryLogEntryDto>();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = """
                SELECT id, session_id, file_id, source_name, destination_path, integrity_status,
                       bytes_expected, bytes_written, sha256_actual, message, created_at
                FROM recovery_log ORDER BY id DESC LIMIT $limit;
                """;
            cmd.Parameters.AddWithValue("$limit", Math.Clamp(limit, 1, 1000));
            using var r = cmd.ExecuteReader();
            while (r.Read())
            {
                _ = Enum.TryParse<RecoveryIntegrityStatus>(r.GetString(5), true, out var st);
                list.Add(new RecoveryLogEntryDto(
                    r.GetInt64(0), r.GetInt64(1), r.IsDBNull(2) ? null : r.GetInt64(2),
                    r.GetString(3), r.GetString(4), st,
                    unchecked((ulong)r.GetInt64(6)), unchecked((ulong)r.GetInt64(7)),
                    r.GetString(8), r.GetString(9),
                    DateTimeOffset.Parse(r.GetString(10), CultureInfo.InvariantCulture)));
            }
            return list;
        }
    }

    public void SaveLicenseBlob(string licensee, string edition, string keyId, string blob, LicenseStatus status, DateTimeOffset? expiresAt)
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = """
                INSERT INTO license_state (id, licensee, edition, key_id, license_blob, status, expires_at, updated_at)
                VALUES (1, $lic, $ed, $kid, $blob, $st, $exp, $now)
                ON CONFLICT(id) DO UPDATE SET
                    licensee = excluded.licensee, edition = excluded.edition, key_id = excluded.key_id,
                    license_blob = excluded.license_blob, status = excluded.status,
                    expires_at = excluded.expires_at, updated_at = excluded.updated_at;
                """;
            cmd.Parameters.AddWithValue("$lic", licensee);
            cmd.Parameters.AddWithValue("$ed", edition);
            cmd.Parameters.AddWithValue("$kid", keyId);
            cmd.Parameters.AddWithValue("$blob", blob);
            cmd.Parameters.AddWithValue("$st", status.ToString());
            cmd.Parameters.AddWithValue("$exp", expiresAt.HasValue ? expiresAt.Value.ToString("O") : DBNull.Value);
            cmd.Parameters.AddWithValue("$now", DateTimeOffset.UtcNow.ToString("O"));
            cmd.ExecuteNonQuery();
        }
    }

    public (string Licensee, string Edition, string KeyId, string Blob, LicenseStatus Status, DateTimeOffset? ExpiresAt)? LoadLicenseBlob()
    {
        lock (_lock)
        {
            ThrowIfDisposed();
            using var cmd = _connection.CreateCommand();
            cmd.CommandText = "SELECT licensee, edition, key_id, license_blob, status, expires_at FROM license_state WHERE id = 1;";
            using var r = cmd.ExecuteReader();
            if (!r.Read()) return null;
            _ = Enum.TryParse<LicenseStatus>(r.GetString(4), true, out var st);
            DateTimeOffset? exp = r.IsDBNull(5) ? null : DateTimeOffset.Parse(r.GetString(5), CultureInfo.InvariantCulture);
            return (r.GetString(0), r.GetString(1), r.GetString(2), r.GetString(3), st, exp);
        }
    }

    public void Dispose()
    {
        lock (_lock)
        {
            if (_disposed) return;
            _disposed = true;
            _connection.Close();
            SqliteConnection.ClearPool(_connection);
            _connection.Dispose();
        }
    }
}
