using System;
using System.Collections;
using System.Collections.Generic;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Threading;
using Json = System.Collections.Generic.Dictionary<string, object>;

namespace Zhuiguang.Rendering
{
    // One client-owned set of windows per session. Geometry and both data streams are independent.
    internal sealed class OverlayController : IDisposable
    {
        private readonly GameLayer map, boxes, count, console, status;
        private readonly CloudView cloud = new CloudView();
        private readonly DetectionView detections = new DetectionView();
        private readonly TextBlock mapInfo = Text("正在读取点云…",13.33), badge = Text("YOLO · 等待检测",14);
        private readonly TextBlock detail = Text("等待模型加载",14), lines = Text("",14);
        private readonly Queue<string> history = new Queue<string>();
        private readonly CancellationTokenSource loading = new CancellationTokenSource();
        private readonly DispatcherTimer timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(33) };
        private IntPtr game;
        private int x, y, width, height, dpi = 96;
        private double offsetX = 20, offsetY = 20;
        private bool visible, both, logs, info, closed, loaded, hidden;
        private string view = "hloc", fix = "等待 HLoc 定位";
        private long poseUntil, boxesUntil, lockUntil;
        private static long Now => DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();

        private static TextBlock Text(string text, double size) => new TextBlock {
            Text = text, FontSize = size, VerticalAlignment = VerticalAlignment.Center,
            TextTrimming = TextTrimming.CharacterEllipsis };

        private static Brush BrushOf(string key) => (Brush)Application.Current.FindResource(key);
        private static readonly Brush Edge = new SolidColorBrush(Color.FromRgb(202,219,239));

        private static GameLayer Panel(string title, FrameworkElement body, bool acrylic, bool isMap = false)
        {
            var background = ((SolidColorBrush)BrushOf("Panel")).Color;
            background.A = acrylic ? (byte)174 : (byte)212;
            var border = new Border { CornerRadius = (CornerRadius)Application.Current.FindResource("WindowCorners"),
                BorderBrush = Edge, BorderThickness = new Thickness(1),
                Background = new SolidColorBrush(background), Child = body };
            return new GameLayer(title,border,interactive: isMap);
        }

        private static Grid Card(string title, TextBlock body, bool isConsole = false)
        {
            var layout = new Grid();
            layout.Children.Add(new Border { Background = BrushOf("Blue"), Width = 4,
                HorizontalAlignment = HorizontalAlignment.Left, Margin = new Thickness(-1,15,0,15) });
            var heading = Text(title,isConsole ? 15 : 16);
            heading.FontWeight = FontWeights.SemiBold;
            heading.VerticalAlignment = VerticalAlignment.Top;
            heading.Margin = new Thickness(17,isConsole ? 10 : 12,17,0);
            layout.Children.Add(heading);
            if (isConsole)
            {
                var subtitle = Text("运行输出",13);
                subtitle.Foreground = BrushOf("Muted");
                subtitle.HorizontalAlignment = HorizontalAlignment.Right;
                subtitle.VerticalAlignment = VerticalAlignment.Top;
                subtitle.Margin = new Thickness(0,11,17,0);
                layout.Children.Add(subtitle);
                layout.Children.Add(new Border { Background = Edge, Height = 1, VerticalAlignment = VerticalAlignment.Top,
                    Margin = new Thickness(17,39,17,0) });
            }
            else body.Foreground = BrushOf("Muted");
            body.VerticalAlignment = VerticalAlignment.Top;
            body.Margin = new Thickness(17,isConsole ? 45 : 43,17,7);
            layout.Children.Add(body);
            return layout;
        }

