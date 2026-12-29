using System;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Animation;
using Path=System.Windows.Shapes.Path;
using Microsoft.Win32;

namespace Neirocomm {
    // One native, offline surface for all stages. The view is independent of the
    // network, installer key, registry and filesystem operations.
    internal sealed class SetupView {
        internal readonly Grid Root;
        internal readonly Button Primary, Cancel;
        internal readonly CheckBox Startup, InTray;
        internal string Mode {
            get { return Startup.IsChecked!=true ? "" :
                         InTray.IsChecked==true ? Program.TrayMode : Program.WindowMode; }
        }
        bool dark;

        internal T Part<T>(string name) where T : FrameworkElement {
            var result = Root.FindName(name) as T;
            if (result == null) throw new InvalidDataException("Missing setup control: " + name);
            return result;
        }

        static Stream Resource(string name) {
            return Assembly.GetExecutingAssembly().GetManifestResourceStream(name);
        }

        internal SetupView(bool darkTheme) {
            using (var stream = Resource("Setup.xaml")) Root = (Grid)XamlReader.Load(stream);
            var baseUri = new Uri("pack://application:,,,/");
            Root.Resources["BodyFont"] = new FontFamily(baseUri,"./assets/#Unbounded");
            Root.Resources["HeadingFont"] = new FontFamily(baseUri,"./assets/#Unbounded Medium");
            using (var reader = new StreamReader(Resource("wordmark.path")))
                Part<Path>("Wordmark").Data = Geometry.Parse("F1 " + reader.ReadToEnd());
            Primary = Part<Button>("Primary");
            Cancel = Part<Button>("Cancel");
            Startup = Part<CheckBox>("Startup");
            InTray = Part<CheckBox>("InTray");
            Startup.Checked+=(s,e)=>InTray.IsEnabled=true;
            Startup.Unchecked+=(s,e)=>{ InTray.IsChecked=false; InTray.IsEnabled=false; };
            SetTheme(darkTheme);
            Welcome("");
        }

        // Values mirror the cabinet's src/monochrome.css.
        void ColorToken(string key, string light, string night) {
            var brush = new SolidColorBrush((Color)ColorConverter.ConvertFromString(dark ? night : light));
            brush.Freeze();
            Root.Resources[key] = brush;
        }
        internal void SetTheme(bool value) {
            dark=value;
            ColorToken("Surface","#ffffff","#171719");
            ColorToken("Side","#f6f6f7","#101012");
            ColorToken("Text","#161616","#f3f3f4");
            ColorToken("Logo","#000000","#ffffff");
            ColorToken("Muted","#69696e","#a6a6ad");
            ColorToken("Line","#e5e5e7","#303034");
            ColorToken("Tint","#eeeef0","#29292d");
            ColorToken("Hover","#e9e9ec","#343438");
            ColorToken("HoverBorder","#aaaab0","#797980");
            ColorToken("FocusStroke","#88888e","#9a9aa2");
            ColorToken("SwitchOff","#c3c3c7","#515159");
            ColorToken("Accent","#151515","#f1f1f3");
            ColorToken("AccentHover","#343437","#d9d9de");
            ColorToken("OnAccent","#ffffff","#141416");
        }

        const string DownloadIcon = "M9 2 V11 M5.5 7.5 L9 11 L12.5 7.5 M2 11 V14 A1.6 1.6 0 0 0 3.6 15.6 H14.4 A1.6 1.6 0 0 0 16 14 V11";
        const string BrowserIcon = "M10.5 2.25 H15.75 V7.5 M15.5 2.5 L8.25 9.75 M7 3.75 H3.8 Q2.25 3.75 2.25 5.25 V14.25 Q2.25 15.75 3.75 15.75 H12.75 Q14.25 15.75 14.25 14.25 V11";
        const string RetryIcon = "M2.5 3 V7 H6.5 M2.8 6.5 A6.5 6.5 0 1 1 2.8 11";

        void Show(string title, string description, string section, string action, string icon = "") {
            Part<TextBlock>("Heading").Text=title;
            Part<TextBlock>("Description").Text=description;
            foreach (var name in new[]{"StartupOptions","Pair","Download","Working"})
                Part<FrameworkElement>(name).Visibility = section==name ? Visibility.Visible : Visibility.Collapsed;
            Part<Grid>("Details").Visibility=section==null ? Visibility.Collapsed : Visibility.Visible;
            var rotation = (RotateTransform)Part<Grid>("Spinner").RenderTransform;
            var animation = section=="Working" && SystemParameters.ClientAreaAnimation ?
                new DoubleAnimation(0,360,TimeSpan.FromSeconds(.85)){RepeatBehavior=RepeatBehavior.Forever} : null;
            rotation.BeginAnimation(RotateTransform.AngleProperty, animation);
            Primary.Visibility = action==null ? Visibility.Collapsed : Visibility.Visible;
            Part<TextBlock>("ActionText").Text = action ?? "";
            var graphic=Part<Path>("ActionIcon");
            graphic.Visibility=icon==""?Visibility.Collapsed:Visibility.Visible;
            if (icon!="") graphic.Data=Geometry.Parse(icon);
            AutomationProperties.SetName(Primary,action ?? "");
            AutomationProperties.SetName(Root,title);
            Cancel.Visibility=Visibility.Visible;
            Cancel.Content="Отмена";
        }

