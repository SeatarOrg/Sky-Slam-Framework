using System;
using System.ComponentModel;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Media;
using Zhuiguang.Interop;
using Zhuiguang.Services;
using Zhuiguang.ViewModels;

namespace Zhuiguang
{
    public partial class Shell : Window
    {
        private readonly ShellViewModel model;
        private bool Animated => model.Settings.Motion;

        public Shell() : this(new FrameworkClient(System.Windows.Threading.Dispatcher.CurrentDispatcher)) { }

        internal Shell(IFrameworkClient client)
        {
            model = new ShellViewModel(new SessionService(client), SystemParameters.ClientAreaAnimation);
            DataContext = model;
            InitializeComponent();
            Width = Math.Min(Width, SystemParameters.WorkArea.Width - 20);
            Height = Math.Min(Height, SystemParameters.WorkArea.Height - 20);
            model.PropertyChanged += (s, e) =>
            {
                if (e.PropertyName == nameof(model.Page)) EnterPage();
            };
            model.Settings.PropertyChanged += (s, e) =>
            {
                if (e.PropertyName == nameof(model.Settings.Motion) && !Animated) EnterPage();
                if (e.PropertyName == nameof(model.Settings.Acrylic)) UpdateGlass();
            };
        }

        private void OnLoaded(object sender, RoutedEventArgs e)
        {
            if (DesignerProperties.GetIsInDesignMode(this)) return;
            EnterPage();
            model.Home.Connect();
        }

        private void OnKeyDown(object sender, KeyEventArgs e)
        {
            if (e.Key == Key.Escape) model.Escape.Execute(null);
        }

        private void EnterPage()
        {
            Workspace.BeginAnimation(OpacityProperty, Animated ? Transitions.Create(0, 1, 230) : null);
            PageShift.BeginAnimation(TranslateTransform.YProperty, Animated ? Transitions.Create(8, 0, 250) : null);
        }

        private void OnSourceInitialized(object sender, EventArgs e) => UpdateGlass();

        private void UpdateGlass()
        {
            var source = PresentationSource.FromVisual(this) as HwndSource;
            if (source == null || DesignerProperties.GetIsInDesignMode(this)) return;
            bool enabled = model.Settings.Acrylic;
            bool active = WindowEffects.SetAcrylic(source.Handle, enabled) && enabled;
            WindowEffects.RoundCorners(source.Handle);

            // Let the compositor supply the backdrop. Extending glass over the client area obscures it.
            var fallback = (SolidColorBrush)FindResource("Panel");
            source.CompositionTarget.BackgroundColor = active ? Colors.Transparent : fallback.Color;
            Background = active ? Brushes.Transparent : fallback;
            if (enabled && !active) model.Settings.DisableAcrylic();
        }

        private void MinimizeWindow(object sender, RoutedEventArgs e) => SystemCommands.MinimizeWindow(this);
        private void ExitWindow(object sender, RoutedEventArgs e) => Application.Current.Shutdown();

        protected override void OnClosing(CancelEventArgs e)
        {
            model.Dispose();
            base.OnClosing(e);
        }

        protected override void OnClosed(EventArgs e)
        {
            base.OnClosed(e);
            if (Application.Current != null && Application.Current.MainWindow == this)
                Application.Current.Shutdown(0);
        }

        private void ResizeWindow(object sender, RoutedEventArgs e)
        {
            if (WindowState == WindowState.Maximized) SystemCommands.RestoreWindow(this);
            else SystemCommands.MaximizeWindow(this);
        }

        private void OnStateChanged(object sender, EventArgs e)
        {
            bool maximized = WindowState == WindowState.Maximized;
            Frame.Margin = maximized ? SystemParameters.WindowResizeBorderThickness : new Thickness(0);
            SizeButton.ToolTip = maximized ? "还原" : "最大化";
            AutomationProperties.SetName(SizeButton, (string)SizeButton.ToolTip);
            MaxIcon.Data = Geometry.Parse(maximized ? "M0,3 H9 V12 H0 Z M3,3 V0 H12 V9 H9" : "M0,0 H11 V11 H0 Z");
        }
    }
}
