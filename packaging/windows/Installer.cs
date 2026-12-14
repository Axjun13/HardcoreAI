// HardcoreAI installer and uninstaller (C# 5, .NET Framework csc).
//
// Compiled twice:
//   Setup.exe      (no define)           the app is a zip appended to the exe
//   Uninstall.exe  (/define:UNINSTALLER) copied into the install folder
//
// Per-user install (no administrator rights): %LOCALAPPDATA%\Programs\HardcoreAI.
// User data lives in %LOCALAPPDATA%\HardcoreAI and is never touched by an
// upgrade; the uninstaller removes it only when the user asks.
//
// Command line:  Setup.exe [/S] [/D=<folder>] [/NOLAUNCH]
//                Uninstall.exe [/S] [/PURGE]      (/PURGE also deletes user data)

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyProduct("HardcoreAI")]
[assembly: AssemblyCompany("HardcoreAI")]
[assembly: AssemblyVersion(BuildInfo.NumericVersion)]
[assembly: AssemblyFileVersion(BuildInfo.NumericVersion)]
[assembly: AssemblyInformationalVersion(BuildInfo.Version)]
#if UNINSTALLER
[assembly: AssemblyTitle("HardcoreAI Uninstaller")]
#else
[assembly: AssemblyTitle("HardcoreAI Setup")]
#endif

namespace HardcoreAI.Setup
{
    static class Common
    {
        public const string AppName = "HardcoreAI";
        public const string UninstallKey = "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\HardcoreAI";
        /// <summary>Everything the installer puts in the install folder (and so may remove).</summary>
        public static readonly string[] AppItems = { "python", "backend", "frontend", "HardcoreAI.exe", "Uninstall.exe", "VERSION", "LICENSES.txt" };

        public static string DefaultInstallDir()
        {
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs\\HardcoreAI");
        }

        public static string UserDataDir()
        {
            // Same rule as the launcher: HARDCOREAI_USER_DIR moves all user data.
            string custom = Environment.GetEnvironmentVariable("HARDCOREAI_USER_DIR");
            if (!string.IsNullOrEmpty(custom)) return Path.GetFullPath(custom);
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "HardcoreAI");
        }

        /// <summary>The app window: Edge processes using HardcoreAI's own profile folder.
        /// They run from Edge's folder, so the install-folder check does not see them,
        /// and they lock files in the user data folder.</summary>
        static List<Process> AppWindowProcesses()
        {
            List<Process> found = new List<Process>();
            string profile = Path.Combine(UserDataDir(), "window").TrimEnd('\\');
            try
            {
                using (System.Management.ManagementObjectSearcher search = new System.Management.ManagementObjectSearcher(
                    "SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name = 'msedge.exe'"))
                {
                    foreach (System.Management.ManagementObject row in search.Get())
                    {
                        string cmd = row["CommandLine"] as string;
                        if (cmd == null || cmd.IndexOf(profile, StringComparison.OrdinalIgnoreCase) < 0) continue;
                        try { found.Add(Process.GetProcessById(Convert.ToInt32(row["ProcessId"]))); }
                        catch (Exception) { } // already gone
                    }
                }
            }
            catch (Exception) { } // WMI unavailable: nothing more we can find
            return found;
        }

