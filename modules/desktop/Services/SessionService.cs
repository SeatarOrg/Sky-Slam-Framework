using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using Zhuiguang.Models;
using Zhuiguang.Rendering;
using Json = System.Collections.Generic.Dictionary<string, object>;

namespace Zhuiguang.Services
{
    // Owns the JSON contract, including capability negotiation and per-session resources.
    internal sealed class SessionService : IDisposable
    {
        private readonly IFrameworkClient client;
        private string sessionId, mapId;
        private OverlayController overlays;
        private bool negotiating;
        internal bool ClientRendering { get; private set; }
        internal bool HasOverlay => overlays != null;
        internal bool Active => sessionId != null;
        internal event Action Ready;
        internal event Action<string> Disconnected;
        internal event Action<string, string> RequestFailed;
        internal event Action<string> StateChanged;
        internal event Action<string> ViewChanged;
        internal event Action<string> Progress;
        internal event Action<string, bool> TaskStarted;
        internal event Action<bool> TaskEnded;
        internal event Action<string, string, bool> Error;
        internal event Action Stopped;

        internal SessionService(IFrameworkClient client)
        {
            this.client = client;
            client.EventReceived += Receive;
            client.RequestFailed += OnRequestFailed;
            client.Failed += OnFailure;
            client.Exited += OnExit;
        }

        internal void Connect()
        {
            if (client.IsStarted) return;
            negotiating = true;
            try { client.Start(); }
            catch (Exception ex) { Disconnect("连接失败 · " + ex.Message); }
        }

        private void Disconnect(string message)
        {
            negotiating = false;
            Reset();
            ClientRendering = false;
            client.Shutdown();
            Disconnected?.Invoke(message);
        }

        private void OnFailure(string message)
        {
            if (negotiating) Disconnect(message);
            else RequestFailed?.Invoke(null, message);
        }

        private void OnExit(int code) => Disconnect("框架已退出（" + code + "），点击重新连接");

        private void OnRequestFailed(Json error)
        {
            if (negotiating) { Disconnect((string)error["message"]); return; }
            var code = (string)error["code"];
            if (code == "SESSION_NOT_RUNNING" || code == "SESSION_MISMATCH") Reset();
            RequestFailed?.Invoke(code, (string)error["message"]);
        }

        internal void ListMaps(Action<List<MapInfo>> done)
        {
            client.Send("map.list", null, data =>
            {
                var maps = new List<MapInfo>();
                foreach (Json item in (IList)data["maps"])
                {
                    var modes = (IList)item["modes"];
                    maps.Add(new MapInfo((string)item["id"], (string)item["name"],
                        modes.Contains("navigation"), modes.Contains("observe")));
                }
                done(maps);
            });
        }

        internal void ListWindows(bool navigation, Action<List<WindowInfo>> done)
        {
            client.Send("window.list", null, data =>
            {
                var windows = new List<WindowInfo>();
                foreach (Json item in (IList)data["windows"])
                {
                    if (navigation && (string)item["class_name"] != "TgcMainWindow") continue;
                    var title = $"{item["title"]}  ·  {item["width"]}×{item["height"]}";
                    windows.Add(new WindowInfo((string)item["window_id"], title, (bool)item["capturable"]));
                }
                done(windows);
            });
        }

        internal void Start(bool navigation, string map, string windowId, bool acrylic, Action done)
        {
            var display = new Json { { "acrylic", acrylic } };
            if (ClientRendering) display["renderer"] = "client";
            var p = new Json { { "mode", navigation ? "navigation" : "observe" },
                { "map_id", map }, { "display", display } };
            if (windowId != null) p["window_id"] = windowId;
            client.Send("session.start", p, result =>
            {
                CloseOverlay();
                sessionId = (string)result["session_id"];
                mapId = map;
                if (ClientRendering) overlays = new OverlayController(acrylic, navigation ? "导航" : "观测");
                done();
            });
        }

        internal void Stop() => client.Send("session.stop", new { session_id = sessionId });
        internal void Cancel(string taskId) => client.Send("task.cancel", new { session_id = sessionId, task_id = taskId });
        internal void SetView(string view) => client.Send("display.set_view", new { session_id = sessionId, view });
        internal void Configure(bool both, bool logs, bool status) => overlays?.Configure(both, logs, status);
        internal void ShowStatus(string text) => overlays?.Status(text);

        internal void StartTask(string type, Action<string> done)
        {
            var id = sessionId;
            var p = new Json { { "session_id", id }, { "execution", new { wait_for_focus = true, timeout_ms = 10000 } } };
            if (type != "navigation") p["type"] = type;
            client.Send(type == "navigation" ? "navigation.start" : "calibration.start", p, result =>
            {
                if (id == sessionId) done((string)result["task_id"]);
            });
        }

