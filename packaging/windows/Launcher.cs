// HardcoreAI desktop launcher (C# 5, built with the .NET Framework csc).
//
// Starts the bundled backend (python\python.exe -m uvicorn) on 127.0.0.1, waits
// until /api/health answers, opens the app in an Edge app window, and stops the
// backend, with every process it started (PlatformIO, GDB, OpenOCD...), when
// that window closes or "Quit" is chosen in the tray. A Windows job object with
// KILL_ON_JOB_CLOSE guarantees the cleanup even if the launcher itself crashes.
//
// Layout next to this exe:  python\  backend\  frontend\dist\  VERSION
// User data (kept across upgrades and uninstall): %LOCALAPPDATA%\HardcoreAI\

using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("HardcoreAI")]
[assembly: AssemblyProduct("HardcoreAI")]
[assembly: AssemblyDescription("HardcoreAI embedded firmware IDE")]
[assembly: AssemblyCompany("HardcoreAI")]
[assembly: AssemblyVersion(BuildInfo.NumericVersion)]
[assembly: AssemblyFileVersion(BuildInfo.NumericVersion)]
[assembly: AssemblyInformationalVersion(BuildInfo.Version)]

namespace HardcoreAI
{
    static class Launcher
    {
        const int DefaultPort = 62180;
        const string MutexName = "Local\\HardcoreAI.Launcher";

        static string installDir;
        static string userRoot;
        static string logDir;
        static int port;
        static Process backend;
        static Process window;
        static IntPtr job = IntPtr.Zero;
        static NotifyIcon tray;
        static Control ui; // marshals Quit onto the UI thread
        static StreamWriter log;
        static readonly object logLock = new object();

        [STAThread]
        static int Main(string[] args)
        {
            Application.EnableVisualStyles();
            installDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            // HARDCOREAI_USER_DIR moves all user data (portable installs, tests).
            userRoot = Environment.GetEnvironmentVariable("HARDCOREAI_USER_DIR");
            if (string.IsNullOrEmpty(userRoot))
                userRoot = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "HardcoreAI");
            logDir = Path.Combine(userRoot, "logs");
            port = ReadPort();

            bool first;
            using (Mutex mutex = new Mutex(true, MutexName, out first))
            {
                if (!first)
                {
                    // Already running: just bring up another window.
                    OpenWindow(false);
                    return 0;
                }
                try
                {
                    return Run();
                }
                catch (Exception ex)
                {
                    Log("fatal: " + ex);
                    Fail("HardcoreAI could not start:\n\n" + ex.Message + "\n\nDetails are in " + Path.Combine(logDir, "launcher.log"));
                    return 1;
                }
                finally
                {
                    Shutdown();
                }
            }
        }

        static int Run()
        {
            Directory.CreateDirectory(logDir);
            RotateLogs();
            log = new StreamWriter(Path.Combine(logDir, "launcher.log"), true, Encoding.UTF8);
            log.AutoFlush = true;
            Log("HardcoreAI " + BuildInfo.Version + " starting from " + installDir + ", port " + port);

            string python = Path.Combine(installDir, "python\\python.exe");
            string backendDir = Path.Combine(installDir, "backend");
            if (!File.Exists(python) || !Directory.Exists(backendDir))
            {
                Fail("This HardcoreAI installation is incomplete (python or backend folder missing). Please reinstall HardcoreAI.");
                return 2;
            }

            string running = HealthApp();
            if (running == "hardcoreai")
            {
                Log("a HardcoreAI backend already answers on the port; opening a window");
                OpenWindow(false);
                return 0;
            }
            if (running != null)
            {
                Fail("Port " + port + " on this computer is used by another program, so HardcoreAI cannot start.\n\n" +
                     "Close that program, or set a different port in\n" + Path.Combine(userRoot, "launcher.ini") +
                     " (a line such as  port=62190 ).");
                return 3;
            }

            CreateJob();
            StartBackend(python, backendDir);

            using (SplashForm splash = new SplashForm())
            {
                splash.Show();
                Application.DoEvents();
                if (!WaitForBackend(splash))
                {
                    splash.Close();
                    string tail = Tail(Path.Combine(logDir, "backend.log"), 25);
                    Fail("The HardcoreAI backend did not start.\n\nLast lines of " + Path.Combine(logDir, "backend.log") + ":\n\n" + tail);
                    return 4;
                }
                splash.Close();
            }

            ui = new Control();
            ui.CreateControl();
            SetupTray();
            OpenWindow(true);
            Application.Run();
            return 0;
        }

        // ---------------------------------------------------------------- backend