        public static string StartMenuShortcut()
        {
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "HardcoreAI.lnk");
        }

        public static string DesktopShortcut()
        {
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "HardcoreAI.lnk");
        }

        /// <summary>Stop HardcoreAI processes started from <paramref name="dir"/> (launcher, backend).
        /// Returns false when the user declined.</summary>
        public static bool StopRunningApp(string dir, bool silent)
        {
            List<Process> running = new List<Process>();
            string prefix = Path.GetFullPath(dir).TrimEnd('\\') + "\\";
            foreach (Process p in Process.GetProcesses())
            {
                try
                {
                    string path = p.MainModule.FileName;
                    if (path.StartsWith(prefix, StringComparison.OrdinalIgnoreCase) && p.Id != Process.GetCurrentProcess().Id)
                        running.Add(p);
                }
                catch (Exception) { } // other users' / protected processes
            }
            running.AddRange(AppWindowProcesses());
            if (running.Count == 0) return true;
            if (!silent && MessageBox.Show("HardcoreAI is running. Close it and continue?", AppName,
                    MessageBoxButtons.OKCancel, MessageBoxIcon.Question) != DialogResult.OK)
                return false;
            foreach (Process p in running)
            {
                try { p.Kill(); p.WaitForExit(5000); } catch (Exception) { }
            }
            Thread.Sleep(500);
            return true;
        }

        public static void RemoveAppItems(string dir)
        {
            foreach (string item in AppItems)
            {
                string path = Path.Combine(dir, item);
                for (int attempt = 0; attempt < 5; attempt++)
                {
                    try
                    {
                        if (Directory.Exists(path)) Directory.Delete(path, true);
                        else if (File.Exists(path)) File.Delete(path);
                        break;
                    }
                    catch (Exception)
                    {
                        if (attempt == 4) throw;
                        Thread.Sleep(600);
                    }
                }
            }
        }

        public static void CreateShortcut(string lnk, string target, string workingDir, string description)
        {
            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            object shell = Activator.CreateInstance(shellType);
            object sc = shellType.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { lnk });
            Type t = sc.GetType();
            t.InvokeMember("TargetPath", BindingFlags.SetProperty, null, sc, new object[] { target });
            t.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, sc, new object[] { workingDir });
            t.InvokeMember("Description", BindingFlags.SetProperty, null, sc, new object[] { description });
            t.InvokeMember("IconLocation", BindingFlags.SetProperty, null, sc, new object[] { target + ",0" });
            t.InvokeMember("Save", BindingFlags.InvokeMethod, null, sc, null);
        }

        public static bool HasFlag(string[] args, string flag)
        {
            foreach (string a in args) if (string.Equals(a, flag, StringComparison.OrdinalIgnoreCase)) return true;
            return false;
        }

        public static string FlagValue(string[] args, string prefix)
        {
            foreach (string a in args)
                if (a.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) return a.Substring(prefix.Length).Trim('"');
            return null;
        }

        public static long DirSize(string dir)
        {
            long total = 0;
            try { foreach (string f in Directory.GetFiles(dir, "*", SearchOption.AllDirectories)) total += new FileInfo(f).Length; }
            catch (Exception) { }
            return total;
        }
    }

