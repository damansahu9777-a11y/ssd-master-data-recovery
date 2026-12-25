using System.Collections.ObjectModel;
using System.ComponentModel;
using System.IO;
using System.Runtime.CompilerServices;
using System.Windows.Input;
using PartitionDataRecovery.ApplicationCore;
using PartitionDataRecovery.Database;
using PartitionDataRecovery.Logging;
using PartitionDataRecovery.RecoveryServices;
using PartitionDataRecovery.SharedModels;
using PartitionDataRecovery.StorageAccess;

namespace PartitionDataRecovery.DesktopApp.ViewModels;

public sealed class RelayCommand : ICommand
{
    private readonly Action<object?> _execute;
    private readonly Func<object?, bool>? _canExecute;

    public RelayCommand(Action<object?> execute, Func<object?, bool>? canExecute = null)
    {
        _execute = execute;
        _canExecute = canExecute;
    }

    public event EventHandler? CanExecuteChanged;
    public bool CanExecute(object? parameter) => _canExecute?.Invoke(parameter) ?? true;
    public void Execute(object? parameter) => _execute(parameter);
    public void RaiseCanExecuteChanged() => CanExecuteChanged?.Invoke(this, EventArgs.Empty);
}

public sealed record NavItem(string Key, string Label, string MilestoneHint);

public sealed class MainViewModel : INotifyPropertyChanged
{
    private readonly IDashboardService _dashboard;
    private readonly IStorageAccessService _storage;
    private readonly IPartitionInspectionService _partitions;
    private readonly IDiagnosticsService _diagnostics;
    private readonly IConfigurationService _config;
    private readonly ILicenseService _license;
    private readonly ILogStore _logs;
    private readonly IRecoveryDatabase _db;
    private readonly IShutdownCoordinator _shutdown;
    private readonly IGlobalExceptionHandler _exceptions;

    private string _activePageKey = "dashboard";
    private string _statusMessage = "Ready (Read-Only Engine)";
    private bool _isLoading;
    private bool _isLightTheme;
    private DashboardSnapshotDto? _snapshot;
    private DiagnosticsSnapshotDto? _diag;
    private LicenseStateDto? _licenseState;
    private DiskInfoDto? _selectedDisk;

    public event PropertyChangedEventHandler? PropertyChanged;

    public ObservableCollection<NavItem> NavigationItems { get; } =
    [
        new("dashboard", "Dashboard", "M1 Active"),
        new("drives", "Drives", "M1 Active"),
        new("partitions", "Partitions", "M1 Active"),
        new("lost_partitions", "Lost Partitions", "M3 Active (Backup GPT)"),
        new("quick_scan", "Quick Scan", "Scheduled M5"),
        new("deep_scan", "Deep Scan", "Scheduled M5"),
        new("raw_recovery", "RAW Recovery", "Scheduled M5"),
        new("file_explorer", "File Explorer", "Scheduled M6"),
        new("recovery_center", "Recovery Center", "Scheduled M6"),
        new("scan_history", "Scan History", "M1 DB Ready"),
        new("disk_imaging", "Disk Imaging", "Scheduled M6"),
        new("reports", "Reports", "Scheduled M7"),
        new("settings", "Settings", "M1 Active"),
        new("help", "Help & Support", "M1 Active"),
        new("about", "About", "M1 Active")
    ];

    public ObservableCollection<DiskInfoDto> Drives { get; } = [];
    public ObservableCollection<PartitionInfoDto> DetectedPartitions { get; } = [];
    public ObservableCollection<ScanSessionDto> ScanHistory { get; } = [];
    public ObservableCollection<StructuredLogEvent> RecentLogs { get; } = [];
    public ObservableCollection<AuditLogEntryDto> RecentActivity { get; } = [];

    public string AppTitle => $"{AppVersionInfo.Current.ProductName} — {AppVersionInfo.Current.Edition}";
    public string VersionBanner => $"v{AppVersionInfo.Current.InformationalVersion}";
    public IReadOnlyList<string> SafetyRulesList => SafetyRules.MandatoryRules;