        static void StartBackend(string python, string backendDir)
        {
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = python;
            psi.Arguments = "-m uvicorn main:app --host 127.0.0.1 --port " + port + " --log-level info";
            psi.WorkingDirectory = backendDir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;

            string data = Path.Combine(userRoot, "data");
            Directory.CreateDirectory(data);
            psi.EnvironmentVariables["HARDCOREAI_DATA_DIR"] = data;
            psi.EnvironmentVariables["HARDCOREAI_LOCAL_DB"] = "1";
            psi.EnvironmentVariables["HARDCOREAI_PACKAGED"] = "1";
            psi.EnvironmentVariables["PLATFORMIO_CORE_DIR"] = Path.Combine(userRoot, "platformio");
            psi.EnvironmentVariables["PYTHONUTF8"] = "1";
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            psi.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
            psi.EnvironmentVariables.Remove("PYTHONPATH");
            psi.EnvironmentVariables.Remove("PYTHONHOME");
            psi.EnvironmentVariables.Remove("DATABASE_URL");
            psi.EnvironmentVariables.Remove("VIRTUAL_ENV");
            psi.EnvironmentVariables.Remove("ALLOW_TEST_TOKEN");
            psi.EnvironmentVariables["HARDCOREAI_PROJECTS_DIR"] = Path.Combine(userRoot, "projects");

            StreamWriter backendLog = new StreamWriter(Path.Combine(logDir, "backend.log"), true, Encoding.UTF8);
            backendLog.AutoFlush = true;
            backendLog.WriteLine("==== " + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " HardcoreAI " + BuildInfo.Version);
            DataReceivedEventHandler sink = delegate(object s, DataReceivedEventArgs e)
            {
                if (e.Data == null) return;
                lock (backendLog) { try { backendLog.WriteLine(e.Data); } catch (Exception) { } }
            };

            backend = new Process();
            backend.StartInfo = psi;
            backend.OutputDataReceived += sink;
            backend.ErrorDataReceived += sink;
            backend.EnableRaisingEvents = true;
            backend.Exited += delegate
            {
                Log("backend exited with code " + SafeExitCode(backend));
            };
            backend.Start();
            if (job != IntPtr.Zero && !AssignProcessToJobObject(job, backend.Handle))
                Log("could not assign the backend to the job object (error " + Marshal.GetLastWin32Error() + ")");
            backend.BeginOutputReadLine();
            backend.BeginErrorReadLine();
            Log("backend started, pid " + backend.Id);
        }

        static bool WaitForBackend(SplashForm splash)
        {
            DateTime deadline = DateTime.Now.AddSeconds(180);
            while (DateTime.Now < deadline)
            {
                if (backend.HasExited) return false;
                if (HealthApp() == "hardcoreai") return true;
                for (int i = 0; i < 5; i++) { Application.DoEvents(); Thread.Sleep(100); }
                splash.Tick();
            }
            return false;
        }

