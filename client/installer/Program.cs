using System;
using System.IO;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Diagnostics;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using Microsoft.Win32;

[assembly: System.Reflection.AssemblyTitle("neirocomm для Windows")]
[assembly: System.Reflection.AssemblyProduct("neirocomm")]
[assembly: System.Reflection.AssemblyVersion("1.5.0.0")]
[assembly: System.Runtime.Versioning.TargetFramework(".NETFramework,Version=v4.8")]

namespace Neirocomm {
    internal static class Program {
        static readonly string Executable = Assembly.GetExecutingAssembly().Location;
        internal static readonly string Root = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"neirocomm","app");
        internal static readonly string Launcher = Path.Combine(Root,"neirocomm.exe");
        internal static readonly Updates Local = new Updates(Root);
        const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\neirocomm";
        const string StartupKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
        const string ShowWindow = @"Local\neirocomm.ShowWindow";
        internal const string ShowSetup = @"Local\neirocomm.ShowSetup";
        static string Quoted { get { return "\"" + Launcher + "\""; } }

        [DllImport("user32.dll")]
        static extern bool AllowSetForegroundWindow(int processId);

        static void GrantFocus() {
            // The process started by the shortcut may be the only one allowed
            // to hand foreground activation to the running WebView2 window.
            int session;
            using(var current=Process.GetCurrentProcess()) session=current.SessionId;
            foreach(var window in Process.GetProcessesByName("neirocommWindow")) {
                using(window) {
                    try {
                        if(window.SessionId==session && window.MainWindowHandle!=IntPtr.Zero &&
                            window.MainWindowTitle=="neirocomm")
                            AllowSetForegroundWindow(window.Id);
                    } catch(InvalidOperationException) {}
                      catch(System.ComponentModel.Win32Exception) {}
                }
            }
        }

        static bool Notify(string name) {
            EventWaitHandle signal;
            if(!EventWaitHandle.TryOpenExisting(name,out signal))return false;
            using(signal) {
                if(name==ShowWindow)GrantFocus();
                return signal.Set();
            }
        }

        // Retry during the brief interval between taking the mutex and
        // creating the activation event. A disappearing owner frees the gate.
        internal static bool EnterOrActivate(Mutex gate, bool startup, bool remove) {
            for(int i=0;i<=20;i++) {
                try { if(gate.WaitOne(i==0?0:50))return true; }
                catch(AbandonedMutexException) { return true; }
                if(startup)return false;
                if(remove) {
                    SetupWindow.Prompt("Завершите работу neirocomm",
                        "Перед удалением выберите «Завершить работу» в меню значка neirocomm в трее.");
                    return false;
                }
                if(Notify(ShowWindow)||Notify(ShowSetup))return false;
            }
            // Only versions predating the activation protocol reach this.
            SetupWindow.Prompt("Обновите работающую версию",
                "В меню значка neirocomm в трее выберите «Завершить работу», затем повторно откройте установщик.");
            return false;
        }

        [DllImport("shell32.dll",CharSet=CharSet.Unicode,ExactSpelling=true)]
        static extern void SHChangeNotify(int what, uint flags, string path, IntPtr unused);

        // A new icon gets its own Explorer cache key. The executable path stays stable.
        static string ShortcutIcon(bool ensure) {
            using (var bytes=Assembly.GetExecutingAssembly().GetManifestResourceStream("neirocomm.ico"))
            using (var sha=SHA256.Create()) {
                if (bytes==null) throw new InvalidDataException();
                string digest=Release.Hex(sha.ComputeHash(bytes));
                string icon=Path.Combine(Root,"neirocomm-"+digest.Substring(0,16)+".ico");
                if (File.Exists(icon) && (File.GetAttributes(icon)&FileAttributes.ReparsePoint)!=0)
                    throw new IOException();
                if (ensure && (!File.Exists(icon)||Release.Hash(icon)!=digest)) {
                    bytes.Position=0;
                    Updates.Write(icon,f=>bytes.CopyTo(f));
                }
                return icon;
            }
        }

