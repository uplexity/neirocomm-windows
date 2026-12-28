using System;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: System.Reflection.AssemblyTitle("neirocomm")]
[assembly: System.Reflection.AssemblyProduct("neirocomm")]
[assembly: System.Runtime.Versioning.TargetFramework(".NETFramework,Version=v4.8")]

namespace Neirocomm {
    // The web page receives no native objects. A message can only request
    // one of two layouts in this app's own window.
    internal sealed class ClientWindow : Form {
        [DllImport("dwmapi.dll")]
        static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);
        [DllImport("user32.dll")]
        static extern uint GetDpiForWindow(IntPtr hwnd);
        [DllImport("user32.dll")]
        static extern bool SetForegroundWindow(IntPtr hwnd);

        internal readonly WebView2 Browser = new WebView2();
        readonly Uri address;
        readonly bool dark;
        readonly Timer watchdog = new Timer { Interval=20000 };
        bool workspace, ready, minimizedFromWorkspace;
        int requestedHeight = 282;
        internal bool InWorkspace { get { return workspace; } }

        internal ClientWindow(Uri url) {
            address=url;
            Text="neirocomm";
            Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            AutoScaleMode=AutoScaleMode.None;
            StartPosition=FormStartPosition.Manual;
            MaximizeBox=false;
            FormBorderStyle=FormBorderStyle.FixedSingle;
            try {
                dark=(int)Registry.GetValue(@"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize","AppsUseLightTheme",1)==0;
            } catch {}
            BackColor=dark ? Color.FromArgb(23,23,25) : Color.White;
            Browser.DefaultBackgroundColor=BackColor;
            Browser.Dock=DockStyle.Fill;
            Controls.Add(Browser);
            AllowDrop=false;
            watchdog.Tick+=(s,e)=>Fail();
            FormClosed+=(s,e)=>watchdog.Dispose();
            Resize+=(s,e)=>{ if(WindowState!=FormWindowState.Minimized) minimizedFromWorkspace=WindowState==FormWindowState.Maximized; };
            Shown+=async(s,e)=>{
                watchdog.Start();
                try { await Initialize(); } catch { Fail(); }
            };
            Opacity=0;
        }

        internal static bool ValidStart(Uri url) {
            return url!=null && url.IsAbsoluteUri && url.Scheme=="http" && url.Host=="127.0.0.1" &&
                url.Port>0 && url.UserInfo=="" && url.Query=="" && url.Fragment=="" &&
                Regex.IsMatch(url.AbsolutePath,@"^/open/[A-Za-z0-9_-]{43}$");
        }
        internal bool Local(Uri url) {
            return url!=null && url.IsAbsoluteUri && url.Scheme==address.Scheme && url.Host==address.Host
                && url.Port==address.Port && url.UserInfo=="";
        }
        internal static bool External(Uri url) {
            return url!=null && url.IsAbsoluteUri && url.Scheme=="https" && url.UserInfo=="" && !url.IsLoopback;
        }
        void OpenLink(Uri url) {
            if(Local(url) && Regex.IsMatch(url.AbsolutePath,@"^/(?:privacy|terms|offer|consent|legal)(?:/[a-z-]+)?/?$"))
                url=new Uri("https://app.neirocomm.ru"+url.AbsolutePath);
            if(!External(url))return;
            try { Process.Start(new ProcessStartInfo(url.AbsoluteUri){UseShellExecute=true}); } catch {}
        }
        void SetCaptionColor() {
            int value=dark?1:0;
            try { DwmSetWindowAttribute(Handle,20,ref value,sizeof(int)); } catch {}
        }