        /// <summary>"hardcoreai" when our backend answers, another string when something
        /// else holds the port, null when nothing listens.</summary>
        static string HealthApp()
        {
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(BaseUrl() + "api/health");
                req.Timeout = 1500;
                req.Proxy = null;
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                using (StreamReader r = new StreamReader(resp.GetResponseStream()))
                {
                    string body = r.ReadToEnd();
                    return body.Contains("\"hardcoreai\"") ? "hardcoreai" : "other";
                }
            }
            catch (WebException ex)
            {
                if (ex.Response != null) return "other";
                return null;
            }
            catch (Exception)
            {
                return null;
            }
        }

        static string BaseUrl() { return "http://127.0.0.1:" + port + "/"; }

        // ----------------------------------------------------------------- window

        static void OpenWindow(bool track)
        {
            string edge = FindEdge();
            if (edge == null)
            {
                Process.Start(BaseUrl());
                if (track && tray != null)
                    tray.ShowBalloonTip(8000, "HardcoreAI is running",
                        "Opened in your browser. Quit HardcoreAI from this tray icon when you are done.", ToolTipIcon.Info);
                return;
            }
            string profile = Path.Combine(userRoot, "window");
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = edge;
            psi.Arguments = "--app=" + BaseUrl() + " --user-data-dir=\"" + profile + "\" --no-first-run --no-default-browser-check --disable-background-mode --window-size=1400,900";
            psi.UseShellExecute = false;
            Process p = Process.Start(psi);
            if (!track || p == null) return;
            window = p;
            window.EnableRaisingEvents = true;
            window.Exited += delegate
            {
                Log("app window closed");
                // Edge may hand the window to an already running instance of the same
                // profile and exit at once; only quit when no window of ours is left.
                Thread.Sleep(1500);
                if (!ProfileWindowAlive(profile)) Quit();
            };
        }

        static bool ProfileWindowAlive(string profile)
        {
            try
            {
                foreach (Process p in Process.GetProcessesByName("msedge"))
                {
                    string cmd = CommandLineOf(p.Id);
                    if (cmd != null && cmd.IndexOf(profile, StringComparison.OrdinalIgnoreCase) >= 0 && cmd.IndexOf("--type=", StringComparison.Ordinal) < 0)
                    {
                        window = p;
                        window.EnableRaisingEvents = true;
                        window.Exited += delegate { Thread.Sleep(1500); if (!ProfileWindowAlive(profile)) Quit(); };
                        return true;
                    }
                }
            }
            catch (Exception ex) { Log("window check failed: " + ex.Message); }
            return false;
        }

        static string CommandLineOf(int pid)
        {
            try
            {
                using (System.Management.ManagementObjectSearcher s = new System.Management.ManagementObjectSearcher(
                    "SELECT CommandLine FROM Win32_Process WHERE ProcessId = " + pid))
                {
                    foreach (System.Management.ManagementObject o in s.Get())
                        return o["CommandLine"] as string;
                }
            }
            catch (Exception) { }
            return null;
        }

        static string FindEdge()
        {
            string[] keys = {
                "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\msedge.exe",
                "SOFTWARE\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\App Paths\\msedge.exe" };
            foreach (RegistryKey hive in new RegistryKey[] { Registry.CurrentUser, Registry.LocalMachine })
            {
                foreach (string k in keys)
                {
                    using (RegistryKey key = hive.OpenSubKey(k))
                    {
                        if (key == null) continue;
                        string path = key.GetValue("") as string;
                        if (!string.IsNullOrEmpty(path) && File.Exists(path)) return path;
                    }
                }
            }
            string[] guesses = {
                Path.Combine(Environment.GetEnvironmentVariable("ProgramFiles(x86)") ?? "", "Microsoft\\Edge\\Application\\msedge.exe"),
                Path.Combine(Environment.GetEnvironmentVariable("ProgramFiles") ?? "", "Microsoft\\Edge\\Application\\msedge.exe") };
            foreach (string g in guesses) if (File.Exists(g)) return g;
            return null;
        }

        // ------------------------------------------------------------------- tray

        static void SetupTray()
        {
            tray = new NotifyIcon();
            tray.Icon = Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location);
            tray.Text = "HardcoreAI " + BuildInfo.Version;
            ContextMenu menu = new ContextMenu();
            menu.MenuItems.Add("Open HardcoreAI", delegate { OpenWindow(false); });
            menu.MenuItems.Add("Open logs folder", delegate { Process.Start("explorer.exe", "\"" + logDir + "\""); });
            menu.MenuItems.Add("-");
            menu.MenuItems.Add("Quit HardcoreAI", delegate { Quit(); });
            tray.ContextMenu = menu;
            tray.DoubleClick += delegate { OpenWindow(false); };
            tray.Visible = true;
        }

        static int quitting = 0;

        static void Quit()
        {
            if (ui != null && ui.InvokeRequired)
            {
                try { ui.BeginInvoke(new MethodInvoker(Quit)); } catch (Exception) { }
                return;
            }
            if (Interlocked.Exchange(ref quitting, 1) == 1) return;
            Log("quitting");
            Shutdown();
            Application.Exit();
        }

        static void Shutdown()
        {
            if (tray != null) { tray.Visible = false; tray.Dispose(); tray = null; }
            try
            {
                if (backend != null && !backend.HasExited)
                {
                    backend.Kill();
                    backend.WaitForExit(5000);
                }
            }
            catch (Exception ex) { Log("stopping the backend: " + ex.Message); }
            if (job != IntPtr.Zero)
            {
                CloseHandle(job); // KILL_ON_JOB_CLOSE ends every remaining child process
                job = IntPtr.Zero;
            }
        }

        // ------------------------------------------------------------- utilities

        static int ReadPort()
        {
            string env = Environment.GetEnvironmentVariable("HARDCOREAI_PORT");
            int value;
            if (int.TryParse(env, out value) && value > 1024 && value < 65536) return value;
            try
            {
                string ini = Path.Combine(userRoot, "launcher.ini");
                if (File.Exists(ini))
                    foreach (string line in File.ReadAllLines(ini))
                    {
                        string[] kv = line.Split(new[] { '=' }, 2);
                        if (kv.Length == 2 && kv[0].Trim().ToLowerInvariant() == "port" && int.TryParse(kv[1].Trim(), out value) && value > 1024 && value < 65536)
                            return value;
                    }
            }
            catch (Exception) { }
            return DefaultPort;
        }

        static void RotateLogs()
        {
            // backend.log -> backend.1.log ... keep 5 generations; also trim launcher.log.
            foreach (string name in new[] { "backend", "launcher" })
            {
                string current = Path.Combine(logDir, name + ".log");
                try
                {
                    if (!File.Exists(current) || new FileInfo(current).Length < 2 * 1024 * 1024 && name == "launcher") continue;
                    for (int i = 4; i >= 1; i--)
                    {
                        string from = Path.Combine(logDir, name + "." + i + ".log");
                        string to = Path.Combine(logDir, name + "." + (i + 1) + ".log");
                        if (File.Exists(to)) File.Delete(to);
                        if (File.Exists(from)) File.Move(from, to);
                    }
                    File.Move(current, Path.Combine(logDir, name + ".1.log"));
                }
                catch (Exception) { }
            }
        }

        static void Log(string message)
        {
            lock (logLock)
            {
                try { if (log != null) log.WriteLine(DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "  " + message); }
                catch (Exception) { }
            }
        }

        static string Tail(string path, int lines)
        {
            try
            {
                using (FileStream fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                using (StreamReader r = new StreamReader(fs))
                {
                    string[] all = r.ReadToEnd().Split('\n');
                    int start = Math.Max(0, all.Length - lines);
                    return string.Join("\n", all, start, all.Length - start).Trim();
                }
            }
            catch (Exception) { return "(no log)"; }
        }

        static string SafeExitCode(Process p)
        {
            try { return p.ExitCode.ToString(); } catch (Exception) { return "?"; }
        }

        static void Fail(string message)
        {
            MessageBox.Show(message, "HardcoreAI", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }

        // ------------------------------------------------------------ job object

        static void CreateJob()
        {
            job = CreateJobObject(IntPtr.Zero, null);
            if (job == IntPtr.Zero) { Log("CreateJobObject failed"); return; }
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
            info.BasicLimitInformation.LimitFlags = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            int size = Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
            IntPtr ptr = Marshal.AllocHGlobal(size);
            try
            {
                Marshal.StructureToPtr(info, ptr, false);
                if (!SetInformationJobObject(job, 9 /* ExtendedLimitInformation */, ptr, (uint)size))
                    Log("SetInformationJobObject failed (error " + Marshal.GetLastWin32Error() + ")");
            }
            finally { Marshal.FreeHGlobal(ptr); }
        }

        [StructLayout(LayoutKind.Sequential)]
        struct JOBOBJECT_BASIC_LIMIT_INFORMATION
        {
            public long PerProcessUserTimeLimit;
            public long PerJobUserTimeLimit;
            public uint LimitFlags;
            public UIntPtr MinimumWorkingSetSize;
            public UIntPtr MaximumWorkingSetSize;
            public uint ActiveProcessLimit;
            public UIntPtr Affinity;
            public uint PriorityClass;
            public uint SchedulingClass;
        }

        [StructLayout(LayoutKind.Sequential)]
        struct IO_COUNTERS
        {
            public ulong ReadOperationCount, WriteOperationCount, OtherOperationCount;
            public ulong ReadTransferCount, WriteTransferCount, OtherTransferCount;
        }

        [StructLayout(LayoutKind.Sequential)]
        struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        {
            public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
            public IO_COUNTERS IoInfo;
            public UIntPtr ProcessMemoryLimit;
            public UIntPtr JobMemoryLimit;
            public UIntPtr PeakProcessMemoryUsed;
            public UIntPtr PeakJobMemoryUsed;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern IntPtr CreateJobObject(IntPtr attributes, string name);

        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool SetInformationJobObject(IntPtr job, int infoClass, IntPtr info, uint length);

        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);

        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool CloseHandle(IntPtr handle);
    }

    /// <summary>Small "starting" window shown while the backend boots.</summary>
    class SplashForm : Form
    {
        readonly Label status;
        int dots;

        public SplashForm()
        {
            Text = "HardcoreAI";
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = true;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(380, 110);
            BackColor = Color.FromArgb(17, 17, 17);
            ForeColor = Color.FromArgb(230, 230, 230);
            try { Icon = Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location); } catch (Exception) { }
            Label title = new Label();
            title.Text = "HardcoreAI " + BuildInfo.Version;
            title.Font = new Font("Segoe UI", 13f, FontStyle.Bold);
            title.AutoSize = true;
            title.Location = new Point(20, 18);
            status = new Label();
            status.Text = "Starting…";
            status.Font = new Font("Segoe UI", 9.5f);
            status.AutoSize = true;
            status.Location = new Point(22, 58);
            Controls.Add(title);
            Controls.Add(status);
        }

        public void Tick()
        {
            dots = (dots + 1) % 4;
            status.Text = "Starting the local engine" + new string('.', dots) + "  (the first start takes longer)";
        }
    }
}