#if !UNINSTALLER
    static class Program
    {
        [STAThread]
        static int Main(string[] args)
        {
            Application.EnableVisualStyles();
            bool silent = Common.HasFlag(args, "/S");
            string dir = Common.FlagValue(args, "/D=") ?? ExistingInstallDir() ?? Common.DefaultInstallDir();
            if (silent)
            {
                try
                {
                    Installer.Install(dir, true, null);
                    if (!Common.HasFlag(args, "/NOLAUNCH")) Installer.Launch(dir);
                    return 0;
                }
                catch (Exception ex)
                {
                    Console.Error.WriteLine("Install failed: " + ex.Message);
                    return 1;
                }
            }
            Application.Run(new SetupForm(dir));
            return 0;
        }

        static string ExistingInstallDir()
        {
            using (RegistryKey key = Registry.CurrentUser.OpenSubKey(Common.UninstallKey))
            {
                if (key == null) return null;
                string loc = key.GetValue("InstallLocation") as string;
                return string.IsNullOrEmpty(loc) ? null : loc;
            }
        }
    }

    static class Installer
    {
        const string Magic = "HCAIPAY1";

        public delegate void Progress(int percent, string status);

        public static void Install(string dir, bool desktopShortcut, Progress progress)
        {
            dir = Path.GetFullPath(dir);
            bool silent = progress == null;
            if (silent) progress = delegate { };

            if (Directory.Exists(dir) && Directory.GetFileSystemEntries(dir).Length > 0 && !File.Exists(Path.Combine(dir, "HardcoreAI.exe")))
                throw new InvalidOperationException("The folder " + dir + " is not empty and is not a HardcoreAI installation. Choose an empty folder.");

            progress(2, "Closing HardcoreAI if it is running…");
            if (!Common.StopRunningApp(dir, silent))
                throw new OperationCanceledException("Installation cancelled.");

            progress(5, "Removing the previous version (your projects and settings are kept)…");
            Directory.CreateDirectory(dir);
            Common.RemoveAppItems(dir);

            string self = Assembly.GetExecutingAssembly().Location;
            using (FileStream fs = new FileStream(self, FileMode.Open, FileAccess.Read, FileShare.Read))
            {
                long offset = PayloadOffset(fs);
                using (SubStream payload = new SubStream(fs, offset, fs.Length - 16 - offset))
                using (ZipArchive zip = new ZipArchive(payload, ZipArchiveMode.Read))
                {
                    int total = zip.Entries.Count, done = 0;
                    string root = dir.TrimEnd('\\') + "\\";
                    foreach (ZipArchiveEntry entry in zip.Entries)
                    {
                        string target = Path.GetFullPath(Path.Combine(dir, entry.FullName.Replace('/', '\\')));
                        if (!target.StartsWith(root, StringComparison.OrdinalIgnoreCase))
                            throw new InvalidDataException("Bad path in the installer payload: " + entry.FullName);
                        if (entry.FullName.EndsWith("/")) { Directory.CreateDirectory(target); }
                        else
                        {
                            Directory.CreateDirectory(Path.GetDirectoryName(target));
                            entry.ExtractToFile(target, true);
                        }
                        done++;
                        if (done % 200 == 0 || done == total)
                            progress(8 + (int)(85L * done / Math.Max(1, total)), "Copying files… " + done + " / " + total);
                    }
                }
            }

            progress(94, "Creating shortcuts…");
            string exe = Path.Combine(dir, "HardcoreAI.exe");
            Common.CreateShortcut(Common.StartMenuShortcut(), exe, dir, "HardcoreAI embedded firmware IDE");
            if (desktopShortcut) Common.CreateShortcut(Common.DesktopShortcut(), exe, dir, "HardcoreAI embedded firmware IDE");

            progress(97, "Registering the uninstaller…");
            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(Common.UninstallKey))
            {
                key.SetValue("DisplayName", "HardcoreAI");
                key.SetValue("DisplayVersion", BuildInfo.Version);
                key.SetValue("Publisher", "HardcoreAI");
                key.SetValue("InstallLocation", dir);
                key.SetValue("DisplayIcon", exe + ",0");
                key.SetValue("UninstallString", "\"" + Path.Combine(dir, "Uninstall.exe") + "\"");
                key.SetValue("QuietUninstallString", "\"" + Path.Combine(dir, "Uninstall.exe") + "\" /S");
                key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                key.SetValue("EstimatedSize", (int)(Common.DirSize(dir) / 1024), RegistryValueKind.DWord);
                key.SetValue("InstallDate", DateTime.Now.ToString("yyyyMMdd"));
            }
            progress(100, "HardcoreAI " + BuildInfo.Version + " is installed.");
        }

        public static void Launch(string dir)
        {
            ProcessStartInfo psi = new ProcessStartInfo(Path.Combine(dir, "HardcoreAI.exe"));
            psi.WorkingDirectory = dir;
            psi.UseShellExecute = true;
            Process.Start(psi);
        }

        static long PayloadOffset(FileStream fs)
        {
            if (fs.Length < 16) throw new InvalidDataException("This installer is damaged (no payload). Download it again.");
            byte[] trailer = new byte[16];
            fs.Seek(-16, SeekOrigin.End);
            fs.Read(trailer, 0, 16);
            if (Encoding.ASCII.GetString(trailer, 8, 8) != Magic)
                throw new InvalidDataException("This installer is damaged (no payload). Download it again.");
            long offset = BitConverter.ToInt64(trailer, 0);
            if (offset <= 0 || offset >= fs.Length - 16)
                throw new InvalidDataException("This installer is damaged (bad payload offset). Download it again.");
            return offset;
        }
    }

    /// <summary>Read-only, seekable window onto part of another stream.</summary>
    class SubStream : Stream
    {
        readonly Stream inner;
        readonly long start, length;
        long position;

        public SubStream(Stream inner, long start, long length)
        {
            this.inner = inner; this.start = start; this.length = length;
        }

        public override bool CanRead { get { return true; } }
        public override bool CanSeek { get { return true; } }
        public override bool CanWrite { get { return false; } }
        public override long Length { get { return length; } }
        public override long Position { get { return position; } set { position = value; } }
        public override void Flush() { }
        public override void SetLength(long value) { throw new NotSupportedException(); }
        public override void Write(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }

        public override int Read(byte[] buffer, int offset, int count)
        {
            long remaining = length - position;
            if (remaining <= 0) return 0;
            if (count > remaining) count = (int)remaining;
            inner.Seek(start + position, SeekOrigin.Begin);
            int n = inner.Read(buffer, offset, count);
            position += n;
            return n;
        }

        public override long Seek(long offset, SeekOrigin origin)
        {
            long target = origin == SeekOrigin.Begin ? offset : origin == SeekOrigin.Current ? position + offset : length + offset;
            if (target < 0) throw new IOException("Seek before start");
            position = target;
            return position;
        }
    }

    class SetupForm : Form
    {
        readonly TextBox dirBox = new TextBox();
        readonly CheckBox desktop = new CheckBox();
        readonly CheckBox launch = new CheckBox();
        readonly ProgressBar bar = new ProgressBar();
        readonly Label status = new Label();
        readonly Button install = new Button();
        readonly Button browse = new Button();
        bool finished;

        public SetupForm(string dir)
        {
            Text = "HardcoreAI " + BuildInfo.Version + " Setup";
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(520, 290);
            Font = new Font("Segoe UI", 9f);
            try { Icon = Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location); } catch (Exception) { }

            // Header: the HardcoreAI logo (embedded by build_release.py) and the
            // version; the plain title text if the logo is missing.
            Control title;
            Image logo = null;
            try
            {
                Stream res = Assembly.GetExecutingAssembly().GetManifestResourceStream("logo.png");
                if (res != null) logo = Image.FromStream(res);
            }
            catch (Exception) { logo = null; }
            if (logo != null)
            {
                Panel header = new Panel();
                header.Location = new Point(20, 12);
                header.Size = new Size(480, 34);
                PictureBox pic = new PictureBox();
                pic.Image = logo;
                pic.SizeMode = PictureBoxSizeMode.Zoom;
                int w = (int)Math.Round(logo.Width * 30.0 / logo.Height);
                pic.Size = new Size(w, 30);
                pic.Location = new Point(0, 2);
                Label ver = new Label();
                ver.Text = "Setup " + BuildInfo.Version;
                ver.Font = new Font("Segoe UI", 10f);
                ver.ForeColor = SystemColors.GrayText;
                ver.AutoSize = true;
                ver.Location = new Point(w + 12, 10);
                header.Controls.Add(pic);
                header.Controls.Add(ver);
                title = header;
            }
            else
            {
                Label text = new Label();
                text.Text = "Install HardcoreAI " + BuildInfo.Version;
                text.Font = new Font("Segoe UI", 14f, FontStyle.Bold);
                text.AutoSize = true;
                text.Location = new Point(20, 16);
                title = text;
            }

            Label intro = new Label();
            intro.Text = "HardcoreAI installs for your Windows account only (no administrator rights needed).\n" +
                         "Your projects and settings are stored separately and are kept when you upgrade.\n" +
                         "Board toolchains download the first time you build for a new board family.";
            intro.Location = new Point(22, 54);
            intro.Size = new Size(480, 52);

            Label where = new Label();
            where.Text = "Install folder:";
            where.AutoSize = true;
            where.Location = new Point(22, 116);
            dirBox.Text = dir;
            dirBox.Location = new Point(22, 136);
            dirBox.Size = new Size(390, 24);
            browse.Text = "Browse…";
            browse.Location = new Point(420, 134);
            browse.Size = new Size(80, 27);
            browse.Click += delegate
            {
                using (FolderBrowserDialog dlg = new FolderBrowserDialog())
                {
                    dlg.Description = "Choose a folder; HardcoreAI is installed in a HardcoreAI subfolder.";
                    if (dlg.ShowDialog(this) == DialogResult.OK) dirBox.Text = Path.Combine(dlg.SelectedPath, "HardcoreAI");
                }
            };

            desktop.Text = "Create a desktop shortcut";
            desktop.Checked = true;
            desktop.AutoSize = true;
            desktop.Location = new Point(22, 172);
            launch.Text = "Start HardcoreAI when setup finishes";
            launch.Checked = true;
            launch.AutoSize = true;
            launch.Location = new Point(22, 196);

            bar.Location = new Point(22, 226);
            bar.Size = new Size(478, 14);
            status.Location = new Point(22, 246);
            status.Size = new Size(380, 36);
            install.Text = "Install";
            install.Location = new Point(420, 250);
            install.Size = new Size(80, 28);
            install.Click += OnInstall;
            AcceptButton = install;

            Controls.AddRange(new Control[] { title, intro, where, dirBox, browse, desktop, launch, bar, status, install });
        }

        void OnInstall(object sender, EventArgs e)
        {
            if (finished) { Close(); return; }
            string dir = dirBox.Text.Trim();
            if (dir.Length == 0) return;
            install.Enabled = browse.Enabled = dirBox.Enabled = desktop.Enabled = false;
            bool makeDesktop = desktop.Checked;
            Installer.Progress report = delegate(int pct, string text)
            {
                BeginInvoke(new MethodInvoker(delegate { bar.Value = Math.Min(100, pct); status.Text = text; }));
            };
            Thread worker = new Thread(delegate()
            {
                Exception error = null;
                try { Installer.Install(dir, makeDesktop, report); }
                catch (Exception ex) { error = ex; }
                BeginInvoke(new MethodInvoker(delegate
                {
                    if (error != null)
                    {
                        if (!(error is OperationCanceledException))
                            MessageBox.Show(this, "Installation failed:\n\n" + error.Message, "HardcoreAI Setup", MessageBoxButtons.OK, MessageBoxIcon.Error);
                        status.Text = error.Message;
                        install.Enabled = browse.Enabled = dirBox.Enabled = desktop.Enabled = true;
                        return;
                    }
                    finished = true;
                    install.Text = "Finish";
                    install.Enabled = true;
                    if (launch.Checked) { try { Installer.Launch(dir); } catch (Exception) { } Close(); }
                }));
            });
            worker.IsBackground = true;
            worker.Start();
        }
    }
