using System.Collections.Generic;
using System.ComponentModel;
using Zhuiguang.Models;
using Zhuiguang.Services;

namespace Zhuiguang.ViewModels
{
    internal sealed class HomeViewModel : ObservableObject
    {
        private readonly SessionService session;
        private readonly MapViewModel maps;
        private readonly SettingsViewModel settings;
        private readonly HistoryViewModel history;
        private bool navigation = true, busy, running, preview, pickingWindow;
        private bool? connection;
        private string taskId, lastFailure, view = "hloc", status = "正在连接框架…";
        private WindowInfo selectedWindow;
        private List<WindowInfo> windows;
        private int windowRequest;

        public RelayCommand ToggleRun { get; }
        public RelayCommand RefreshWindows { get; }
        public RelayCommand Calibrate { get; }
        public RelayCommand CalibrateMovement { get; }
        public RelayCommand Navigate { get; }
        public RelayCommand Cancel { get; }
        public RelayCommand SwitchView { get; }
        public bool Connected => connection == true;
        public bool CanChooseMap => Connected && !preview && !busy;
        public bool CanEdit => !busy;
        public bool Preview => preview;
        public bool ShowActions => running && !busy;
        public bool CanStartTask => taskId == null;
        public bool ShowNavigation => CanStartTask && navigation;
        public bool HasTask => taskId != null;
        public bool PickingWindow => pickingWindow;
        public List<WindowInfo> Windows => windows;
        public WindowInfo SelectedWindow { get => selectedWindow; set => Set(ref selectedWindow, value); }
        public string Status => status;
        public string CalibrationLabel => navigation ? "测距" : "校准镜头";
        public string ViewLabel => session.HasOverlay && settings.BothViews ? "单视图" : view == "hloc" ? "检测框" : "点云";
        public string StartLabel => !Connected && busy ? "连接中…" : connection == false ? "重新连接" : preview ? "停止运行" : "启动" + Mode;
        private string Mode => navigation ? "导航" : "观测";

        // Radio buttons uncheck the previous choice first. Only the checked edge changes mode.
        public bool IsNavigation { get => navigation; set { if (value) ChangeMode(true); } }
        public bool IsObservation { get => !navigation; set { if (value) ChangeMode(false); } }

        internal HomeViewModel(SessionService session, MapViewModel maps, SettingsViewModel settings, HistoryViewModel history)
        {
            this.session = session;
            this.maps = maps;
            this.settings = settings;
            this.history = history;
            ToggleRun = new RelayCommand(Toggle, () => !busy);
            RefreshWindows = new RelayCommand(LoadWindows, () => CanChooseMap);
            Calibrate = new RelayCommand(() => StartTask(navigation ? "distance" : "camera"), () => ShowActions && CanStartTask);
            CalibrateMovement = new RelayCommand(() => StartTask("movement"), () => ShowActions && ShowNavigation);
            Navigate = new RelayCommand(() => StartTask("navigation"), () => ShowActions && ShowNavigation);
            Cancel = new RelayCommand(() => session.Cancel(taskId), () => HasTask && !busy);
            SwitchView = new RelayCommand(ChangeView, () => ShowActions);

            settings.PropertyChanged += SettingsChanged;
            session.Ready += () =>
            {
                connection = true;
                SetBusy(false);
                SetStatus("准备就绪");
                maps.Load();
            };
            session.Disconnected += message =>
            {
                connection = false;
                ResetSession();
                HidePicker();
                Fail(message);
            };
            session.RequestFailed += OnRequestFailed;
            session.StateChanged += OnStateChanged;
            session.Progress += SetStatus;
            session.ViewChanged += next => { view = next; Notify(nameof(ViewLabel)); };
            session.TaskStarted += (id, waiting) =>
            {
                SetTask(id);
                SetStatus(waiting ? "请在 10 秒内切回游戏，松开 WASD" : "任务已开始");
            };
            session.TaskEnded += completed =>
            {
                SetTask(null);
                SetStatus(completed ? "任务已完成" : "任务已取消");
                history.Add(Status);
            };
            session.Error += (name, message, fatal) =>
            {
                SetStatus(message);
                history.Add(message);
                if (fatal) lastFailure = message;
                if (name == "task.failed") SetTask(null);
                if (name == "window.lost") Notify(nameof(ViewLabel));
            };
            session.Stopped += () => { ResetSession(); SetStatus(lastFailure ?? "已停止，可再次启动"); };
        }

        internal void Connect()
        {
            if (busy || Connected) return;
            SetStatus("正在连接框架…");
            SetBusy(true);
            session.Connect();
        }

        private void SetStatus(string message)
        {
            if (Set(ref status, message, nameof(Status))) session.ShowStatus(message);
        }

        private void SetBusy(bool value)
        {
            busy = value;
            Notify(nameof(Connected));
            Notify(nameof(CanEdit));
            Notify(nameof(CanChooseMap));
            Notify(nameof(StartLabel));
            ToggleRun.Refresh();
            RefreshWindows.Refresh();
            RefreshActions();
        }