    public string ActivePageKey
    {
        get => _activePageKey;
        set { if (_activePageKey != value) { _activePageKey = value; OnPropertyChanged(); OnPropertyChanged(nameof(ActivePageTitle)); } }
    }

    public string ActivePageTitle => NavigationItems.FirstOrDefault(n => n.Key == ActivePageKey)?.Label ?? "Dashboard";

    public string StatusMessage
    {
        get => _statusMessage;
        set { _statusMessage = value; OnPropertyChanged(); }
    }

    public bool IsLoading
    {
        get => _isLoading;
        set { _isLoading = value; OnPropertyChanged(); }
    }

    public bool IsLightTheme
    {
        get => _isLightTheme;
        set
        {
            if (_isLightTheme == value) return;
            _isLightTheme = value;
            OnPropertyChanged();
            _config.Current.Theme = value ? "Light" : "DarkNavy";
            _config.Save(_config.Current);
            ThemeChanged?.Invoke(this, _config.Current.Theme);
        }
    }

    public event EventHandler<string>? ThemeChanged;

    public DashboardSnapshotDto? Snapshot { get => _snapshot; private set { _snapshot = value; OnPropertyChanged(); OnPropertyChanged(nameof(TotalStorageFormatted)); } }
    public DiagnosticsSnapshotDto? Diagnostics { get => _diag; private set { _diag = value; OnPropertyChanged(); } }
    public LicenseStateDto? License { get => _licenseState; private set { _licenseState = value; OnPropertyChanged(); } }
    public DiskInfoDto? SelectedDisk { get => _selectedDisk; set { _selectedDisk = value; OnPropertyChanged(); } }

    public string TotalStorageFormatted => Snapshot is null ? "0 B" : SafetyRules.FormatBytes(Snapshot.TotalStorageBytes);

    public ICommand NavigateCommand { get; }
    public ICommand RefreshAllCommand { get; }
    public ICommand InspectSelectedDiskCommand { get; }

    public MainViewModel(
        IDashboardService dashboard,
        IStorageAccessService storage,
        IPartitionInspectionService partitions,
        IDiagnosticsService diagnostics,
        IConfigurationService config,
        ILicenseService license,
        ILogStore logs,
        IRecoveryDatabase db,
        IShutdownCoordinator shutdown,
        IGlobalExceptionHandler exceptions)
    {
        _dashboard = dashboard;
        _storage = storage;
        _partitions = partitions;
        _diagnostics = diagnostics;
        _config = config;
        _license = license;
        _logs = logs;
        _db = db;
        _shutdown = shutdown;
        _exceptions = exceptions;

        _isLightTheme = string.Equals(_config.Current.Theme, "Light", StringComparison.OrdinalIgnoreCase);

        NavigateCommand = new RelayCommand(p => { if (p is string key) ActivePageKey = key; });
        RefreshAllCommand = new RelayCommand(_ => _ = RefreshAllAsync());
        InspectSelectedDiskCommand = new RelayCommand(_ => _ = InspectSelectedDiskAsync());

        _ = RefreshAllAsync();
    }

    public async Task RefreshAllAsync()
    {
        var task = RefreshAllCoreAsync();
        _shutdown.TrackTask(task);
        await task.ConfigureAwait(true);
    }