        static void Shortcuts(bool remove, bool existingOnly=false) {
            string icon=remove ? null : ShortcutIcon(true);
            dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
            foreach (var folder in new [] { Environment.SpecialFolder.DesktopDirectory, Environment.SpecialFolder.Programs }) {
                string directory=Environment.GetFolderPath(folder);
                if (string.IsNullOrEmpty(directory)) continue;
                string path = Path.Combine(directory,"neirocomm.lnk");
                bool exists=File.Exists(path);
                if ((remove||existingOnly) && !exists) continue;
                if (exists && (File.GetAttributes(path)&FileAttributes.Offline)!=0) continue;
                dynamic link = shell.CreateShortcut(path);
                if (exists && !string.Equals(link.TargetPath,Launcher,StringComparison.OrdinalIgnoreCase)) continue;
                if (remove) { File.Delete(path); continue; }
                if (exists) {
                    string loc=((string)link.IconLocation??"").Trim();
                    int comma=loc.LastIndexOf(',');
                    string old=(comma<0?loc:loc.Substring(0,comma)).Trim().Trim('"');
                    if (string.Equals(old,icon,StringComparison.OrdinalIgnoreCase)) continue;
                    if (old.Length!=0 && !string.Equals(old,Launcher,StringComparison.OrdinalIgnoreCase)
                        && !old.StartsWith(Path.Combine(Root,"neirocomm-"),StringComparison.OrdinalIgnoreCase)) continue;
                } else {
                    link.TargetPath = Launcher;
                    link.WorkingDirectory = Root;
                    link.Description = "neirocomm";
                }
                link.IconLocation = icon+",0";
                link.Save();
                SHChangeNotify(0x2000,0x2005,path,IntPtr.Zero);
                SHChangeNotify(0x1000,0x2005,directory,IntPtr.Zero);
            }
        }

        static bool RefreshShortcuts() {
            try { Shortcuts(false,true); return true; }
            catch(Exception) { return false; } // A locked or offline desktop must not block startup.
        }

        // Keep the original --startup command for existing tray users.
        internal const string TrayMode = "--startup", WindowMode = "--startup-window";
        internal static string StartupMode {
            get {
                using (var key = Registry.CurrentUser.OpenSubKey(StartupKey)) {
                    if (key == null) return "";
                    var value = key.GetValue("neirocomm",null,RegistryValueOptions.DoNotExpandEnvironmentNames);
                    if (value == null) return "";
                    if (key.GetValueKind("neirocomm")==RegistryValueKind.String)
                        foreach (var mode in new[]{TrayMode, WindowMode})
                            if (string.Equals(value as string,Quoted+" "+mode,StringComparison.OrdinalIgnoreCase))
                                return mode;
                    return null; // Leave an unrelated entry untouched.
                }
            }
            set {
                if (value!="" && value!=TrayMode && value!=WindowMode) throw new ArgumentException();
                var current=StartupMode;
                if (current==null || current==value) return;
                using (var key = Registry.CurrentUser.CreateSubKey(StartupKey)) {
                    if (value=="") key.DeleteValue("neirocomm",false);
                    else key.SetValue("neirocomm",Quoted+" "+value,RegistryValueKind.String);
                }
            }
        }

        static void VersionInfo(Release r) {
            using (var key = Registry.CurrentUser.CreateSubKey(UninstallKey)) {
                key.SetValue("DisplayName","neirocomm");
                key.SetValue("DisplayVersion",r.Version.ToString());
                key.SetValue("DisplayIcon",Launcher);
                key.SetValue("InstallLocation",Root);
                key.SetValue("UninstallString",Quoted+" --uninstall");
                key.SetValue("NoModify",1);
                key.SetValue("NoRepair",1);
            }
        }

        internal static void Register(string startup) {
            Updates.Write(Launcher, file => {
                using (var source = File.OpenRead(Executable)) source.CopyTo(file);
            });
            VersionInfo(Local.Load("next.txt") ?? Local.Load("current.txt"));
            Shortcuts(false);
            StartupMode = startup;
        }

        static void Uninstall() {
            if (!File.Exists(Launcher)) return;
            if (!SetupWindow.Prompt("Удалить neirocomm?",
                "Приложение и обновления будут удалены. Профиль и сеанс Telegram останутся на этом компьютере. Завершить сеанс можно в разделе «Устройства» в Telegram.",
                "Удалить",true)) return;
            if ((File.GetAttributes(Root) & FileAttributes.ReparsePoint) != 0) throw new IOException();
            Shortcuts(true);
            StartupMode = "";
            Local.Clean(true);
            foreach (var name in new[]{"current.txt","previous.txt","next.txt","updates.bin","telegram.bin","rejected.txt"})
                File.Delete(Path.Combine(Root,name));
            foreach(var version in new[]{"0.4.0","0.4.1","0.4.2","0.4.3","0.4.4","0.5.1","0.5.2"})
                File.Delete(Path.Combine(Root,"neirocomm.launcher."+version+".bak"));
            File.Delete(ShortcutIcon(false));
            File.Delete(Launcher);
            Registry.CurrentUser.DeleteSubKeyTree(UninstallKey,false);
            if (Directory.GetFileSystemEntries(Root).Length == 0) Directory.Delete(Root);
        }