        internal void Welcome(string mode) {
            Startup.IsEnabled=mode!=null;
            Startup.IsChecked=mode==Program.TrayMode || mode==Program.WindowMode;
            InTray.IsEnabled=Startup.IsChecked==true;
            InTray.IsChecked=mode==Program.TrayMode;
            Show("Установка для Windows",
                "Ярлыки появятся на рабочем столе и в меню «Пуск». Обновления будут устанавливаться автоматически.",
                "StartupOptions","Установить",DownloadIcon);
        }
        internal void Pair(string code, bool browserFailed) {
            Part<TextBlock>("Code").Text=code;
            Show("Подтвердите установку", browserFailed
                ? "Не удалось открыть браузер. Проверьте браузер по умолчанию в Windows и снова откройте кабинет."
                : "Сверьте код с кодом в кабинете neirocomm. Если они совпадают, подтвердите установку в браузере.",
                "Pair","Открыть кабинет", BrowserIcon);
        }
        internal void Remaining(int seconds) {
            seconds = Math.Max(0,seconds);
            Part<TextBlock>("Timer").Text=String.Format(CultureInfo.InvariantCulture,
                "Ожидаем подтверждения · {0:00}:{1:00}",seconds/60,seconds%60);
        }
        internal void Busy(bool checkingFiles) {
            Show(checkingFiles ? "Проверяем приложение" : "Подготовка к установке",
                checkingFiles ? "Проверяем подпись обновления и запускаем встроенный тест. Приложение откроется автоматически."
                              : "Ищем последнюю версию neirocomm для этого компьютера.",
                "Working",null);
            Part<TextBlock>("Activity").Text = checkingFiles ? "Проверка файлов и запуска" : "Проверка доступа";
        }
        internal void StartDownload(Release r) {
            Download(r.Version.ToString(), r.Size, 0);
        }
        internal void Download(string version, long bytes, int percent) {
            if (Part<Grid>("Download").Visibility != Visibility.Visible)
                Show("Загрузка приложения",
                       "Скачиваем neirocomm " + version + " с GitHub. После проверки файлов приложение откроется автоматически.",
                     "Download",null);
            var culture=CultureInfo.GetCultureInfo("ru-RU");
            Part<TextBlock>("Size").Text=String.Format(culture,"{0:N1} из {1:N1} МБ",bytes*percent/1000000.0/100,bytes/1000000.0);
            Part<TextBlock>("Percent").Text=percent+"%";
            Part<ProgressBar>("Progress").Value=percent;
        }
        internal void Error(string message) {
            Show("Не удалось завершить установку",message,null,"Повторить",RetryIcon);
        }
        internal void Notice(string title, string message, string action, bool canCancel) {
            Show(title,message,null,action);
            Cancel.Visibility = canCancel ? Visibility.Visible : Visibility.Collapsed;
            Primary.IsDefault = !canCancel;
            Cancel.IsDefault = canCancel;
        }

        // Load the real tree, fonts and logo without creating a window or doing
        // an installation. This is also exercised after renaming the launcher.
        internal void CheckLayout() {
            Root.Measure(new Size(double.PositiveInfinity,double.PositiveInfinity));
            Root.Arrange(new Rect(Root.DesiredSize));
            Root.UpdateLayout();
            if (Root.ActualWidth!=684 || Root.ActualHeight < 220 || Primary.ActualWidth < 100)
                throw new InvalidDataException("Setup layout failed");
            foreach (string id in new[]{"BodyFont","HeadingFont"}) {
                var family=(FontFamily)Root.Resources[id];
                GlyphTypeface glyphs;
                if (!new Typeface(family, FontStyles.Normal,FontWeights.Normal,FontStretches.Normal).TryGetGlyphTypeface(out glyphs)
                    || !glyphs.FontUri.ToString().Contains("/assets/") || !glyphs.CharacterToGlyphMap.ContainsKey('Я'))
                    throw new InvalidDataException("Embedded font is missing: " + id);
            }
        }
    }

    internal sealed class SetupWindow : Window {
        internal readonly SetupView View;
        static bool DarkMode() {
            const string prefs = @"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize";
            try { return (int)Registry.GetValue(prefs,"AppsUseLightTheme",1)==0; }
            catch (Exception) { return false; }
        }

        internal SetupWindow(string title) {
            Title=title;
            View = new SetupView(DarkMode());
            WindowStartupLocation=WindowStartupLocation.CenterScreen;
            SizeToContent=SizeToContent.WidthAndHeight;
            ResizeMode=ResizeMode.NoResize;
            WindowStyle=WindowStyle.None;
            AllowsTransparency=true;
            Background=Brushes.Transparent;
            Content=new Viewbox{Child=View.Root, Stretch=Stretch.Uniform, StretchDirection=StretchDirection.DownOnly,
                MaxWidth=SystemParameters.WorkArea.Width, MaxHeight=SystemParameters.WorkArea.Height};
            View.Part<Grid>("Bar").MouseLeftButtonDown+=(s,e)=>{
                if (e.ButtonState==MouseButtonState.Pressed && !e.Handled) DragMove();
            };
            View.Part<Button>("Minimize").Click+=(s,e)=>WindowState=WindowState.Minimized;
            View.Part<Button>("Close").Click+=(s,e)=>Close();
            View.Cancel.Click+=(s,e)=>Close();
            PreviewKeyDown+=(s,e)=>{ if(e.Key==Key.Escape){e.Handled=true;Close();} };
        }

        internal static bool Prompt(string title, string text, string action="Закрыть", bool cancellable=false) {
            var window = new SetupWindow("neirocomm");
            var v=window.View;
            v.Notice(title,text,action,cancellable);
            v.Primary.Click+=(s,e)=>window.DialogResult=true;
            return window.ShowDialog()==true;
        }
    }
}
