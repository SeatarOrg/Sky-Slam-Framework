using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Threading;
using Microsoft.Win32.SafeHandles;
using Zhuiguang.Interop;
using Json = System.Collections.Generic.Dictionary<string, object>;

namespace Zhuiguang.Services
{
    internal interface IFrameworkClient
    {
        event Action<Json> EventReceived;
        event Action<Json> RequestFailed;
        event Action<string> Failed;
        event Action<int> Exited;
        bool IsStarted { get; }
        string ProjectRoot { get; }
        void Start();
        void Send(string method, object parameters = null, Action<Json> done = null);
        void Shutdown();
    }

    // All messages and response callbacks run on the owning UI dispatcher.
    internal sealed class FrameworkClient : IFrameworkClient
    {
        private readonly Dispatcher dispatcher;
        private Process liveProcess;
        private SafeFileHandle workflowJob;
        private int sequence;

        public event Action<Json> EventReceived;
        public event Action<Json> RequestFailed;
        public event Action<string> Failed;
        public event Action<int> Exited;

        internal FrameworkClient(Dispatcher dispatcher)
        {
            this.dispatcher = dispatcher;
        }

        public bool IsStarted => liveProcess != null;

        public string ProjectRoot
        {
            get
            {
                var directory = new DirectoryInfo(AppDomain.CurrentDomain.BaseDirectory);
                while (directory != null)
                {
                    if (File.Exists(Path.Combine(directory.FullName, "tools", "ui_api.py")))
                        return directory.FullName;
                    directory = directory.Parent;
                }
                return Directory.GetCurrentDirectory();
            }
        }

        private readonly JavaScriptSerializer json = new JavaScriptSerializer();
        private readonly Dictionary<string, Action<Json>> pending = new Dictionary<string, Action<Json>>();

        public void Start()
        {
            if (IsStarted) return;
            var process = new Process();
            try
            {
                var root = ProjectRoot;
                if (!File.Exists(Path.Combine(root, "tools", "ui_api.py")))
                    throw new FileNotFoundException("找不到框架 JSON 入口");
                process.StartInfo = new ProcessStartInfo
                {
                    FileName = Environment.GetEnvironmentVariable("ComSpec") ?? "cmd.exe",
                    Arguments = "/d /c conda run --no-capture-output -n sky-capture python -X utf8 -u -m tools.ui_api",
                    WorkingDirectory = root, UseShellExecute = false, CreateNoWindow = true,
                    RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
                    StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
                };
                process.EnableRaisingEvents = true;
                process.OutputDataReceived += (sender, e) =>
                {
                    if (!string.IsNullOrWhiteSpace(e.Data)) dispatcher.BeginInvoke(new Action(() =>
                    {
                        if (process != liveProcess) return;
                        try { Receive(json.Deserialize<Json>(e.Data)); }
                        catch (Exception ex) { Failed?.Invoke("框架消息无效 · " + ex.Message); }
                    }));
                };
                process.ErrorDataReceived += (sender, e) =>
                {
                    if (!string.IsNullOrWhiteSpace(e.Data)) Debug.WriteLine(e.Data);
                };
                process.Exited += (sender, e) => dispatcher.BeginInvoke(new Action(() =>
                {
                    if (process != liveProcess) return;
                    var code = process.ExitCode;
                    ReleaseProcess(process);
                    Exited?.Invoke(code);
                }));
                if (!process.Start()) throw new InvalidOperationException("无法启动框架");
                liveProcess = process;
                workflowJob = ProcessJob.TryAttach(process.Handle);
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
            }
            catch
            {
                if (liveProcess == null) process.Dispose();
                else Shutdown();
                throw;
            }
        }

        public void Send(string method, object parameters = null, Action<Json> done = null)
        {
            if (liveProcess == null) return;
            var id = (++sequence).ToString();
            if (done != null) pending[id] = done;
            try
            {
                var request = new { type = "request", id, method, @params = parameters ?? new object() };
                var bytes = Encoding.UTF8.GetBytes(json.Serialize(request) + "\n");
                var input = liveProcess.StandardInput.BaseStream;
                input.Write(bytes, 0, bytes.Length);
                input.Flush();
            }
            catch (Exception ex)
            {
                pending.Remove(id);
                if (method != "system.shutdown") Failed?.Invoke("框架连接中断 · " + ex.Message);
            }
        }

        private void Receive(Json message)
        {
            if ((string)message["type"] != "response")
            {
                EventReceived?.Invoke(message);
                return;
            }

            var id = (string)message["id"];
            Action<Json> done = null;
            if (id != null)
            {
                pending.TryGetValue(id, out done);
                pending.Remove(id);
            }
            if ((bool)message["success"]) done?.Invoke((Json)message["result"]);
            else RequestFailed?.Invoke((Json)message["error"]);
        }

        public void Shutdown()
        {
            var process = liveProcess;
            if (process == null) return;
            try
            {
                if (!process.HasExited)
                {
                    Send("system.shutdown");
                    process.StandardInput.Close();
                    if (!process.WaitForExit(6000) && workflowJob == null)
                    {
                        using (var killer = Process.Start(new ProcessStartInfo("taskkill.exe", "/PID " + process.Id + " /T /F")
                            { UseShellExecute = false, CreateNoWindow = true })) killer?.WaitForExit(2000);
                    }
                }
            }
            catch (Exception error) { Debug.WriteLine(error); }
            finally
            {
                ReleaseProcess(process);
            }
        }

        private void ReleaseProcess(Process process)
        {
            liveProcess = null;
            pending.Clear();
            workflowJob?.Dispose();
            workflowJob = null;
            process.Dispose();
        }
    }
}
