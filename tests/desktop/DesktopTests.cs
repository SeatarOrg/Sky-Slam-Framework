using System;
using System.Collections.Generic;
using System.Reflection;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Media;
using System.Windows.Threading;
using Zhuiguang.Services;
using Zhuiguang.ViewModels;
using Json = System.Collections.Generic.Dictionary<string, object>;

namespace Zhuiguang.Tests
{
    // Only the transport is fake. Exercise the compiled XAML, commands and session adapter together.
    internal sealed class FakeClient : IFrameworkClient
    {
        private readonly JavaScriptSerializer json = new JavaScriptSerializer();
        private readonly Queue<Tuple<string, Json, Action<Json>>> requests = new Queue<Tuple<string, Json, Action<Json>>>();
        public event Action<Json> EventReceived;
        public event Action<Json> RequestFailed;
        public event Action<string> Failed;
        public event Action<int> Exited;
        public bool IsStarted { get; private set; }
        public string ProjectRoot => AppDomain.CurrentDomain.BaseDirectory;
        public void Start() { IsStarted = true; }
        public void Shutdown() { IsStarted = false; requests.Clear(); }
        private Json Pack(object payload) => json.Deserialize<Json>(json.Serialize(payload));
        public void Send(string method, object parameters = null, Action<Json> done = null)
        {
            if (!IsStarted) { Failed?.Invoke("disconnected"); return; }
            requests.Enqueue(Tuple.Create(method, Pack(parameters ?? new object()), done));
        }
        internal void Emit(string name, object data, string id = "s") =>
            EventReceived(Pack(new { @event = name, data, session_id = id }));
        internal Json Expect(string method, object result = null, string error = null)
        {
            var call = requests.Dequeue();
            if (call.Item1 != method) throw new Exception("Expected " + method + ", got " + call.Item1);
            if (error != null) RequestFailed(Pack(new { code = error, message = "test" }));
            else call.Item3?.Invoke(Pack(result ?? new object()));
            return call.Item2;
        }
        internal void Disconnect() { Shutdown(); Exited(1); }
    }

    internal static class DesktopTests
    {
        private static readonly FakeClient Api = new FakeClient();
        private static Shell shell;
        private static ShellViewModel vm;
        private static readonly object Catalog = new { maps = new[] {
            new { id = "yu_jing", name = "遇境", modes = new[] { "navigation", "observe" } },
            new { id = "second", name = "地图二", modes = new[] { "observe" } }
        } };

        private static void Check(bool ok, string label)
        {
            if (!ok) throw new InvalidOperationException(label);
        }

        private static void Click(ButtonBase button)
        {
            Check(button.IsEnabled, "Disabled " + button.Name);
            button.GetType().GetMethod("OnClick", BindingFlags.Instance | BindingFlags.NonPublic).Invoke(button, null);
        }

        private static void Layout()
        {
            shell.Frame.Measure(new Size(590, 444));
            shell.Frame.Arrange(new Rect(0, 0, 590, 444));
            shell.Frame.UpdateLayout();
            shell.Dispatcher.Invoke(() => { }, DispatcherPriority.ApplicationIdle);
        }

        private static void CheckPage(UserControl expected, string title)
        {
            foreach (var view in new UserControl[] { shell.Home, shell.Maps, shell.History, shell.Settings })
                Check(view.Visibility == (view == expected ? Visibility.Visible : Visibility.Collapsed), view.Name + " visibility");
            Check(shell.Detail.Visibility == (expected == shell.Home ? Visibility.Collapsed : Visibility.Visible) &&
                  shell.PageTitle.Text == title, "page header " + title);
        }

        private static void Connect(bool modern)
        {
            Click(shell.Home.Start);
            Check(Api.IsStarted && !shell.Home.Start.IsEnabled && !shell.Home.MapTab.IsEnabled, "connecting");
            Api.Emit("system.ready", new { protocol_version = modern ? "1.1" : "1.0" }, null);
            Api.Expect("system.capabilities", new {
                methods = modern ? new[] { "session.start", "session.stop", "map.resource" } : new[] { "session.start", "session.stop" },
                optional_events = new[] { "hloc.result", "yolo.result", "window.geometry_changed" },
                renderers = new[] { "client" }
            });
            var subscriptions = (System.Collections.IList)Api.Expect("event.subscribe")["subscriptions"];
            Check(subscriptions.Count == (modern ? 6 : 2), "subscription count");
            Api.Expect("map.list", Catalog);
            Check(shell.Home.MapTab.IsEnabled && vm.Home.Connected && shell.Home.StatusText.Text == "准备就绪", "handshake");
        }

