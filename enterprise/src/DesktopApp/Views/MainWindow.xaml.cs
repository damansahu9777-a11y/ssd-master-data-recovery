using System.Windows;
using Microsoft.Win32;
using PartitionDataRecovery.DesktopApp.ViewModels;

namespace PartitionDataRecovery.DesktopApp.Views;

public partial class MainWindow : Window
{
    private readonly MainViewModel _viewModel;

    public MainWindow(MainViewModel viewModel)
    {
        InitializeComponent();
        _viewModel = viewModel;
        DataContext = _viewModel;
        _viewModel.ThemeChanged += (_, theme) =>
        {
            if (Application.Current is App app)
            {
                app.ApplyTheme(theme);
            }
        };
    }

    private async void OnOpenDiskImageClicked(object sender, RoutedEventArgs e)
    {
        var dlg = new OpenFileDialog
        {
            Title = "Open Raw Disk Image (Strictly Read-Only)",
            Filter = "Disk Images (*.img;*.dd;*.raw;*.bin)|*.img;*.dd;*.raw;*.bin|All Files (*.*)|*.*"
        };
        if (dlg.ShowDialog(this) == true)
        {
            await _viewModel.InspectImageAsync(dlg.FileName).ConfigureAwait(true);
        }
    }
}