        internal OverlayController(bool acrylic, string mode)
        {
            var layout = new DockPanel();
            var bar = new DockPanel { Height = 52, Margin = new Thickness(10,0,10,0), Background = Brushes.Transparent,
                Cursor = System.Windows.Input.Cursors.SizeAll };
            var control = new SolidColorBrush(Color.FromRgb(232,240,252));
            var title = Text("追光  ·  HLoc 点云",14.67);
            title.FontWeight = FontWeights.Bold;
            bar.Children.Add(new Border { Background = control, Padding = new Thickness(10,0,10,0),
                CornerRadius = (CornerRadius)Application.Current.FindResource("WindowCorners"), Height = 32, Child = title });
            var close = new Button { Content = "×", Background = control, Foreground = BrushOf("Muted"),
                FontFamily = new FontFamily("Segoe UI"), FontSize = 20, Style = (Style)Application.Current.FindResource("Caption"),
                ToolTip = "隐藏点云，切换视图可恢复" };
            close.Click += (s,e) => { hidden = true; Place(); };
            DockPanel.SetDock(close,Dock.Right);
            bar.Children.Add(close);
            mapInfo.TextAlignment = TextAlignment.Right;
            mapInfo.Foreground = new SolidColorBrush(Color.FromRgb(23,91,201));
            mapInfo.Margin = new Thickness(10,0,10,0);
            bar.Children.Add(mapInfo);
            DockPanel.SetDock(bar,Dock.Top);
            layout.Children.Add(bar);
            cloud.Margin = new Thickness(10,0,10,10);
            layout.Children.Add(cloud);
            map = Panel("HLoc 点云",layout,acrylic,isMap: true);
            Point anchor = new Point();
            bar.MouseLeftButtonDown += (s,e) => { anchor = e.GetPosition(map); bar.CaptureMouse(); };
            bar.MouseLeftButtonUp += (s,e) => bar.ReleaseMouseCapture();
            bar.MouseMove += (s,e) => {
                if (!bar.IsMouseCaptured) return;
                var cursor = bar.PointToScreen(e.GetPosition(bar));
                offsetX = (cursor.X-x)*96/dpi-anchor.X;
                offsetY = (cursor.Y-y)*96/dpi-anchor.Y;
                Place();
            };
            boxes = new GameLayer("YOLO 检测框", detections);
            badge.FontWeight = FontWeights.SemiBold;
            var counter = new Grid();
            counter.Children.Add(new Border { Background = BrushOf("Blue"), Width = 3, Height = 12,
                HorizontalAlignment = HorizontalAlignment.Left, Margin = new Thickness(9,0,0,0) });
            counter.Children.Add(new Viewbox { Child = badge, Margin = new Thickness(19,0,5,0),
                StretchDirection = StretchDirection.DownOnly, HorizontalAlignment = HorizontalAlignment.Left });
            count = Panel("检测状态",counter,acrylic);
            lines.LineHeight = 20;
            lines.LineStackingStrategy = LineStackingStrategy.BlockLineHeight;
            console = Panel("控制台",Card("追光 · 控制台",lines,true),acrylic);
            detail.TextWrapping = TextWrapping.Wrap;
            status = Panel("运行状态",Card("追光 · " + mode,detail),acrylic);
            timer.Tick += Tick;
            timer.Start();
        }

        internal void Attach(Json window) { game = new IntPtr(Convert.ToInt64(window["hwnd"])); }

        internal void Geometry(Json data)
        {
            x = Convert.ToInt32(data["x"]); y = Convert.ToInt32(data["y"]);
            width = Convert.ToInt32(data["width"]); height = Convert.ToInt32(data["height"]);
            dpi = Math.Max(1,Convert.ToInt32(data["dpi"]));
            visible = (bool)data["visible"] && !(bool)data["minimized"];
            Place();
        }

        internal void Configure(bool simultaneous, bool showLogs, bool showStatus)
        {
            if (simultaneous != both) hidden = false;
            both = simultaneous; logs = showLogs; info = showStatus;
            Place();
        }

        internal void SetView(string next) { view = next; hidden = false; Place(); }
        internal void Status(string message) { detail.Text = message; }
        internal void Log(string message)
        {
            history.Enqueue(message.Replace('\r',' ').Replace('\n',' '));
            while (history.Count > 6) history.Dequeue();
            lines.Text = string.Join("\n", history);
        }

        private int Px(double n) => (int)Math.Round(n*dpi/96.0);