        private void RefreshActions()
        {
            Notify(nameof(ShowActions));
            Notify(nameof(CanStartTask));
            Notify(nameof(HasTask));
            Notify(nameof(ShowNavigation));
            Notify(nameof(ViewLabel));
            Calibrate.Refresh();
            CalibrateMovement.Refresh();
            Navigate.Refresh();
            Cancel.Refresh();
            SwitchView.Refresh();
        }

        private void ChangeMode(bool next)
        {
            if (busy || navigation == next) return;
            if (preview) Stop();
            navigation = next;
            HidePicker();
            maps.SetMode(navigation);
            Notify(nameof(IsNavigation));
            Notify(nameof(IsObservation));
            Notify(nameof(StartLabel));
            Notify(nameof(CalibrationLabel));
            RefreshActions();
        }

        private void HidePicker()
        {
            windowRequest++;
            SelectedWindow = null;
            Set(ref pickingWindow, false, nameof(PickingWindow));
        }

        private void LoadWindows()
        {
            if (!CanChooseMap) return;
            var request = ++windowRequest;
            Set(ref pickingWindow, true, nameof(PickingWindow));
            session.ListWindows(navigation, items =>
            {
                if (request != windowRequest || !CanChooseMap) return;
                SelectedWindow = null;
                Set(ref windows, items, nameof(Windows));
                SetStatus(items.Count == 0 ? "没有可选窗口，请打开游戏后刷新" : "请选择 1920×1080 窗口后启动");
            });
        }

        private void Toggle()
        {
            if (!Connected) { Connect(); return; }
            if (preview) { Stop(); return; }
            if (pickingWindow && SelectedWindow?.Capturable != true) { LoadWindows(); return; }
            SetBusy(true);
            lastFailure = null;
            SetStatus("正在检查窗口和地图…");
            session.Start(navigation, maps.Selected.Id, pickingWindow ? SelectedWindow.Id : null, settings.Acrylic, () =>
            {
                ApplyLayers();
                HidePicker();
                SetPreview(true);
                SetBusy(false);
                SetStatus("启动中，请切回光·遇");
            });
        }

        private void SetPreview(bool value)
        {
            if (Set(ref preview, value, nameof(Preview)))
                history.Add((value ? "启动" + Mode : "停止运行") + "  ·  " + maps.Selected.Name);
        }

        private void Stop()
        {
            if (busy || !session.Active) return;
            SetBusy(true);
            SetStatus("正在停止运行…");
            session.Stop();
        }

        internal void CancelOrStop()
        {
            if (HasTask) Cancel.Execute(null);
            else if (preview) Stop();
        }

        private void ResetSession()
        {
            running = false;
            taskId = null;
            view = "hloc";
            SetPreview(false);
            SetBusy(false);
        }

        private void OnStateChanged(string state)
        {
            running = state == "running" || state == "degraded";
            if (running) SetStatus(state == "running" ? "模型已就绪，运行中" : "部分功能不可用，请查看记录");
            if (state == "loading") SetStatus("正在加载地图和模型…");
            if (state == "stopping") SetBusy(true);
            else RefreshActions();
        }

        private void StartTask(string type) => session.StartTask(type, SetTask);
        private void SetTask(string id)
        {
            taskId = id;
            RefreshActions();
        }

        private void ChangeView()
        {
            if (session.HasOverlay && settings.BothViews) settings.BothViews = false;
            else session.SetView(view == "hloc" ? "yolo" : "hloc");
        }

        private void SettingsChanged(object sender, PropertyChangedEventArgs e)
        {
            if (e.PropertyName == nameof(settings.BothViews) || e.PropertyName == nameof(settings.ShowConsole) ||
                e.PropertyName == nameof(settings.ShowStatus)) ApplyLayers();
        }

        private void ApplyLayers()
        {
            session.Configure(settings.BothViews, settings.ShowConsole, settings.ShowStatus);
            Notify(nameof(ViewLabel));
        }

        private void Fail(string message)
        {
            SetBusy(false);
            SetStatus(message);
            history.Add(message);
        }

        private void OnRequestFailed(string code, string message)
        {
            string hint;
            switch (code)
            {
                case "MOVEMENT_NOT_CALIBRATED": hint = "请先完成综合校准，再启动导航"; break;
                case "MOVEMENT_NOT_IDLE": hint = "请松开 WASD 并保持角色站定"; break;
                case "TASK_BUSY": hint = "已有任务运行，请等待或取消"; break;
                case "MODEL_NOT_READY": hint = "请等待模型加载完成"; break;
                case "MODEL_LABEL_MISSING": hint = "检测模型缺少导航所需的类别"; break;
                default: hint = code == null ? message : message + " · " + code; break;
            }
            if (code == "SESSION_NOT_RUNNING" || code == "SESSION_MISMATCH") ResetSession();
            Fail(hint);
            if (code == "WINDOW_NOT_FOUND" || code == "WINDOW_NOT_CAPTURABLE" || code == "INVALID_RESOLUTION") LoadWindows();
        }
    }
}
