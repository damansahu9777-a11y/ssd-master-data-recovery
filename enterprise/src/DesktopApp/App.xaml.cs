using System.Windows;
using System.Windows.Threading;
using Microsoft.Extensions.DependencyInjection;
using PartitionDataRecovery.ApplicationCore;
using PartitionDataRecovery.DesktopApp.ViewModels;
using PartitionDataRecovery.DesktopApp.Views;
using PartitionDataRecovery.RecoveryServices;

namespace PartitionDataRecovery.DesktopApp;

public partial class App : Application
{
    private ServiceProvider? _services;

    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);

        var sc = new ServiceCollection();
        sc.AddPartitionDataRecovery();
        sc.AddSingleton<MainViewModel>();
        sc.AddSingleton<MainWindow>();
        _services = sc.BuildServiceProvider();

        var exHandler = _services.GetRequiredService<IGlobalExceptionHandler>();
        DispatcherUnhandledException += OnDispatcherUnhandledException;
        AppDomain.CurrentDomain.UnhandledException += (_, args) =>
        {
            if (args.ExceptionObject is Exception ex)
                exHandler.Handle(ex, "AppDomain.UnhandledException");
        };
        TaskScheduler.UnobservedTaskException += (_, args) =>
        {
            exHandler.Handle(args.Exception, "TaskScheduler.UnobservedTaskException");
            args.SetObserved();
        };

        var crashRecovery = _services.GetRequiredService<ICrashRecoveryService>();
        crashRecovery.MarkSessionStarted();

        var config = _services.GetRequiredService<IConfigurationService>().Current;
        ApplyTheme(config.Theme);

        var mainWindow = _services.GetRequiredService<MainWindow>();
        mainWindow.Show();
    }

    public void ApplyTheme(string themeName)
    {
        string source = string.Equals(themeName, "Light", StringComparison.OrdinalIgnoreCase)
            ? "Themes/LightTheme.xaml"
            : "Themes/DarkNavyTheme.xaml";

        Resources.MergedDictionaries.Clear();
        Resources.MergedDictionaries.Add(new ResourceDictionary { Source = new Uri(source, UriKind.Relative) });
    }

    private void OnDispatcherUnhandledException(object sender, DispatcherUnhandledExceptionEventArgs e)
    {
        _services?.GetService<IGlobalExceptionHandler>()?.Handle(e.Exception, "WPF.Dispatcher");
        MessageBox.Show(
            $"An unexpected error occurred and was logged:\n\n{e.Exception.Message}",
            "Partition Data Recovery Enterprise",
            MessageBoxButton.OK,
            MessageBoxImage.Error);
        e.Handled = true;
    }

    protected override async void OnExit(ExitEventArgs e)
    {
        if (_services is not null)
        {
            var shutdown = _services.GetRequiredService<IShutdownCoordinator>();
            await shutdown.ShutdownAsync(TimeSpan.FromSeconds(5)).ConfigureAwait(true);
            _services.GetRequiredService<ICrashRecoveryService>().MarkCleanShutdown();
            await _services.DisposeAsync().ConfigureAwait(true);
            _services = null;
        }
        base.OnExit(e);
    }
}