#else
    static class Program
    {
        [STAThread]
        static int Main(string[] args)
        {
            Application.EnableVisualStyles();
            bool silent = Common.HasFlag(args, "/S");
            bool purge = Common.HasFlag(args, "/PURGE");
            string from = Common.FlagValue(args, "/FROM=");

            if (from == null)
            {
                // Running from the install folder: continue from a temporary copy so
                // the folder (and this exe) can be deleted.
                string dir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
                if (!File.Exists(Path.Combine(dir, "HardcoreAI.exe")))
                {
                    if (!silent) MessageBox.Show("No HardcoreAI installation was found next to this uninstaller.", "HardcoreAI");
                    return 1;
                }
                if (!silent)
                {
                    DialogResult answer = MessageBox.Show(
                        "Remove HardcoreAI from this computer?\n\nYour projects and settings in\n" + Common.UserDataDir() + "\nare kept unless you choose to delete them next.",
                        "Uninstall HardcoreAI", MessageBoxButtons.OKCancel, MessageBoxIcon.Question);
                    if (answer != DialogResult.OK) return 0;
                    purge = MessageBox.Show(
                        "Also delete your HardcoreAI projects, settings, downloaded toolchains and logs?\n\n" + Common.UserDataDir() +
                        "\n\nThis cannot be undone. Choose No to keep them for a later reinstall.",
                        "Uninstall HardcoreAI", MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) == DialogResult.Yes;
                }
                string temp = Path.Combine(Path.GetTempPath(), "HardcoreAI-uninstall-" + Guid.NewGuid().ToString("N") + ".exe");
                File.Copy(Assembly.GetExecutingAssembly().Location, temp);
                ProcessStartInfo psi = new ProcessStartInfo(temp, "/FROM=\"" + dir + "\" /PARENT=" + Process.GetCurrentProcess().Id +
                    (silent ? " /S" : "") + (purge ? " /PURGE" : ""));
                psi.UseShellExecute = false;
                Process.Start(psi);
                // Exit now: this exe sits in the folder being removed. The copy waits for us.
                return 0;
            }

            int code = 0;
            int parent;
            if (int.TryParse(Common.FlagValue(args, "/PARENT=") ?? "", out parent))
            {
                try { Process.GetProcessById(parent).WaitForExit(30000); } catch (Exception) { }
            }
            try
            {
                Common.StopRunningApp(from, true);
                Common.RemoveAppItems(from);
                try { if (Directory.GetFileSystemEntries(from).Length == 0) Directory.Delete(from); } catch (Exception) { }
                foreach (string lnk in new[] { Common.StartMenuShortcut(), Common.DesktopShortcut() })
                    try { if (File.Exists(lnk)) File.Delete(lnk); } catch (Exception) { }
                Registry.CurrentUser.DeleteSubKeyTree(Common.UninstallKey, false);
                if (purge && Directory.Exists(Common.UserDataDir()))
                {
                    // A just-closed window can hold files for a moment: retry briefly.
                    for (int attempt = 0; ; attempt++)
                    {
                        try { Directory.Delete(Common.UserDataDir(), true); break; }
                        catch (Exception) { if (attempt >= 9) throw; Thread.Sleep(500); }
                    }
                }
                if (!silent) MessageBox.Show("HardcoreAI was removed." + (purge ? "" : "\n\nYour projects and settings were kept in\n" + Common.UserDataDir()), "HardcoreAI");
            }
            catch (Exception ex)
            {
                code = 1;
                if (!silent) MessageBox.Show("HardcoreAI could not be removed completely:\n\n" + ex.Message, "HardcoreAI", MessageBoxButtons.OK, MessageBoxIcon.Error);
                else Console.Error.WriteLine("Uninstall failed: " + ex.Message);
            }
            // Delete this temporary copy once it has exited.
            ProcessStartInfo cleanup = new ProcessStartInfo("cmd.exe",
                "/c ping -n 3 127.0.0.1 >nul & del /f /q \"" + Assembly.GetExecutingAssembly().Location + "\"");
            cleanup.CreateNoWindow = true;
            cleanup.UseShellExecute = false;
            try { Process.Start(cleanup); } catch (Exception) { }
            return code;
        }
    }
#endif
}