        static int Run(string mode) {
            Release r = Local.Activate();
            if (r == null) throw new InvalidDataException();
            try { Local.Clean(false); } catch (IOException) {}
            for (int attempt = 0; attempt < 2; attempt++) {
                VersionInfo(r);
                var clock = Stopwatch.StartNew();
                try {
                    using (var child = Process.Start(new ProcessStartInfo(Local.Binary(r),mode) {
                        WorkingDirectory=Root, UseShellExecute=false
                    })) {
                        // A new release is staged alongside the running app.
                        // Never interrupt Telegram just to apply an update.
                        var check = Task.Run((Action)Local.Check);
                        while (!child.WaitForExit(6 * 60 * 60 * 1000))
                            if (check.IsCompleted) check = Task.Run((Action)Local.Check);
                        int status = child.ExitCode;
                        bool failed = status != 0 && clock.Elapsed.TotalSeconds < 45;
                        check.Wait();
                        if (!failed) return status;
                    }
                } catch (System.ComponentModel.Win32Exception) { }
                r = Local.Rollback(r);
                if (r == null) break;
            }
            throw new InvalidDataException();
        }

        [STAThread]
        static int Main(string[] args) {
            bool installed = string.Equals(Executable,Launcher,StringComparison.OrdinalIgnoreCase);
            bool startup = installed && args.Length == 1 && (args[0] == TrayMode || args[0] == WindowMode);
            bool launch = false;
            try {
                ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12;
                if (args.Length == 1 && args[0] == "--self-test") {
                    var view = new SetupView(false);
                    view.CheckLayout();
                    if(view.InTray.IsEnabled || view.Mode!="") return 2;
                    view.Startup.IsChecked=true;
                    if(!view.InTray.IsEnabled || view.Mode!=WindowMode) return 3;
                    view.InTray.IsChecked=true;
                    if(view.Mode!=TrayMode) return 4;
                    view.Startup.IsChecked=false;
                    if(view.InTray.IsEnabled || view.InTray.IsChecked==true || view.Mode!="") return 5;
                    view.Welcome(TrayMode);
                    if(view.Mode!=TrayMode || !view.InTray.IsEnabled) return 6;
                    view.SetTheme(true);
                    view.CheckLayout();
                    view.Welcome(WindowMode);
                    if(view.Mode!=WindowMode) return 7;
                    view.Pair("01234567",false);
                    view.CheckLayout();
                    using (var key = new RSACryptoServiceProvider(new CspParameters(24))) {
                        key.PersistKeyInCsp=false;
                        key.FromXmlString(Release.Trust());
                        return key.KeySize == 3072 ? 0 : 1;
                    }
                }
                if (installed && args.Length==1 && args[0]=="--refresh-shortcuts")
                    return RefreshShortcuts()?0:1;
                if (!Environment.Is64BitOperatingSystem)
                    throw new PlatformNotSupportedException();
                string mutexName = @"Local\neirocomm.Setup." + WindowsIdentity.GetCurrent().User.Value;
                if (installed && args.Length == 1 && args[0] == "--uninstall") {
                    string cleanup = Path.Combine(Path.GetTempPath(),"neirocomm-remove-"+Guid.NewGuid().ToString("N")+".exe");
                    File.Copy(Launcher,cleanup);
                    Process.Start(new ProcessStartInfo(cleanup,"--remove"){UseShellExecute=false, WorkingDirectory=Path.GetTempPath()});
                    return 0;
                }
                using (var gate = new Mutex(false,mutexName)) {
                    bool remove=!installed && args.Length==1 && args[0]=="--remove";
                    if(!EnterOrActivate(gate,startup,remove))return 0;
                    try {
                        if (installed) {
                            using(var signal=new EventWaitHandle(false,EventResetMode.AutoReset,ShowWindow)) {
                                RefreshShortcuts();
                                int result=Run(startup ? args[0] : "");
                                // A click while the client was exiting and
                                // waiting for the updater must reopen the app.
                                while(result==0 && signal.WaitOne(0))result=Run("");
                                return result;
                            }
                        }
                        if (remove) { Uninstall(); return 0; }
                        string package = args.Length==2 && args[0]=="--package" &&
                            System.Text.RegularExpressions.Regex.IsMatch(args[1],@"\A[A-Za-z]:\\") &&
                            new DriveInfo(Path.GetPathRoot(args[1])).DriveType==DriveType.Fixed ? args[1] : null;
                        launch = new Setup().Run(package);
                    } finally { gate.ReleaseMutex(); }
                }
                if (launch) Process.Start(new ProcessStartInfo(Launcher){UseShellExecute=false, WorkingDirectory=Root});
                return 0;
            } catch (Exception error) {
                if (args.Length == 1 && args[0] == "--self-test") Console.Error.WriteLine(error);
                else if (!startup) {
                    const string message = "Закройте neirocomm и повторно запустите установщик из кабинета.";
                    try { SetupWindow.Prompt("Не удалось запустить neirocomm",message); }
                    catch { MessageBox.Show(message,"neirocomm",MessageBoxButton.OK,MessageBoxImage.Error); }
                }
                return 1;
            }
        }
    }
}