        private static Button MapButton(int index)
        {
            var container = shell.Maps.MapChoices.ItemContainerGenerator.ContainerFromIndex(index);
            return (Button)VisualTreeHelper.GetChild(container, 0);
        }

        private static void ChooseMapAndWindow()
        {
            Click(shell.Home.MapTab);
            Api.Expect("map.list", Catalog);
            Layout();
            CheckPage(shell.Maps, "地图");
            Check(!MapButton(1).IsEnabled && vm.IsMaps, "navigation map restrictions");
            vm.Escape.Execute(null);
            Click(shell.Home.Observe);
            Check(shell.Home.Observe.IsChecked == true && shell.Home.Navigate.IsChecked == false &&
                  shell.Home.StartText.Text == "启动观测" && Grid.GetColumn(shell.Home.Selection) == 1, "observe mode");
            Click(shell.Home.MapTab);
            Api.Expect("map.list", Catalog);
            Layout();
            Click(MapButton(1));
            Check(vm.IsHome && shell.Home.MapName.Text == "地图二", "map selection");
            Click(shell.Home.Start);
            Api.Expect("session.start", error: "WINDOW_NOT_FOUND");
            Api.Expect("window.list", new { windows = new[] {
                new { class_name = "Test", window_id = "a", title = "Preview", width = 1920, height = 1080, capturable = true },
                new { class_name = "Test", window_id = "b", title = "Hidden", width = 10, height = 20, capturable = false }
            } });
            Check(shell.Home.WindowPicker.Visibility == Visibility.Visible && shell.Home.WindowList.Items.Count == 2, "picker");
            shell.Home.WindowList.SelectedIndex = 0;
            Check(vm.Home.SelectedWindow.Id == "a" && !vm.Home.Windows[1].Capturable, "window binding");
            Click(shell.Home.Start);
            var p = Api.Expect("session.start", new { session_id = "s" });
            Check((string)p["map_id"] == "second" && (string)p["mode"] == "observe" && (string)p["window_id"] == "a" &&
                  (string)((Json)p["display"])["renderer"] == "client", "client session parameters");
            Check(shell.Home.StartText.Text == "停止运行" && !shell.Home.MapTab.IsEnabled && vm.Home.Preview, "preview");
            Api.Emit("session.state_changed", new { state = "running" }, "stale");
            Check(!vm.Home.ShowActions, "stale event");
            Api.Emit("session.state_changed", new { state = "running" });
            Check(shell.Home.Actions.Visibility == Visibility.Visible && shell.Home.Movement.Visibility == Visibility.Collapsed, "observation actions");
        }

        private static void TestSettingsScroll()
        {
            Layout();
            var scroll = shell.Settings.SettingsScroll;
            var bar = (ScrollBar)scroll.Template.FindName("PART_VerticalScrollBar", scroll);
            var track = (Track)bar.Template.FindName("PART_Track", bar);
            var thumb = track.Thumb;
            var grip = (Border)thumb.Template.FindName("Grip", thumb);
            Check(scroll.ScrollableHeight > 0 && grip.Width == 3 && grip.CornerRadius.TopLeft == 1.5 &&
                  thumb.ActualWidth > grip.ActualWidth, "slim rounded settings scrollbar with wide drag target");
            Click(track.IncreaseRepeatButton);
            Layout();
            Check(scroll.VerticalOffset > 0, "settings page down");
            Click(track.DecreaseRepeatButton);
            Layout();
            Check(scroll.VerticalOffset == 0, "settings page up");
        }

