using System;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Net.Http;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace FlClashTray
{
    internal static class Program
    {
        [STAThread]
        private static int Main(string[] args)
        {
            bool check = args.Length == 1 && args[0] == "--self-check";
            bool silent = args.Length == 1 && args[0] == "--silent";
            if (args.Length != 0 && !silent && !check) return 2;
            try
            {
                if (check)
                {
                    LauncherFiles.ReadPort();
                    foreach (string file in new[] { "recorder.py", "collector.py", "flclash_config.py",
                        "storage.py", "web_server.py", "dashboard.html", "report.py" })
                        if (!File.Exists(Path.Combine(LauncherFiles.Root, file))) return 3;
                    return PythonInstall.Find() == null ? 4 : 0;
                }

                string name = LauncherFiles.InstanceName();
                using (EventWaitHandle open = new EventWaitHandle(false, EventResetMode.AutoReset, name + ".Open"))
                using (Mutex mutex = new Mutex(false, name))
                {
                    bool owner;
                    try { owner = mutex.WaitOne(0); }
                    catch (AbandonedMutexException) { owner = true; }
                    if (!owner)
                    {
                        if (!silent) open.Set();
                        return 0;
                    }
                    try
                    {
                        int port = LauncherFiles.ReadPort();
                        Application.EnableVisualStyles();
                        Application.SetCompatibleTextRenderingDefault(false);
                        Application.ThreadException += delegate(object sender, ThreadExceptionEventArgs e) {
                            LauncherFiles.Failure("托盘操作失败", e.Exception);
                        };
                        using (TrayWindow tray = new TrayWindow(port, silent, open, DesktopActions.Open))
                            Application.Run(tray);
                    }
                    finally { mutex.ReleaseMutex(); }
                }
                return 0;
            }
            catch (Exception error)
            {
                bool badPort = error is FormatException;
                if (!check)
                {
                    string message = badPort ? "请在 launcher.port 中填写 1 至 65535 的十进制端口号。"
                        : "无法启动托盘，请检查程序目录权限及运行文件。";
                    LauncherFiles.Failure(message, error);
                    if (!silent) MessageBox.Show(message, LauncherFiles.Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
                }
                return badPort ? 2 : 1;
            }
        }
    }

    [DataContract]
    internal sealed class RecorderStatus
    {
        [DataMember(Name = "state", IsRequired = true)] public string State { get; set; }
        [DataMember(Name = "active_connections")] public int? Active { get; set; }

        internal static async Task<string> ReadAsync(HttpClient http, string url)
        {
            byte[] bytes = await http.GetByteArrayAsync(url + "/api/status").ConfigureAwait(false);
            using (MemoryStream stream = new MemoryStream(bytes))
            {
                RecorderStatus status = (RecorderStatus)new DataContractJsonSerializer(typeof(RecorderStatus))
                    .ReadObject(stream);
                if (status != null && status.State == "connected" && status.Active >= 0)
                    return "状态：已连接（活跃 " + status.Active.Value.ToString(CultureInfo.InvariantCulture) + "）";
                if (status != null && status.State == "waiting_external_controller")
                    return "状态：等待外部控制器";
                return "状态：异常";
            }
        }
    }

    internal sealed class TrayWindow : Form
    {
        private readonly int port;
        private readonly string dashboard;
        private readonly Action<string> browser;
        private readonly NotifyIcon tray;
        private readonly Icon appIcon;
        private readonly Font bold;
        private readonly ToolStripMenuItem status, autoStart, restart;
        private readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer();
        private readonly HttpClient http = new HttpClient(new HttpClientHandler {
            UseProxy = false, Proxy = null, AllowAutoRedirect = false
        }) { Timeout = TimeSpan.FromMilliseconds(1500), MaxResponseContentBufferSize = 16384 };
        private readonly Stopwatch startup = new Stopwatch();
        private readonly RegisteredWaitHandle activation;
        private RecorderProcess child;
        private Task transition = Task.FromResult(0);
        private bool openPending, probing, closing, canClose, probeFailed;

        internal TrayWindow(int port, bool silent, EventWaitHandle open, Action<string> browser)
        {
            this.port = port;
            this.browser = browser;
            dashboard = "http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture);
            openPending = !silent;
            Text = LauncherFiles.Title;
            ShowInTaskbar = false;
            ContextMenuStrip menu = new ContextMenuStrip();
            ContextMenuStrip = menu;
            ToolStripMenuItem show = new ToolStripMenuItem("打开流量看板", null, delegate { RequestDashboard(); });
            bold = new Font(menu.Font, FontStyle.Bold);
            show.Font = bold;
            status = new ToolStripMenuItem("状态：正在启动") { Enabled = false };
            autoStart = new ToolStripMenuItem("开机自启动", null, ToggleAutoStart);
            restart = new ToolStripMenuItem("重启采集器", null, delegate { BeginRestart(); });
            menu.Items.AddRange(new ToolStripItem[] {
                show, status, new ToolStripSeparator(), autoStart,
                new ToolStripMenuItem("创建桌面快捷方式", null, MakeShortcut),
                new ToolStripMenuItem("打开数据与日志目录", null, OpenData),
                restart, new ToolStripSeparator(), new ToolStripMenuItem("退出", null, delegate { Close(); })
            });
            menu.Opening += delegate { ReadAutoStart(); };

            appIcon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            tray = new NotifyIcon { Icon = appIcon, ContextMenuStrip = menu };
            SetStatus(status.Text);
            tray.DoubleClick += delegate { RequestDashboard(); };
            tray.Visible = true;
            timer.Tick += Probe;
            // A real, permanently hidden window receives activation and normal Windows close messages.
            CreateHandle();
            activation = ThreadPool.RegisterWaitForSingleObject(open, delegate {
                try { BeginInvoke(new Action(RequestDashboard)); }
                catch (InvalidOperationException) { } // The message loop is closing.
            }, null, Timeout.Infinite, false);
            Application.Idle += FirstIdle;
        }

        protected override void SetVisibleCore(bool value) { base.SetVisibleCore(false); }

        private void FirstIdle(object sender, EventArgs e)
        {
            Application.Idle -= FirstIdle;
            if (!closing) transition = ReplaceRecorderAsync();
        }

        private void SetStatus(string text)
        {
            status.Text = text;
            tray.Text = LauncherFiles.Title + "\n" + text;
        }

        private void Notice(string message)
        {
            tray.ShowBalloonTip(4000, LauncherFiles.Title, message, ToolTipIcon.Warning);
        }

        private void RequestDashboard()
        {
            if (closing) return;
            if (child != null && child.Listening && !child.Exited)
            {
                openPending = false;
                try { browser(dashboard); }
                catch (Exception e) { LauncherFiles.Failure("打开看板失败", e); Notice("请检查默认浏览器设置。"); }
            }
            else if (restart.Enabled && (child == null || child.Exited))
                Notice("采集器尚未就绪，可查看启动日志并重启采集器。");
            else openPending = true;
        }

        private void BeginRestart()
        {
            if (closing || !transition.IsCompleted) return;
            openPending = false;
            transition = ReplaceRecorderAsync();
        }

        private async Task StopChildAsync()
        {
            RecorderProcess previous = child;
            child = null;
            if (previous != null) await Task.Run((Action)previous.Dispose);
        }

        private async Task ReplaceRecorderAsync()
        {
            timer.Stop();
            restart.Enabled = false;
            SetStatus("状态：正在启动");
            try
            {
                await StopChildAsync();
                if (closing) return;
                child = await Task.Run(() => RecorderProcess.Start(port));
                if (closing) return;
                startup.Restart();
                probeFailed = false;
                timer.Interval = 250;
                timer.Start();
            }
            catch (Exception e)
            {
                string message = e is RecorderUnavailable ? e.Message : "无法启动采集器，请检查 Python 和目录权限。";
                LauncherFiles.Failure(message, e);
                SetStatus("状态：异常");
                if (openPending && !closing) Notice(message);
                openPending = false;
            }
            finally { restart.Enabled = !closing; }
        }

        private async void Probe(object sender, EventArgs e)
        {
            RecorderProcess current = child;
            if (closing || probing || current == null) return;
            if (current.Exited)
            {
                timer.Stop();
                string message = current.Listening ? "采集器已退出" : "看板启动失败，请检查端口占用、数据库权限与页面文件";
                LauncherFiles.Log(message + "（退出码 " + current.ExitCode + "）。");
                SetStatus("状态：异常");
                if (openPending) Notice(message + "。");
                openPending = false;
                return;
            }
            string text = null;
            if (current.Listening)
            {
                probing = true;
                try { text = await RecorderStatus.ReadAsync(http, dashboard); }
                catch (HttpRequestException) { }
                catch (OperationCanceledException) { }
                catch (SerializationException) { }
                finally { probing = false; }
            }
            if (closing || current != child) return;
            if (text == null && startup.ElapsedMilliseconds < 8000) return;
            timer.Interval = 5000;
            if (text == null && !probeFailed) LauncherFiles.Log("本机看板状态请求失败，将继续重试。");
            probeFailed = text == null;
            SetStatus(text ?? "状态：异常");
            if (text != null && openPending) RequestDashboard();
        }

        private void ReadAutoStart()
        {
            try { autoStart.Checked = DesktopActions.AutoStarts(); autoStart.Enabled = true; }
            catch (Exception e) { autoStart.Enabled = false; LauncherFiles.Failure("读取开机自启动失败", e); }
        }

        private void ToggleAutoStart(object sender, EventArgs args)
        {
            try { DesktopActions.SetAutoStart(!autoStart.Checked); }
            catch (Exception e) { LauncherFiles.Failure("设置开机自启动失败", e); Notice("无法写入当前用户的开机自启动项。"); }
            ReadAutoStart();
        }

        private void MakeShortcut(object sender, EventArgs args)
        {
            try
            {
                DesktopActions.CreateShortcut(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory));
                MessageBox.Show("已在桌面创建「FlClash 流量记录台」快捷方式。", LauncherFiles.Title);
            }
            catch (Exception e) { LauncherFiles.Failure("创建桌面快捷方式失败", e); Notice("请检查桌面目录权限。"); }
        }

        private void OpenData(object sender, EventArgs args)
        {
            try { Directory.CreateDirectory(LauncherFiles.Data); DesktopActions.Open(LauncherFiles.Data); }
            catch (Exception e) { LauncherFiles.Failure("打开数据目录失败", e); Notice("无法打开数据目录。"); }
        }

        protected override async void OnFormClosing(FormClosingEventArgs e)
        {
            base.OnFormClosing(e);
            if (canClose || e.CloseReason == CloseReason.WindowsShutDown) return;
            e.Cancel = true;
            if (closing) return;
            closing = true;
            timer.Stop();
            tray.Visible = false;
            try { await transition; await StopChildAsync(); }
            catch (Exception error) { LauncherFiles.Failure("停止采集器失败", error); }
            canClose = true;
            BeginInvoke(new Action(Close));
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing && !IsDisposed)
            {
                closing = true;
                Application.Idle -= FirstIdle;
                activation.Unregister(null);
                timer.Dispose();
                http.Dispose();
                tray.Visible = false;
                tray.Dispose();
                appIcon.Dispose();
                ContextMenuStrip.Dispose();
                bold.Dispose();
                if (child != null) child.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