        private void Receive(Json message)
        {
            var name = (string)message["event"];
            var data = (Json)message["data"];
            if (name == "system.ready")
            {
                if (!((string)data["protocol_version"]).StartsWith("1."))
                {
                    Disconnect("框架版本不兼容");
                    return;
                }
                client.Send("system.capabilities", null, caps =>
                {
                    var methods = (IList)caps["methods"];
                    if (!methods.Contains("session.start") || !methods.Contains("session.stop"))
                    {
                        Disconnect("框架缺少会话接口");
                        return;
                    }
                    var events = caps.ContainsKey("optional_events") ? (IList)caps["optional_events"] : new object[0];
                    ClientRendering = methods.Contains("map.resource") && caps.ContainsKey("renderers")
                        && ((IList)caps["renderers"]).Contains("client") && events.Contains("hloc.result")
                        && events.Contains("yolo.result") && events.Contains("window.geometry_changed");
                    var subscriptions = new List<object> {
                        new { @event = "navigation.progress", max_fps = 5 },
                        new { @event = "calibration.progress", max_fps = 2 } };
                    if (ClientRendering)
                    {
                        subscriptions.Add(new { @event = "hloc.result", max_fps = 15 });
                        subscriptions.Add(new { @event = "yolo.result", max_fps = 10 });
                        subscriptions.Add(new { @event = "window.geometry_changed", max_fps = 30 });
                        subscriptions.Add(new { @event = "log.message", max_fps = 10 });
                    }
                    client.Send("event.subscribe", new { subscriptions });
                    if (!negotiating) return;
                    negotiating = false;
                    Ready?.Invoke();
                });
                return;
            }
            if (message["session_id"] != null && (string)message["session_id"] != sessionId) return;
            // High-frequency streams go directly to the existing renderer, outside WPF bindings.
            switch (name)
            {
                case "window.changed":
                    if (overlays == null) return;
                    var current = overlays;
                    current.Attach((Json)data["window"]);
                    client.Send("map.resource", new { map_id = mapId }, resource => {
                        if (current == overlays) current.LoadCloud(Path.Combine(client.ProjectRoot, (string)resource["cloud_path"]));
                    });
                    return;
                case "window.geometry_changed": overlays?.Geometry(data); return;
                case "hloc.result": overlays?.Hloc(data); return;
                case "yolo.result": overlays?.Yolo(data); return;
                case "log.message": overlays?.Log((string)data["message"]); return;
                case "session.state_changed":
                    var state = (string)data["state"];
                    if (state == "stopping") CloseOverlay();
                    StateChanged?.Invoke(state);
                    break;
                case "model.warmup":
                    Progress?.Invoke($"{data["model"]} 预热 {data["current"]}/{data["total"]}，请保持游戏可见");
                    break;
                case "model.error": case "system.error": case "window.lost": case "task.failed":
                    if (name == "task.failed") overlays?.ClearLock();
                    if (name == "model.error")
                    {
                        if ((string)data["model"] == "yolo") overlays?.Yolo(null);
                        else overlays?.Hloc(null);
                    }
                    if (name == "window.lost") CloseOverlay();
                    Error?.Invoke(name, (string)((Json)data["error"])["message"], name == "system.error" && (bool)data["fatal"]);
                    break;
                case "session.stopped":
                    Reset();
                    Stopped?.Invoke();
                    break;
                case "display.changed":
                    var view = (string)data["view"];
                    overlays?.SetView(view);
                    ViewChanged?.Invoke(view);
                    break;
                case "task.waiting": case "task.started":
                    TaskStarted?.Invoke((string)((Json)data["task"])["task_id"], name == "task.waiting");
                    break;
                case "task.progress": case "calibration.progress":
                    Progress?.Invoke((string)data["message"]);
                    break;
                case "navigation.progress":
                    if (data["remaining_distance"] != null)
                        Progress?.Invoke($"第 {data["step"]} 步 · 剩余 {data["remaining_distance"]:0.00} 地图单位");
                    break;
                case "task.completed": case "task.cancelled":
                    overlays?.ClearLock();
                    TaskEnded?.Invoke(name == "task.completed");
                    break;
            }
        }

        private void CloseOverlay()
        {
            overlays?.Dispose();
            overlays = null;
        }

        private void Reset()
        {
            CloseOverlay();
            sessionId = mapId = null;
        }

        public void Dispose()
        {
            client.EventReceived -= Receive;
            client.RequestFailed -= OnRequestFailed;
            client.Failed -= OnFailure;
            client.Exited -= OnExit;
            Reset();
            client.Shutdown();
        }
    }
}