        internal static Rectangle Fit(Rectangle area, Size desired, Point center) {
            int w=Math.Min(area.Width,desired.Width),h=Math.Min(area.Height,desired.Height);
            return new Rectangle(Math.Min(area.Right-w,Math.Max(area.Left,center.X-w/2)),
                Math.Min(area.Bottom-h,Math.Max(area.Top,center.Y-h/2)),w,h);
        }
        internal void Place(bool large,int height) {
            if(IsDisposed)return;
            var area=Screen.FromControl(this).WorkingArea;
            double scale=1;
            try { scale=Math.Max(1,GetDpiForWindow(Handle)/96.0); }
            catch(EntryPointNotFoundException) { using(var g=CreateGraphics())scale=g.DpiX/96.0; }
            bool change=workspace!=large;
            bool minimized=WindowState==FormWindowState.Minimized;
            var center=(!ready||change)?new Point(area.Left+area.Width/2,area.Top+area.Height/2):
                new Point(Left+Width/2,Top+Height/2);
            if(change || !ready) {
                if(!minimized)WindowState=FormWindowState.Normal;
                MinimumSize=Size.Empty;
                MaximizeBox=large;
                FormBorderStyle=large?FormBorderStyle.Sizable:FormBorderStyle.FixedSingle;
                SetCaptionColor();
            }
            workspace=large;
            if(!large)requestedHeight=Math.Min(760,Math.Max(200,height));
            if(!minimized && (!large||change||!ready)){
                var clientSize=new Size((int)Math.Ceiling((large?1250:500)*scale),
                    (int)Math.Ceiling((large?820:requestedHeight+2)*scale));
                Bounds=Fit(area,SizeFromClientSize(clientSize),center);
                Browser.Bounds=ClientRectangle;
                if(large){
                    MinimumSize=new Size(Math.Min(area.Width,(int)(360*scale)),Math.Min(area.Height,(int)(380*scale)));
                    WindowState=FormWindowState.Maximized;
                }
            }
            if(minimized&&change)minimizedFromWorkspace=large;
            if(!ready){
                ready=true;
                watchdog.Stop();
                Opacity=1;
            }
        }
        protected override void OnDpiChanged(DpiChangedEventArgs e) {
            base.OnDpiChanged(e);
            if(ready&&!workspace)BeginInvoke((Action)(()=>Place(false,requestedHeight)));
        }
        internal void ActivateClient() {
            if(Disposing||IsDisposed)return;
            if(WindowState==FormWindowState.Minimized) {
                WindowState=minimizedFromWorkspace?FormWindowState.Maximized:FormWindowState.Normal;
                if(!workspace)Place(false,requestedHeight);
            }
            if(WindowState==FormWindowState.Normal) {
                var area=Screen.FromControl(this).WorkingArea;
                Bounds=Fit(area,Size,new Point(Left+Width/2,Top+Height/2));
            }
            if(!Visible)Show();
            BringToFront();
            Activate();
            SetForegroundWindow(Handle);
            if(ready)Browser.Focus();
        }
        internal void Receive(Uri source,string message) {
            if(!Local(source)||message==null)return;
            if(message=="workspace"){Place(true,0);return;}
            if(Regex.IsMatch(message,@"^connect:[0-9]{1,5}$"))
                Place(false,int.Parse(message.Substring(8),CultureInfo.InvariantCulture));
        }
        internal async Task Initialize() {
            var folder=Path.Combine(Environment.GetEnvironmentVariable("LOCALAPPDATA"),"neirocomm","window");
            var env=await CoreWebView2Environment.CreateAsync(null,folder);
            if(IsDisposed)return;
            await Browser.EnsureCoreWebView2Async(env);
            if(IsDisposed)return;
            var core=Browser.CoreWebView2;
            core.Settings.AreHostObjectsAllowed=false;
            core.Settings.IsPasswordAutosaveEnabled=false;
            core.Settings.IsGeneralAutofillEnabled=false;
            core.Settings.IsStatusBarEnabled=false;
            core.Settings.IsWebMessageEnabled=true;
            core.Settings.IsZoomControlEnabled=false;
            core.Settings.AreDefaultContextMenusEnabled=false;
            core.Profile.PreferredColorScheme=CoreWebView2PreferredColorScheme.Auto;
            core.NavigationStarting+=(s,e)=>{
                Uri url;
                if(Uri.TryCreate(e.Uri,UriKind.Absolute,out url)&&Local(url))return;
                e.Cancel=true;
                if(e.IsUserInitiated&&url!=null)OpenLink(url);
            };
            core.NewWindowRequested+=(s,e)=>{
                e.Handled=true;
                Uri url;
                if(e.IsUserInitiated&&Uri.TryCreate(e.Uri,UriKind.Absolute,out url))OpenLink(url);
            };
            core.WebMessageReceived+=(s,e)=>{
                Uri url;
                if(!Uri.TryCreate(e.Source,UriKind.Absolute,out url)||!Local(url))return;
                string message;
                try { message=e.TryGetWebMessageAsString(); } catch(ArgumentException) { return; }
                if(!Disposing&&!IsDisposed)BeginInvoke((Action)(()=>Receive(url,message)));
            };
            core.PermissionRequested+=(s,e)=>e.State=CoreWebView2PermissionState.Deny;
            core.ProcessFailed+=(s,e)=>{
                if(e.ProcessFailedKind==CoreWebView2ProcessFailedKind.BrowserProcessExited||
                   e.ProcessFailedKind==CoreWebView2ProcessFailedKind.RenderProcessExited)Fail();
            };
            core.NavigationCompleted+=(s,e)=>{
                if(!e.IsSuccess&&e.WebErrorStatus!=CoreWebView2WebErrorStatus.OperationCanceled)Fail();
            };
            core.Navigate(address.AbsoluteUri);
        }

        void Fail() {
            if(IsDisposed||Disposing)return;
            Environment.ExitCode=10;
            Close();
        }
    }

    internal static class Entry {
        [STAThread]
        static int Main(string[] args) {
            try {
                if(args.Length==1&&args[0]=="--self-test"){
                    var screen=new Rectangle(-1280,0,1280,700);
                    if(!screen.Contains(ClientWindow.Fit(screen,new Size(1600,950),Point.Empty)))return 1;
                    if(ClientWindow.ValidStart(new Uri("https://example.com"))||ClientWindow.External(new Uri("file:///a")))return 1;
                    return 0;
                }
                Uri url;
                if(!Uri.TryCreate(Console.ReadLine(),UriKind.Absolute,out url)||!ClientWindow.ValidStart(url))return 2;
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                using(var form=new ClientWindow(url)) {
                    form.Load+=(s,e)=>Task.Run(()=>{
                        try{
                            string line;
                            while((line=Console.ReadLine())=="focus")
                                form.BeginInvoke((Action)form.ActivateClient);
                        }catch{}
                        try{form.BeginInvoke((Action)form.Close);}catch{}
                    });
                    Application.Run(form);
                    return Environment.ExitCode;
                }
            } catch { return 10; }
        }
    }
}