        private static void TestActions()
        {
            Click(shell.SettingsTab);
            CheckPage(shell.Settings, "设置");
            TestSettingsScroll();
            Click(shell.Settings.BothViews);
            Click(shell.Settings.Pin);
            Check(shell.Topmost && vm.Settings.BothViews, "settings binding");
            Click(shell.HomeTab);
            Check((string)shell.Home.ChangeView.Content == "单视图", "both views");
            Click(shell.Home.ChangeView);
            Check(shell.Settings.BothViews.IsChecked == false, "single view");
            Click(shell.Home.ChangeView);
            Check((string)Api.Expect("display.set_view")["view"] == "yolo", "view request");
            Api.Emit("display.changed", new { view = "yolo" });
            Check((string)shell.Home.ChangeView.Content == "点云", "view event");
            Click(shell.Home.Distance);
            var task = Api.Expect("calibration.start", new { task_id = "t" });
            Check((string)task["type"] == "camera" && (int)((Json)task["execution"])["timeout_ms"] == 10000, "camera request");
            Api.Emit("task.waiting", new { task = new { task_id = "t" } });
            Click(shell.LogTab);
            CheckPage(shell.History, "预览记录");
            Check(shell.History.LogList.Items.Count == 2 && shell.History.EmptyHistory.Visibility == Visibility.Collapsed, "history");
            vm.Escape.Execute(null);
            CheckPage(shell.Home, "");
            Check(vm.IsHome && vm.Home.HasTask && shell.Home.CancelTask.Visibility == Visibility.Visible, "escape page first");
            vm.Escape.Execute(null);
            Check((string)Api.Expect("task.cancel")["task_id"] == "t", "escape cancels task");
            Api.Emit("task.cancelled", new { });
            Check(!vm.Home.HasTask && vm.History.Entries[0].Description == "任务已取消", "task cancelled");
            Click(shell.Home.Navigate);
            Api.Expect("session.stop");
            Api.Emit("session.stopped", new { });
            Check(vm.Home.IsNavigation && shell.Home.MapName.Text == "遇境" && shell.Home.MapTab.IsEnabled, "mode reset");
            Api.Disconnect();
            Check(!vm.Home.Connected && shell.Home.StartText.Text == "重新连接", "disconnect");
        }

        private static void TestFallback()
        {
            Connect(false);
            Click(shell.Home.Start);
            var p = Api.Expect("session.start", new { session_id = "s" });
            Check(!((Json)p["display"]).ContainsKey("renderer") && !p.ContainsKey("window_id"), "legacy renderer");
            Api.Emit("session.state_changed", new { state = "degraded" });
            Click(shell.Home.Distance);
            Check((string)Api.Expect("calibration.start", new { task_id = "1" })["type"] == "distance", "distance");
            Api.Emit("task.completed", new { });
            Click(shell.Home.Movement);
            Check((string)Api.Expect("calibration.start", new { task_id = "2" })["type"] == "movement", "movement");
            Api.Emit("task.failed", new { error = new { message = "failed" } });
            Click(shell.Home.NavigateTask);
            Check(!Api.Expect("navigation.start", new { task_id = "3" }).ContainsKey("type"), "navigation");
            Api.Emit("navigation.progress", new { step = 3, remaining_distance = 12.25 });
            Check(shell.Home.StatusText.Text.Contains("第 3 步"), "progress binding");
            Api.Emit("task.completed", new { });
            vm.Escape.Execute(null);
            Api.Expect("session.stop");
            Api.Emit("session.stopped", new { });
            Check(!vm.Home.Preview && shell.Home.StartText.Text == "启动导航", "escape stops session");
        }

        private static void TestHistoryScroll()
        {
            Click(shell.LogTab);
            for (int i = 0; i < 20; i++) vm.History.Add("记录 " + i);
            Layout();
            var scroll = shell.History.LogScroll;
            scroll.ScrollToBottom();
            Layout();
            Check(scroll.VerticalOffset > 0, "history can scroll");
            vm.History.Add("最新记录");
            Layout();
            Check(scroll.VerticalOffset == 0, "new history entry scrolls to top");
        }

        [STAThread]
        private static int Main()
        {
            var app = new App();
            app.InitializeComponent();
            app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
            try
            {
                shell = new Shell(Api);
                vm = (ShellViewModel)shell.DataContext;
                vm.Settings.Motion = false;
                Layout();
                Connect(true);
                ChooseMapAndWindow();
                TestActions();
                Click(shell.Home.Start);
                Api.Emit("system.ready", new { protocol_version = "1.1" }, null);
                Api.Expect("system.capabilities", error: "NOT_AVAILABLE");
                Check(!Api.IsStarted && shell.Home.Start.IsEnabled && !vm.Home.Connected, "retry negotiation");
                TestFallback();
                TestHistoryScroll();
                Console.WriteLine("OK page visibility, settings scrollbar, history scroll, MVVM bindings, maps, windows, tasks, settings, reconnect and legacy renderer");
                return 0;
            }
            catch (Exception e) { Console.Error.WriteLine(e); return 1; }
            finally { vm?.Dispose(); app.Shutdown(); }
        }
    }
}
