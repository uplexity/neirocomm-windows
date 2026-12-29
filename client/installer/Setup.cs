using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Security.Cryptography;
using System.Threading.Tasks;
using System.Windows.Threading;

namespace Neirocomm {
    internal sealed class Setup {
        readonly SetupWindow window = new SetupWindow("Установка neirocomm");
        readonly SetupView view;
        readonly DispatcherTimer countdown = new DispatcherTimer { Interval=TimeSpan.FromSeconds(1) };
        readonly Stopwatch clock = new Stopwatch();
        const int Minutes = 10;
        string link, code;
        volatile bool cancelled;
        bool busy, installed;
        int attempt;

        internal Setup() {
            view=window.View;
            view.Welcome(Program.StartupMode);
            countdown.Tick+=(s,e)=>view.Remaining(Minutes*60-(int)clock.Elapsed.TotalSeconds);
            view.Primary.Click+=async (s,e)=>{
                if (link!=null) OpenBrowser();
                else if (!busy) await Install();
            };
            window.Closed+=(s,e)=>{cancelled=true; countdown.Stop();};
        }

        string package;
        internal bool Run(string localPackage) {
            package=localPackage;
            using(var signal=new System.Threading.EventWaitHandle(false,System.Threading.EventResetMode.AutoReset,Program.ShowSetup)) {
                var watch=new DispatcherTimer { Interval=TimeSpan.FromMilliseconds(180) };
                watch.Tick+=(s,e)=>{
                    if(!signal.WaitOne(0))return;
                    if(window.WindowState==System.Windows.WindowState.Minimized)
                        window.WindowState=System.Windows.WindowState.Normal;
                    window.Activate();
                };
                watch.Start();
                try { window.ShowDialog();return installed; }
                finally { watch.Stop(); }
            }
        }

        void OpenBrowser() {
            try {
                Process.Start(new ProcessStartInfo(link){UseShellExecute=true});
                view.Pair(code,false);
            } catch (Exception) { view.Pair(code,true); }
        }

        async Task<Release> Confirm(string secret) {
            string id=Release.Fingerprint(secret);
            link="https://app.neirocomm.ru/?desktop=1#install="+id;
            code=id.Substring(0,8).ToUpperInvariant();
            view.Remaining(Minutes*60);
            clock.Restart();
            countdown.Start();
            OpenBrowser();
            try {
                while (clock.Elapsed.TotalMinutes<Minutes && !cancelled) {
                    await Task.Delay(3000);
                    if (cancelled) throw new OperationCanceledException();
                    try { return await Task.Run(()=>Api.Latest(secret)); }
                    catch (WebException e) {
                        using (var response=e.Response as HttpWebResponse) {
                            if (response==null || response.StatusCode!=HttpStatusCode.Unauthorized) throw;
                        }
                    }
                }
                throw new TimeoutException();
            } finally {
                countdown.Stop();
                clock.Stop();
                link=code=null;
            }
        }

        async Task Install() {
            busy=true;
            int run=++attempt;
            view.Busy(false);
            try {
                string secret=Program.Local.Key;
                Release release=null;
                if (secret.Length==64) {
                    try { release=await Task.Run(()=>Api.Latest(secret)); }
                    catch (WebException e) {
                        using (var response=e.Response as HttpWebResponse) {
                            if (response==null || (int)response.StatusCode<400 || (int)response.StatusCode>=500) throw;
                        }
                    }
                }
                if (cancelled) return;
                if (release==null) {
                    byte[] bytes=new byte[32];
                    using (var rng=RandomNumberGenerator.Create()) rng.GetBytes(bytes);
                    secret=Release.Hex(bytes);
                    release=await Confirm(secret);
                }
                if (cancelled) return;
                Directory.CreateDirectory(Program.Root);
                if (package==null) view.StartDownload(release);
                else view.Busy(true);
                IProgress<int> progress=new Progress<int>(percent=>{
                    if (cancelled || run!=attempt || !busy) return;
                    if (percent==100) view.Busy(true);
                    else view.Download(release.Version.ToString(), release.Size, percent);
                });
                await Task.Run(()=>Program.Local.Stage(release, output=>Api.Install(release,package,output,p=>{
                    if (cancelled) throw new OperationCanceledException();
                    progress.Report(p);
                }),Updates.Probe));
                if (cancelled) return;
                Program.Local.Key=secret;
                Program.Register(view.Mode);
                installed=true;
                window.Close();
            } catch (Exception error) {
                if (cancelled) return;
                view.Error(error is TimeoutException ? "Время подтверждения истекло. Повторите установку и сверьте новый код в браузере." :
                    error is WebException ? "Проверьте доступ к GitHub и статус подписки в кабинете. Затем повторите установку." :
                    error is CryptographicException || error is InvalidDataException ? "Приложение не прошло проверку. Скачайте установщик заново из кабинета neirocomm." :
                    "Закройте neirocomm через значок в трее и повторите установку.");
            } finally { busy=false; }
        }
    }
}
