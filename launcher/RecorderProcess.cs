using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

namespace FlClashTray
{
    internal sealed class RecorderUnavailable : Exception
    {
        internal RecorderUnavailable(string description) : base(description) { }
    }

    internal sealed class RecorderProcess : IDisposable
    {
        private readonly Process process = new Process();
        private SafeFileHandle job;
        private volatile bool listening;
        internal bool Listening { get { return listening; } }
        internal bool Exited { get { return process.HasExited; } }
        internal int ExitCode { get { return process.ExitCode; } }

        internal static RecorderProcess Start(int port)
        {
            string script = Path.Combine(LauncherFiles.Root, "recorder.py");
            if (!File.Exists(script)) throw new RecorderUnavailable("缺少 recorder.py，请重新解压完整便携包。");
            string python = PythonInstall.Find();
            if (python == null) throw new RecorderUnavailable("未找到 Python，请检查本机 Python 3.13 安装。");

            RecorderProcess child = new RecorderProcess();
            child.process.StartInfo = new ProcessStartInfo {
                FileName = python,
                WorkingDirectory = LauncherFiles.Root,
                Arguments = "-E -s -B \"" + script + "\" --launcher-stdin --port " +
                    port.ToString(CultureInfo.InvariantCulture),
                UseShellExecute = false, CreateNoWindow = true, WindowStyle = ProcessWindowStyle.Hidden,
                RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true
            };
            child.process.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e) {
                if (e.Data == "FLCLASH_RECORDER_READY") child.listening = true;
            };
            try { child.process.Start(); }
            catch { child.process.Dispose(); throw; }
            try
            {
                child.job = KillOnCloseJob.Attach(child.process);
                child.process.BeginOutputReadLine();
                child.process.BeginErrorReadLine(); // Drain both pipes. Never copy child output into the log.
                return child;
            }
            catch { child.Dispose(); throw; }
        }

        public void Dispose()
        {
            try
            {
                try { process.StandardInput.Close(); }
                catch (IOException) { }
                if (!process.WaitForExit(7000))
                {
                    LauncherFiles.Log("采集器未及时退出，正在终止托管进程。");
                    if (job != null) job.Dispose();
                    else process.Kill();
                    process.WaitForExit();
                }
            }
            finally
            {
                if (job != null) job.Dispose();
                process.Dispose();
            }
        }
    }

    internal static class KillOnCloseJob
    {
        [StructLayout(LayoutKind.Sequential)]
        private struct BasicLimits
        {
            internal long PerProcessTime, PerJobTime;
            internal uint Flags;
            internal UIntPtr MinWorkingSet, MaxWorkingSet;
            internal uint ActiveProcessLimit;
            internal UIntPtr Affinity;
            internal uint PriorityClass, SchedulingClass;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct ExtendedLimits
        {
            internal BasicLimits Basic;
            internal ulong ReadOperations, WriteOperations, OtherOperations;
            internal ulong ReadBytes, WriteBytes, OtherBytes;
            internal UIntPtr ProcessMemory, JobMemory, PeakProcessMemory, PeakJobMemory;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern SafeFileHandle CreateJobObject(IntPtr attributes, string name);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool SetInformationJobObject(SafeFileHandle job, int infoClass,
            ref ExtendedLimits limits, int size);
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool AssignProcessToJobObject(SafeFileHandle job, IntPtr process);

        internal static SafeFileHandle Attach(Process process)
        {
            SafeFileHandle job = CreateJobObject(IntPtr.Zero, null);
            ExtendedLimits limits = new ExtendedLimits();
            limits.Basic.Flags = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if (!job.IsInvalid && SetInformationJobObject(job, 9, ref limits, Marshal.SizeOf(limits))
                && AssignProcessToJobObject(job, process.Handle))
                return job;
            int code = Marshal.GetLastWin32Error();
            job.Dispose();
            // Some Windows hosts restrict nested jobs. stdin EOF still tracks the parent's lifetime.
            LauncherFiles.Log("Windows 作业对象不可用，已使用父进程管道托管（代码 " + code + "）。");
            return null;
        }
    }
}