        private void Place()
        {
            if (closed || game == IntPtr.Zero) return;
            bool show = visible && width > 0 && height > 0 && GameLayer.IsWindowVisible(game) && !GameLayer.IsIconic(game);
            bool foreground = GameLayer.GetForegroundWindow() == game;
            bool yolo = both || view == "yolo", hloc = !hidden && (both || view == "hloc");
            var below = game;
            void Layer(GameLayer layer, bool enabled, int left, int top, int w, int h)
            {
                if (!show || !enabled || width < w || height < h)
                {
                    if (layer.IsVisible) layer.Hide();
                    return;
                }
                layer.Place(below,foreground,x+Math.Max(0,Math.Min(left,width-w)),y+Math.Max(0,Math.Min(top,height-h)),w,h);
                below = layer.Handle;
            }
            Layer(boxes,yolo,0,0,width,height);
            int margin = Px(18), gap = Px(12);
            int statusLeft = width - margin - Px(328);
            int badgeLeft = hloc ? width - margin - Px(166) : Px(12);
            int consoleTop = height - margin - Px(178);
            Layer(count,yolo,badgeLeft,hloc && info ? margin + Px(104) + gap : Px(12),Px(166),Px(30));
            Layer(console,logs,margin,consoleTop,Px(368),Px(178));

            // Keep the default map clear of the other cards at high DPI. Dragging is still unrestricted.
            int right = info ? statusLeft - gap : yolo ? badgeLeft - gap : width - margin;
            int bottom = logs ? consoleTop - gap : height - margin;
            int mapWidth = Math.Min(width, Math.Min(Px(520), Math.Max(Px(260), right - Px(20))));
            int mapHeight = Math.Min(height, Math.Min(Px(410), Math.Max(Px(160), bottom - Px(20))));
            Layer(map,hloc,Px(offsetX),Px(offsetY),mapWidth,mapHeight);
            Layer(status,info,statusLeft,margin,Px(328),Px(104));
        }

        internal void LoadCloud(string path)
        {
            var token = loading.Token;
            var dispatcher = cloud.Dispatcher;
            Task.Run(() => PointCloud.Load(path,token),token).ContinueWith(task => {
                var error = task.Exception?.GetBaseException();
                if (token.IsCancellationRequested || dispatcher.HasShutdownStarted) return;
                dispatcher.BeginInvoke(new Action(() => {
                    if (closed) return;
                    if (error != null)
                    {
                        mapInfo.Text = "点云加载失败";
                        Log(error.Message);
                        return;
                    }
                    cloud.SetCloud(task.Result);
                    loaded = true;
                    mapInfo.Text = fix;
                }));
            },TaskScheduler.Default);
        }

        internal void Hloc(Json data)
        {
            poseUntil = data == null ? 0 : Convert.ToInt64(data["captured_at_ms"]) + 1000;
            if (poseUntil <= Now) { data = null; poseUntil = 0; }
            cloud.Locate(data);
            fix = data == null ? "正在定位" : (bool)data["localized"] ?
                string.Format("已定位  ·  距离 {0:0.000}  ·  {1} 点",data["distance"],data["points"]) :
                data["orbit_error"] as string ?? (data["rotation_degrees"] == null ? "正在定位" :
                string.Format("等待转镜  ·  {0:0.0} / 70°",data["rotation_degrees"]));
            if (loaded) mapInfo.Text = fix;
        }

        internal void Yolo(Json data)
        {
            long captured = data == null ? 0 : Convert.ToInt64(data["captured_at_ms"]);
            boxesUntil = captured + 1000;
            if (boxesUntil <= Now) { data = null; boxesUntil = 0; }
            lockUntil = data == null ? 0 : captured + 350;
            int total = detections.Update(data, lockUntil > Now);
            badge.Text = data == null ? "YOLO · 等待检测" : $"YOLO · {total} 个目标";
        }

        internal void ClearLock()
        {
            lockUntil = 0;
            detections.ClearLock();
        }

        private void Tick(object sender, EventArgs e)
        {
            if (poseUntil != 0 && poseUntil <= Now) Hloc(null);
            if (boxesUntil != 0 && boxesUntil <= Now) Yolo(null);
            if (lockUntil != 0 && lockUntil <= Now) ClearLock();
            Place(); // Window stacking can change even when the client rectangle stays fixed.
        }

        public void Dispose()
        {
            if (closed) return;
            closed = true;
            timer.Stop();
            loading.Cancel();
            loading.Dispose();
            foreach (var layer in new[] {map,boxes,count,console,status}) layer.Release();
        }
    }
}
