using Microsoft.Data.Sqlite;

namespace PartitionDataRecovery.Database;

public sealed record SchemaMigration(int Version, string Name, string Sql);

public sealed class SchemaMigrationRunner
{
    public static readonly IReadOnlyList<SchemaMigration> AllMigrations =
    [
        new SchemaMigration(
            1,
            "InitialCoreSchema",
            """
            CREATE TABLE IF NOT EXISTS scan_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id TEXT NOT NULL,
                device_model TEXT NOT NULL,
                disk_size_bytes INTEGER NOT NULL,
                sector_size INTEGER NOT NULL DEFAULT 512,
                scan_mode TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Running',
                progress_percent REAL NOT NULL DEFAULT 0.0,
                last_scanned_offset INTEGER NOT NULL DEFAULT 0,
                total_bytes_scanned INTEGER NOT NULL DEFAULT 0,
                bad_sectors_count INTEGER NOT NULL DEFAULT 0,
                zeroed_ratio REAL NOT NULL DEFAULT 0.0,
                found_files_count INTEGER NOT NULL DEFAULT 0,
                recoverable_files_count INTEGER NOT NULL DEFAULT 0,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                notes_json TEXT NOT NULL DEFAULT '[]'
            );

            CREATE TABLE IF NOT EXISTS partitions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                part_index INTEGER NOT NULL,
                start_lba INTEGER NOT NULL,
                end_lba INTEGER NOT NULL,
                sector_size INTEGER NOT NULL,
                size_bytes INTEGER NOT NULL,
                scheme TEXT NOT NULL,
                filesystem TEXT NOT NULL,
                label TEXT NOT NULL DEFAULT '',
                type_name TEXT NOT NULL DEFAULT '',
                guid TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT '',
                confidence INTEGER NOT NULL DEFAULT 0,
                is_lost_candidate INTEGER NOT NULL DEFAULT 0,
                overlaps_another INTEGER NOT NULL DEFAULT 0,
                is_encrypted INTEGER NOT NULL DEFAULT 0,
                evidence TEXT NOT NULL DEFAULT '',
                limitations TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (session_id) REFERENCES scan_sessions(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS recoverable_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                extension TEXT NOT NULL,
                category TEXT NOT NULL,
                original_path TEXT NOT NULL DEFAULT '',
                size_bytes INTEGER NOT NULL,
                method TEXT NOT NULL,
                filesystem TEXT NOT NULL,
                status TEXT NOT NULL,
                confidence INTEGER NOT NULL,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                disk_offset INTEGER NOT NULL DEFAULT 0,
                partition_offset INTEGER NOT NULL DEFAULT 0,
                modified_time TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                sha256_expected TEXT NOT NULL DEFAULT '',
                data_runs_json TEXT NOT NULL DEFAULT '[]',
                FOREIGN KEY (session_id) REFERENCES scan_sessions(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS bad_sectors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                offset_bytes INTEGER NOT NULL,
                length_bytes INTEGER NOT NULL,
                error_code INTEGER NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (session_id) REFERENCES scan_sessions(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS recovery_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                file_id INTEGER,
                source_name TEXT NOT NULL,
                destination_path TEXT NOT NULL,
                integrity_status TEXT NOT NULL,
                bytes_expected INTEGER NOT NULL DEFAULT 0,
                bytes_written INTEGER NOT NULL DEFAULT 0,
                sha256_actual TEXT NOT NULL DEFAULT '',
                message TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES scan_sessions(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_files_session_cat ON recoverable_files(session_id, category);
            CREATE INDEX IF NOT EXISTS idx_files_session_ext ON recoverable_files(session_id, extension);
            CREATE INDEX IF NOT EXISTS idx_parts_session ON partitions(session_id);
            CREATE INDEX IF NOT EXISTS idx_recovery_session ON recovery_log(session_id);
            """),
        new SchemaMigration(
            2,
            "EnterpriseImagingAuditErrorLicense",
            """
            CREATE TABLE IF NOT EXISTS imaging_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_device_id TEXT NOT NULL,
                output_path TEXT NOT NULL,
                total_bytes INTEGER NOT NULL,
                bytes_copied INTEGER NOT NULL DEFAULT 0,
                sector_size INTEGER NOT NULL DEFAULT 512,
                max_retries INTEGER NOT NULL DEFAULT 2,
                status TEXT NOT NULL DEFAULT 'Pending',
                source_sha256 TEXT NOT NULL DEFAULT '',
                output_sha256 TEXT NOT NULL DEFAULT '',
                started_at TEXT NOT NULL,
                finished_at TEXT
            );

            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                category TEXT NOT NULL,
                action TEXT NOT NULL,
                severity TEXT NOT NULL,
                message TEXT NOT NULL,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE TABLE IF NOT EXISTS error_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                source TEXT NOT NULL,
                error_code TEXT NOT NULL,
                message TEXT NOT NULL,
                stack_trace TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS license_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                licensee TEXT NOT NULL DEFAULT '',
                edition TEXT NOT NULL DEFAULT 'Enterprise',
                key_id TEXT NOT NULL DEFAULT '',
                license_blob TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Unlicensed',
                expires_at TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_logs(timestamp DESC);
            CREATE INDEX IF NOT EXISTS idx_error_timestamp ON error_logs(timestamp DESC);
            """)
    ];

    public static int LatestVersion => AllMigrations.Max(m => m.Version);

    public int ApplyPendingMigrations(SqliteConnection connection)
    {
        using (var initCmd = connection.CreateCommand())
        {
            initCmd.CommandText = """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                );
                """;
            initCmd.ExecuteNonQuery();
        }

        var applied = new HashSet<int>();
        using (var readCmd = connection.CreateCommand())
        {
            readCmd.CommandText = "SELECT version FROM schema_migrations;";
            using var reader = readCmd.ExecuteReader();
            while (reader.Read())
            {
                applied.Add(reader.GetInt32(0));
            }
        }

        int current = applied.Count > 0 ? applied.Max() : 0;
        foreach (var migration in AllMigrations.OrderBy(m => m.Version))
        {
            if (applied.Contains(migration.Version)) continue;

            using var tx = connection.BeginTransaction();
            using (var cmd = connection.CreateCommand())
            {
                cmd.Transaction = tx;
                cmd.CommandText = migration.Sql;
                cmd.ExecuteNonQuery();
            }
            using (var recordCmd = connection.CreateCommand())
            {
                recordCmd.Transaction = tx;
                recordCmd.CommandText = """
                    INSERT INTO schema_migrations (version, name, applied_at)
                    VALUES ($version, $name, $applied_at);
                    """;
                recordCmd.Parameters.AddWithValue("$version", migration.Version);
                recordCmd.Parameters.AddWithValue("$name", migration.Name);
                recordCmd.Parameters.AddWithValue("$applied_at", DateTimeOffset.UtcNow.ToString("O"));
                recordCmd.ExecuteNonQuery();
            }
            tx.Commit();
            current = migration.Version;
        }
        return current;
    }
}