    private async Task RefreshAllCoreAsync()
    {
        IsLoading = true;
        StatusMessage = "Refreshing real connected storage devices & diagnostics...";
        try
        {
            var ct = _shutdown.AppShutdownToken;
            var snap = await _dashboard.GetSnapshotAsync(ct).ConfigureAwait(true);
            Snapshot = snap;

            var disksRes = await _storage.EnumerateDisksAsync(ct).ConfigureAwait(true);
            Drives.Clear();
            if (disksRes.IsSuccess && disksRes.Value is not null)
            {
                foreach (var d in disksRes.Value) Drives.Add(d);
                SelectedDisk ??= Drives.FirstOrDefault();
            }
            else
            {
                StatusMessage = disksRes.Error?.Message ?? "Failed to enumerate drives.";
            }

            ScanHistory.Clear();
            foreach (var s in _db.ListScanSessions(50)) ScanHistory.Add(s);

            RecentActivity.Clear();
            foreach (var a in snap.RecentActivity) RecentActivity.Add(a);

            RecentLogs.Clear();
            foreach (var l in _logs.GetRecentEvents(100)) RecentLogs.Add(l);

            Diagnostics = _diagnostics.CaptureSnapshot();
            License = _license.GetCurrentState();
            StatusMessage = $"Ready • {Drives.Count} device(s) • Native Engine: {(Diagnostics.NativeEngineAvailable ? "ACTIVE" : "Unavailable")}";
        }
        catch (OperationCanceledException)
        {
            StatusMessage = "Operation cancelled.";
        }
        catch (Exception ex)
        {
            _exceptions.Handle(ex, nameof(RefreshAllCoreAsync));
            StatusMessage = $"Error: {ex.Message}";
        }
        finally
        {
            IsLoading = false;
        }
    }

    public async Task InspectImageAsync(string imagePath)
    {
        IsLoading = true;
        StatusMessage = $"Inspecting '{Path.GetFileName(imagePath)}' read-only...";
        try
        {
            var res = await _partitions.InspectImagePartitionsAsync(imagePath, 512, _shutdown.AppShutdownToken).ConfigureAwait(true);
            DetectedPartitions.Clear();
            if (res.IsSuccess && res.Value is not null)
            {
                foreach (var p in res.Value.Partitions) DetectedPartitions.Add(p);
                StatusMessage = $"Image analyzed: {res.Value.Scheme} ({res.Value.Partitions.Count} partition entry/entries).";
                ActivePageKey = "partitions";
            }
            else
            {
                StatusMessage = res.Error?.Message ?? "Partition analysis failed.";
            }
            await RefreshAllAsync().ConfigureAwait(true);
        }
        catch (Exception ex)
        {
            _exceptions.Handle(ex, nameof(InspectImageAsync));
            StatusMessage = $"Inspect error: {ex.Message}";
        }
        finally
        {
            IsLoading = false;
        }
    }

    public async Task InspectSelectedDiskAsync()
    {
        if (SelectedDisk is null)
        {
            StatusMessage = "Select a disk first.";
            return;
        }
        IsLoading = true;
        StatusMessage = $"Analyzing '{SelectedDisk.Model}' read-only...";
        try
        {
            var res = SelectedDisk.IsImage
                ? await _partitions.InspectImagePartitionsAsync(SelectedDisk.DeviceId, SelectedDisk.LogicalSectorSize, _shutdown.AppShutdownToken).ConfigureAwait(true)
                : await _partitions.InspectDevicePartitionsAsync(SelectedDisk.DeviceId, _shutdown.AppShutdownToken).ConfigureAwait(true);
            DetectedPartitions.Clear();
            if (res.IsSuccess && res.Value is not null)
            {
                foreach (var p in res.Value.Partitions) DetectedPartitions.Add(p);
                StatusMessage = $"Analyzed {SelectedDisk.DeviceId}: {res.Value.Scheme} ({res.Value.Partitions.Count} partition(s)).";
                ActivePageKey = "partitions";
            }
            else
            {
                StatusMessage = res.Error?.Message ?? "Partition analysis failed.";
            }
        }
        catch (Exception ex)
        {
            _exceptions.Handle(ex, nameof(InspectSelectedDiskAsync));
            StatusMessage = $"Inspect error: {ex.Message}";
        }
        finally
        {
            IsLoading = false;
        }
    }

    private void OnPropertyChanged([CallerMemberName] string? name = null) =>
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(name));
}
