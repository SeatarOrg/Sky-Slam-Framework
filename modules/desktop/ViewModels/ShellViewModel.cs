using System;
using Zhuiguang.Services;

namespace Zhuiguang.ViewModels
{
    internal enum ShellPage { Home, Maps, History, Settings }

    internal sealed class ShellViewModel : ObservableObject, IDisposable
    {
        private readonly SessionService session;
        private ShellPage page;
        public HomeViewModel Home { get; }
        public SettingsViewModel Settings { get; }
        public HistoryViewModel History { get; } = new HistoryViewModel();
        public MapViewModel Maps { get; }
        public RelayCommand OpenSettings { get; }
        public RelayCommand OpenHistory { get; }
        public RelayCommand OpenMaps { get; }
        public RelayCommand GoHome { get; }
        public RelayCommand Escape { get; }
        public ShellPage Page => page;
        public bool IsHome => page == ShellPage.Home;
        public bool IsDetail => !IsHome;
        public bool IsMaps => page == ShellPage.Maps;
        public bool IsSettings => page == ShellPage.Settings;
        public bool IsHistory => page == ShellPage.History;
        public string PageTitle => IsMaps ? "地图" : IsSettings ? "设置" : IsHistory ? "预览记录" : "";

        internal ShellViewModel(SessionService session, bool motion)
        {
            this.session = session;
            Settings = new SettingsViewModel(motion);
            Maps = new MapViewModel(session);
            Home = new HomeViewModel(session, Maps, Settings, History);
            Maps.SelectedMapChanged += () => Show(ShellPage.Home);
            OpenSettings = new RelayCommand(() => Show(ShellPage.Settings));
            OpenHistory = new RelayCommand(() => Show(ShellPage.History));
            GoHome = new RelayCommand(() => Show(ShellPage.Home));
            OpenMaps = new RelayCommand(() => { Maps.Load(); Show(ShellPage.Maps); }, () => Home.CanChooseMap);
            Home.PropertyChanged += (sender, args) =>
            {
                if (args.PropertyName == nameof(Home.CanChooseMap)) OpenMaps.Refresh();
            };
            Escape = new RelayCommand(() =>
            {
                if (!IsHome) Show(ShellPage.Home);
                else Home.CancelOrStop();
            });
        }

        private void Show(ShellPage next)
        {
            if (!Set(ref page, next, nameof(Page))) return;
            Notify(nameof(IsHome));
            Notify(nameof(IsDetail));
            Notify(nameof(IsMaps));
            Notify(nameof(IsSettings));
            Notify(nameof(IsHistory));
            Notify(nameof(PageTitle));
        }

        public void Dispose() => session.Dispose();
    }
}
