using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Windows.Forms;
using Microsoft.Win32;

namespace FlClashTray
{
    internal static class LauncherFiles
    {
        internal const string Title = "FlClash 流量记录台";
        internal static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
        internal static readonly string Data = Path.Combine(Root, "data");
        private static readonly object LogLock = new object();

        internal static int ReadPort()
        {
            string value;
            try { value = File.ReadAllText(Path.Combine(Root, "launcher.port"), Encoding.UTF8).Trim(); }
            catch (FileNotFoundException) { return 19090; }

            int port;
            if (!int.TryParse(value, NumberStyles.None, CultureInfo.InvariantCulture, out port)
                || port < 1 || port > 65535)
                throw new FormatException();
            return port;
        }

        internal static string InstanceName()
        {
            string path = Path.GetFullPath(Root).TrimEnd(Path.DirectorySeparatorChar).ToUpperInvariant();
            using (SHA256 hash = SHA256.Create())
                return @"Local\FlClashTrafficRecorder." +
                    BitConverter.ToString(hash.ComputeHash(Encoding.UTF8.GetBytes(path))).Replace("-", "");
        }

        internal static void Log(string message)
        {
            // Callers supply fixed descriptions and numeric codes only.
            lock (LogLock)
            {
                try
                {
                    Directory.CreateDirectory(Data);
                    string file = Path.Combine(Data, "launcher.log");
                    if (File.Exists(file) && new FileInfo(file).Length >= 256 * 1024)
                    {
                        File.Delete(file + ".1");
                        File.Move(file, file + ".1");
                    }
                    File.AppendAllText(file, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "  " +
                        message + Environment.NewLine, new UTF8Encoding(false));
                }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }

        internal static void Failure(string action, Exception error)
        {
            Log(action + "（错误码 0x" + error.HResult.ToString("X8") + "）");
        }
    }

    internal static class PythonInstall
    {
        private static readonly string[] Names = { "pythonw.exe", "python.exe" };

        private static string FromDirectories(IEnumerable<string> directories)
        {
            foreach (string name in Names)
            {
                foreach (string entry in directories)
                {
                    if (string.IsNullOrWhiteSpace(entry)) continue;
                    try
                    {
                        string dir = Environment.ExpandEnvironmentVariables(entry.Trim().Trim('"'));
                        if (!Path.IsPathRooted(dir)) continue;
                        string path = Path.GetFullPath(Path.Combine(dir, name));
                        FileInfo file = new FileInfo(path);
                        // Ignore empty Windows Store execution aliases.
                        if (file.Exists && file.Length > 0) return path;
                    }
                    catch (ArgumentException) { }
                    catch (NotSupportedException) { }
                    catch (IOException) { }
                    catch (UnauthorizedAccessException) { }
                }
            }
            return null;
        }

        private static string FromRegistry(RegistryHive hive, RegistryView view)
        {
            try
            {
                using (RegistryKey baseKey = RegistryKey.OpenBaseKey(hive, view))
                using (RegistryKey core = baseKey.OpenSubKey(@"SOFTWARE\Python\PythonCore"))
                {
                    if (core == null) return null;
                    string[] tags = core.GetSubKeyNames();
                    // Prefer the tested runtime where several versions are registered.
                    Array.Sort(tags, delegate(string a, string b) {
                        if (a == b) return 0;
                        if (a == "3.13") return -1;
                        if (b == "3.13") return 1;
                        return StringComparer.OrdinalIgnoreCase.Compare(b, a);
                    });
                    foreach (string name in Names)
                    {
                        foreach (string tag in tags)
                        {
                            if (!tag.StartsWith("3.", StringComparison.Ordinal)) continue;
                            using (RegistryKey install = core.OpenSubKey(tag + @"\InstallPath"))
                            {
                                if (install == null) continue;
                                string key = name == Names[0] ? "WindowedExecutablePath" : "ExecutablePath";
                                string path = install.GetValue(key) as string;
                                if (File.Exists(path) && Path.IsPathRooted(path)) return path;
                                string dir = install.GetValue(null) as string;
                                if (!string.IsNullOrEmpty(dir) && Path.IsPathRooted(dir))
                                {
                                    path = Path.Combine(dir, name);
                                    if (File.Exists(path)) return path;
                                }
                            }
                        }
                    }
                }
            }
            catch (System.Security.SecurityException) { }
            catch (UnauthorizedAccessException) { }
            catch (IOException) { }
            return null;
        }

        internal static string Find()
        {
            string path = FromDirectories((Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'));
            if (path != null) return path;
            path = FromDirectories(new[] {
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    @"Programs\Python\Python313"),
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "Python313"),
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86), "Python313"),
                Path.Combine(Path.GetPathRoot(Environment.SystemDirectory), "Python313")
            });
            if (path != null) return path;
            foreach (RegistryHive hive in new[] { RegistryHive.CurrentUser, RegistryHive.LocalMachine })
                foreach (RegistryView view in new[] { RegistryView.Registry64, RegistryView.Registry32 })
                {
                    path = FromRegistry(hive, view);
                    if (path != null) return path;
                }
            return null;
        }
    }

    internal static class DesktopActions
    {
        private const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
        private const string ValueName = "FlClashTrafficRecorder";
        internal static string StartupCommand { get { return "\"" + Application.ExecutablePath + "\" --silent"; } }

        internal static bool AutoStarts()
        {
            using (RegistryKey key = Registry.CurrentUser.OpenSubKey(RunKey))
                return key != null && string.Equals(key.GetValue(ValueName) as string, StartupCommand,
                    StringComparison.OrdinalIgnoreCase);
        }

        internal static void SetAutoStart(bool enable)
        {
            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(RunKey))
            {
                if (enable) key.SetValue(ValueName, StartupCommand, RegistryValueKind.String);
                else if (string.Equals(key.GetValue(ValueName) as string, StartupCommand,
                    StringComparison.OrdinalIgnoreCase))
                    key.DeleteValue(ValueName, false);
            }
        }

        internal static void CreateShortcut(string directory)
        {
            dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell", true));
            try
            {
                dynamic link = shell.CreateShortcut(Path.Combine(directory, LauncherFiles.Title + ".lnk"));
                try
                {
                    link.TargetPath = Application.ExecutablePath;
                    link.Arguments = "";
                    link.WorkingDirectory = LauncherFiles.Root;
                    link.IconLocation = Application.ExecutablePath + ",0";
                    link.Description = LauncherFiles.Title;
                    link.Save();
                }
                finally { Marshal.FinalReleaseComObject((object)link); }
            }
            finally { Marshal.FinalReleaseComObject((object)shell); }
        }

        internal static void Open(string path)
        {
            using (Process launched = Process.Start(new ProcessStartInfo(path) { UseShellExecute = true })) { }
        }
    }
}
