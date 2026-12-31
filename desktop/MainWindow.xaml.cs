using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Microsoft.Win32;

namespace Congeal;

public partial class MainWindow : Window
{
    private readonly Worker worker = new();
    private readonly List<string> recent = new();
    private readonly DispatcherTimer timer = new() { Interval = TimeSpan.FromMilliseconds(500) };
    private readonly Stopwatch elapsed = new();
    private readonly string[] arguments;
    private readonly bool testing;
    private bool zh = CultureInfo.CurrentUICulture.TwoLetterISOLanguageName == "zh";
    private bool busy, ready, running, stopping, ended, failed, compiler, cxx, hostChecked;
    private string bundle = "", name = "", version = "", report = "", detected = "", lastError = "";
    private int files;
    private string defaultEntry = "", project = "", rendered = "", renderHash = "", bundlePixels = "";
    private bool CanRender => Selected == "blender" && detected == "blender" &&
                              defaultEntry != "" && Entry.SelectedItem as string == defaultEntry;
    private bool Rendering => CanRender && project != "";
    private int SampleCount => Samples.SelectedIndex switch { 0 => 4, 2 => 64, _ => 16 };
    private long frames, draws, dispatches, threads, swapFrames;
    private long peakEngines, sharedSlices, sharedFallbacks, committedSlices;
    private bool sharedAvailable, sparseAvailable;
    private double? fps;
    private double progressTime;
    private string safeSummary = "";
    private int defaultAdapter = -1;
    private ComboBoxItem? restoredAdapter;
    private bool CanKeepPreferences => Selected == detected && Selected is "unity-mono" or "unity-il2cpp";
    private bool CanRequestSize => Selected is "unity-mono" or "unity-il2cpp" or "unreal";
    private int SizeChoice => CanRequestSize && WindowSize.SelectedIndex is 1 or 2 ? WindowSize.SelectedIndex : 0;
    private bool SharedSelected => Workers.SelectedIndex >= 3;
    private bool SharedProfile => Selected != "unreal" || sparseAvailable;
    private bool SchedulerReady => Workers.SelectedIndex >= 0 &&
        (!SharedSelected || sharedAvailable && SharedProfile);
    private Action<string>? captureLoading;
    private string result = "";
    private static readonly string[] Ids = { "metal", "metalkit", "unity-mono", "unity-il2cpp",
                                           "godot", "blender", "gravitymark", "unreal", "headless" };
    private string T(string en, string cn) => zh ? cn : en;
    private static Brush ColorOf(string hex) => (Brush)new BrushConverter().ConvertFromString(hex)!;
    private static string Text(JsonElement obj, string key) =>
        obj.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString()! : "";
    private static bool Flag(JsonElement obj, string key) =>
        obj.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.True;
    private static long Number(JsonElement obj, string key) =>
        obj.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.Number && v.TryGetInt64(out long n) ? n : 0;
    private static double? Metric(JsonElement obj, string key) =>
        obj.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.Number &&
        v.TryGetDouble(out double n) && double.IsFinite(n) && n >= 0 ? n : null;
    private string Selected => Profile.SelectedIndex < 0 ? "" : Ids[Profile.SelectedIndex];

    public MainWindow(string[] args)
    {
        InitializeComponent();
        arguments = args;
        testing = args.Length >= 2 && args[0] == "--selftest";
        if (testing)
        {
            zh = !args.Contains("--en");
            ShowInTaskbar = false;
            ShowActivated = false;
            WindowStartupLocation = WindowStartupLocation.Manual;
            Left = -16000;
            Top = -16000;
        }
        LoadLanguage();
        LoadHistory();
        LoadPreferences();
        timer.Tick += (_, _) => {
            ClockText.Text = elapsed.Elapsed.ToString(@"hh\:mm\:ss");
            if (running && !stopping && !ended && fps.HasValue &&
                elapsed.Elapsed.TotalSeconds - progressTime > 3)
            {
                fps = null;
                LiveStats.ClearRate();
                Notice(T("Waiting for the app", "正在等待应用响应"), LiveCounters(), "#6457DD");
            }
            if (stopping && elapsed.Elapsed.TotalSeconds - stopTime >= 8)
            {
                Stop.Content = T("Force stop", "强制停止");
                Stop.IsEnabled = true;
            }
        };
        Translate();
        Loaded += LoadedWindow;
    }

    private bool translating;
    private void Translate()
    {
        translating = true;
        LanguageButton.Content = T("简体中文", "English");
        RecentTitle.Text = T("RECENT APPS", "最近打开");
        EmptyRecent.Text = T("Apps you open appear here on this PC.", "打开过的应用会显示在这里，记录仅保存在本机。");
        Clear.Content = T("Clear", "清空");
        HostTitle.Text = T("RUNTIME", "运行环境");
        Refresh.Content = T("Check", "检测");
        OpenFolder.Content = T("Choose .app folder", "选择 .app 文件夹");
        OpenZip.Content = T("Import ZIP", "导入 ZIP");
        EntryTitle.Text = T("ARM64 executable", "ARM64 可执行文件");
        SizeTitle.Text = T("Window size", "窗口分辨率");
        WindowSize.ToolTip = T("Games can override this request. The report lists the last rendered and displayed sizes.",
            "部分游戏会自行调整尺寸。报告会列出最后一帧的渲染尺寸和显示尺寸。");
        ProfileTitle.Text = T("Launch profile", "启动配置");
        AdapterTitle.Text = T("Vulkan device", "Vulkan 显卡");
        WorkersTitle.Text = T("ARM64 scheduling", "ARM64 调度方式");
        OpenBlend.Content = T("Choose .blend", "选择 .blend");
        OpenBlend.ToolTip = T("Load only this project as read-only input. Use a trusted file with packed assets.",
            "仅读取所选的单个项目。请选择来源可信、资源已打包的文件。");
        ClearBlend.Content = T("Remove", "移除");
        ClearBlend.ToolTip = T("Return to Blender's window", "切换回 Blender 窗口模式");
        ViewRender.Content = T("View PNG", "查看图片");
        int index = Samples.SelectedIndex;
        Samples.ItemsSource = new[] { 4, 16, 64 }.Select(n => T($"{n} samples", $"{n} 次采样"));
        Samples.SelectedIndex = index < 0 ? 1 : index;
        Stop.Content = T("Stop", "停止");
        Report.Content = T("View report", "查看报告");
        Remember.Content = T("Remember setup", "记住启动配置");
        KeepPreferences.Content = T("Keep app prefs", "保留应用偏好");
        KeepPreferences.ToolTip = T("Load and save Unity preferences on this PC. This covers NSUserDefaults only. Turning it off leaves saved data in place.",
            "在本机读取和保存 Unity 的 NSUserDefaults 偏好，不含独立存档文件。取消勾选后保留已存数据。");
        Remember.ToolTip = T("When you launch, save the entry, profile, window size, GPU and scheduling mode on this PC. Clear this checkbox to forget them.",
            "启动时在本机保存入口、配置、窗口尺寸、显卡和调度方式。取消勾选可清除该应用的设置。");
        int previous = Profile.SelectedIndex, selectedWorker = Workers.SelectedIndex;
        Profile.ItemsSource = new[] { T("Metal window", "通用 Metal 窗口"), "MetalKit · MTKView",
            "Unity · Mono", "Unity · IL2CPP", "Godot · Metal", "Blender 4.5", "GravityMark · 1080p",
            T("Unreal Engine 5 · Experimental", "Unreal Engine 5 · 实验性"), T("No window", "无窗口运行") };
        Profile.SelectedIndex = Math.Max(0, previous);
        Workers.ItemsSource = new[] { T("Cooperative · Default", "协作调度 · 默认"),
            T("2 isolated workers", "2 路并行 · 隔离内存"), T("4 isolated workers", "4 路并行 · 隔离内存"),
            T("2 shared workers", "2 路并行 · 共享内存"), T("4 shared workers", "4 路并行 · 共享内存") };
        Workers.ToolTip = T("Experimental parallel modes. Shared workers suit CPU tasks. When guest memory cannot be shared, work falls back to isolated or cooperative execution.",
            "并行调度仍在实验中。共享内存适合 CPU 任务，内存无法共享时回退到隔离或协作调度。");
        Workers.SelectedIndex = Math.Max(0, selectedWorker);
        translating = false;
        LibraryLabels();
        if (hostChecked) HostDetails();
        BundleDetails();
        History();
        UpdateControls();
    }

    private static BitmapSource? DecodeIcon(string pixels)
    {
        // Decode only the fixed-size worker thumbnail. Never hand bundle paths to the shell.
        if (pixels.Length != 21848) return null;
        var data = new byte[64 * 64 * 4];
        if (!Convert.TryFromBase64String(pixels, data, out int length) || length != data.Length) return null;
        var bitmap = BitmapSource.Create(64, 64, 96, 96, PixelFormats.Bgra32, null, data, 64 * 4);
        bitmap.Freeze();
        return bitmap;
    }

    private void SetIcon(string pixels)
    {
        BundleIcon.Source = DecodeIcon(pixels);
        bundlePixels = BundleIcon.Source == null ? "" : pixels;
        BundleIcon.Visibility = BundleIcon.Source == null ? Visibility.Collapsed : Visibility.Visible;
        Placeholder.Visibility = BundleIcon.Source == null ? Visibility.Visible : Visibility.Collapsed;
    }

    private void BundleDetails()
    {
        BundleName.Text = bundle == "" ? T("Drop an .app folder or ZIP here", "拖入 .app 文件夹或 ZIP 压缩包") : name;
        BundleDetail.Text = bundle == "" ? T("Apple Silicon or Universal builds with ARM64 code",
            "支持包含 ARM64 代码的 Apple 芯片版或通用版应用") :
            string.Join("   ·   ", new[] { "ARM64", version, $"{files:N0} " + T("files", "个文件") }.Where(s => s != ""));
        BundleName.ToolTip = bundle == "" ? null : bundle;
        Entry.ToolTip = Entry.SelectedItem;
        Glyph.Data = Geometry.Parse(bundle.Length == 0 ?
            "M3,18 L3,21 L21,21 L21,18 M12,16 L12,3 M6,9 L12,3 18,9" :
            "M3,3 L10,3 10,10 3,10Z M15,3 L22,3 22,10 15,10Z M3,15 L10,15 10,22 3,22Z M15,15 L22,15 22,22 15,22Z");
    }

    private void Notice(string status, string detail, string color = "#6457DD")
    {
        Status.Text = status;
        Status.ToolTip = status;
        Detail.Text = detail;
        Detail.ToolTip = detail;
        Light.Fill = ColorOf(color);
    }

    private void ReadyMessage()
    {
        if (!ready)
        {
            if (lastError != "") Error(lastError);
            else Notice(T("Runtime needs attention", "运行环境尚未就绪"), hostProblem, "#CE752B");
        }
        else if (bundle == "")
            Notice(T("Ready to inspect", "运行环境已就绪"), T("Opening a bundle only checks its contents.",
                "选择文件后先检查内容，点击启动才会执行。"), "#129875");
        else if (Entry.SelectedIndex < 0)
            Notice(T("Choose an executable", "请选择一个可执行文件"), T("The bundle contains multiple ARM64 programs.",
                "应用中包含多个 ARM64 程序。"), "#CE752B");
        else if (!SchedulerReady)
            Error(sharedAvailable ? "shared-profile" : "shared-unavailable");
        else
            Notice(T("Ready to launch", "可以启动"), T("Detected profile", "识别到的配置") + "   ·   " +
                   Profile.Items[Array.IndexOf(Ids, detected)], "#129875");
    }

    private void UpdateControls()
    {
        bool loaded = bundle != "";
        UpdatePin();
        LivePanel.Visibility = running ? Visibility.Visible : Visibility.Collapsed;
        Settings.Visibility = DropArea.Visibility = running || home ? Visibility.Collapsed : Visibility.Visible;
        TitleText.Text = running ? T("Run monitor", "运行监视器") : home ? T("App library", "应用库") : T("Launch settings", "启动设置");
        Launch.IsEnabled = !busy && ready && loaded && SchedulerReady && Entry.SelectedIndex >= 0 &&
                           Adapter.SelectedIndex >= 0 && Profile.SelectedIndex >= 0;
        Settings.IsEnabled = LibraryNav.IsEnabled = SetupNav.IsEnabled = LibraryView.IsEnabled = !busy;
        OpenBlend.Visibility = CanRender ? Visibility.Visible : Visibility.Collapsed;
        ProjectPanel.Visibility = Rendering ? Visibility.Visible : Visibility.Collapsed;
        OpenBlend.IsEnabled = ProjectPanel.IsEnabled = !busy;
        ViewRender.Visibility = rendered != "" && CanRender ? Visibility.Visible : Visibility.Collapsed;
        ViewRender.IsEnabled = !busy;
        Launch.Content = Rendering ? T("Render PNG", "渲染 PNG") : T("Launch", "启动应用");
        BundleIcon.Width = BundleIcon.Height = Rendering ? 44 : 64;
        Remember.IsEnabled = !busy && loaded;
        KeepPreferences.Visibility = loaded && CanKeepPreferences ? Visibility.Visible : Visibility.Collapsed;
        KeepPreferences.IsEnabled = !busy && loaded && CanKeepPreferences;
        Entry.IsEnabled = Profile.IsEnabled = loaded;
        WindowSizePanel.Visibility = loaded && CanRequestSize ? Visibility.Visible : Visibility.Collapsed;
        Clear.IsEnabled = !busy && recent.Any(path => !Pinned(path));
        OpenFolder.IsEnabled = OpenZip.IsEnabled = Refresh.IsEnabled =
            Recent.IsEnabled = LanguageButton.IsEnabled = !busy;
        Stop.IsEnabled = running && !stopping;
        Report.IsEnabled = !busy && (safeSummary != "" || File.Exists(report));
        string hint = Selected switch {
            "unreal" => T("UE5 is experimental and may stop during startup. ", "UE5 仍在适配，可能在初始化时停止。"),
            "unity-mono" when SharedSelected =>
                T("Guest JIT uses shared workers only for read-only code. ",
                  "客体动态代码仅在只读执行阶段启用共享并行。"),
            "unity-mono" => T("Enables guest JIT and selected Windows fonts. ", "启用客体 JIT 和指定的 Windows 字体。"),
            "unity-il2cpp" => T("Shares selected Windows fonts read-only. ", "向客体只读提供指定的 Windows 字体。"),
            "gravitymark" => T("One million asteroids with TAA. ", "100 万颗小行星，启用 TAA。"),
            "blender" when Rendering => T("Cycles renders the saved frame. Auto-run scripts are off. ",
                                          "Cycles 渲染项目当前帧，禁用自动脚本。"),
            "blender" => T("Factory scene, no automatic scripts. ", "使用出厂场景，禁用自动脚本。"),
            "metalkit" => T("Up to 10,000 frames. ", "最多显示 10,000 帧。"),
            _ => ""
        };
        Warning.Text = (home ? "" : hint) + T("Only run trusted apps. Congeal has no sandbox.",
                                "仅运行可信来源的应用。Congeal 为实验性兼容层，不提供安全沙箱。");
    }

    private sealed record Preference(string Version, string Detected, string Entry,
                                      string Profile, int Scheduler, string GPU, int Size = 0, bool KeepPrefs = false, string Digest = "");
    private readonly Dictionary<string, Preference> preferences = new(StringComparer.OrdinalIgnoreCase);
    private string? PreferenceFile => StorePath("profiles.json");

    private void LoadPreferences()
    {
        preferences.Clear();
        if (PreferenceFile is not string path || !File.Exists(path)) return;
        try
        {
            if (new FileInfo(path).Length > 512000) return;
            var data = JsonSerializer.Deserialize<Dictionary<string, Preference>>(File.ReadAllText(path));
            if (data == null) return;
            foreach (var pair in data.Take(LibraryLimit))
            {
                var v = pair.Value;
                if (v == null || string.IsNullOrWhiteSpace(v.Entry) || !recent.Contains(pair.Key,
                    StringComparer.OrdinalIgnoreCase) || !Ids.Contains(v.Profile) || !Ids.Contains(v.Detected)
                    || v.Scheduler is < 0 or > 4 || v.Size is < 0 or > 2) continue;
                preferences[pair.Key] = v;
            }
        }
        catch (Exception ex) when (ex is IOException or JsonException or UnauthorizedAccessException) { }
    }

    private void WritePreferences()
    {
        if (PreferenceFile is not string path) return;
        try
        {
            SaveLocal(path, preferences, preferences.Count == 0);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            Notice(T("Could not save settings", "无法保存配置"),
                   T("The app can still run.", "仍可正常启动应用。"), "#CE752B");
        }
    }

    private void RestorePreference()
    {
        if (!preferences.TryGetValue(bundle, out var pref) || pref.Version != version ||
            pref.Detected != detected || !Entry.Items.Contains(pref.Entry)) return;
        var gpu = Adapter.Items.OfType<ComboBoxItem>().Where(x => (string)x.Content == pref.GPU).ToArray();
        if (gpu.Length != 1) return;
        Profile.SelectedIndex = Array.IndexOf(Ids, pref.Profile);
        Entry.SelectedItem = pref.Entry;
        Workers.SelectedIndex = pref.Scheduler;
        WindowSize.SelectedIndex = CanRequestSize ? pref.Size : 0;
        Adapter.SelectedItem = restoredAdapter = gpu[0];
        KeepPreferences.IsChecked = CanKeepPreferences && pref.KeepPrefs;
        Remember.IsChecked = true;
    }

    private void SavePreference(string digest = "")
    {
        if (Remember.IsChecked != true || Entry.SelectedItem is not string entry ||
            Adapter.SelectedItem is not ComboBoxItem gpu || !SchedulerReady || !recent.Contains(bundle)) return;
        preferences[bundle] = new Preference(version, detected, entry, Selected, Workers.SelectedIndex,
                                              (string)gpu.Content, SizeChoice, CanKeepPreferences && KeepPreferences.IsChecked == true, digest);
        WritePreferences();
    }

    private void RememberChanged(object sender, RoutedEventArgs e)
    {
        if (Remember.IsChecked == true && bundle.Length > 0 && !library.ContainsKey(bundle)) TrackBundle();
        else if (Remember.IsChecked != true && preferences.Remove(bundle)) WritePreferences();
    }

    private void History()
    {
        Recent.Children.Clear();
        EmptyRecent.Visibility = recent.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        foreach (var path in recent.Take(RecentLimit))
        {
            var title = new TextBlock { Text = AppName(path),
                Foreground = ColorOf("#E3E7FA"), TextTrimming = TextTrimming.CharacterEllipsis,
                Width = 153, FontSize = 13 };
            var button = new Button { Style = (Style)FindResource("SideAction"), Content = title, ToolTip = path,
                Background = !home && path == bundle ? ColorOf("#323856") : Brushes.Transparent,
                Padding = new Thickness(6, 10, 6, 10), Margin = new Thickness(0, 0, 0, 3) };
            button.Click += async (_, _) => await Inspect(path);
            Recent.Children.Add(button);
        }
        DrawLibrary();
    }

    private void SaveHistory()
    {
        History();
        UpdateControls();
        if (StorePath("recent.json") is not string history) return;
        try
        {
            SaveLocal(history, recent, recent.Count == 0);
            SaveLocal(StorePath("library.json")!, library, library.Count == 0);
            WritePreferences();
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            Notice(T("History was not saved", "无法保存历史记录"), T("The app can still run.", "仍可正常启动应用。"), "#CE752B");
        }
    }

    private string hostProblem = "";
    private bool cpuReady, gpuReady;
    private double stopTime;
    private void HostDetails()
    {
        static void SetLine(TextBlock line, string title, bool ok)
        {
            line.Text = (ok ? "✓   " : "–   ") + title;
            line.Foreground = ColorOf(ok ? "#D5EDEB" : "#FFD19B");
        }
        SetLine(Engine, T("ARM64 engine", "ARM64 翻译引擎"), cpuReady);
        SetLine(Graphics, T("Vulkan device", "Vulkan 图形设备"), gpuReady);
        SetLine(Compiler, T("Metal compiler", "Metal 编译器"), compiler);
        SetLine(Libraries, T("Guest libc++", "客体 libc++"), cxx);
        hostProblem = !cpuReady ? T("Check Unicorn 2.1.4 and the vectors build.", "请检查 Unicorn 2.1.4 和 vectors 引擎。") :
                      !gpuReady ? T("Check the Vulkan driver and backend DLL.", "请检查 Vulkan 驱动和后端 DLL。") :
                      T("Check the timed slice helper and Windows x64 runtime.", "请检查计时组件及 Windows x64 运行环境。");
    }

    private void Error(string key)
    {
        bool input = key is "invalid-app" or "choose-app" or "no-arm64" or "invalid-archive" or "missing-file";
        string message = key switch {
            "invalid-project" => T("Choose a trusted .blend file up to 512 MiB and Blender's default entry.",
                                     "请选择 512 MiB 以内的可信 .blend 项目，并使用 Blender 默认入口。"),
            "render-failed" => T("Could not verify the Cycles image. Check the camera and packed assets.",
                                   "无法验证 Cycles 渲染结果，请检查相机和打包资源。"),
            "preferences-busy" => T("Close the other session or turn off Keep app prefs.", "请先关闭该应用的另一个实例，或取消保留应用偏好。"),
            "preferences-invalid" => T("Could not verify app preferences. Turn off Keep app prefs to start fresh.", "无法验证应用偏好。可取消保留应用偏好后重新启动。"),
            "preferences-profile" => T("Use the detected Unity profile to keep app preferences.", "保留应用偏好时请使用检测到的 Unity 配置。"),
            "shared-profile" => T("Use cooperative or isolated scheduling with this runtime and profile.", "当前运行环境与配置组合需要协作或隔离调度。"),
            "shared-unavailable" => T("Shared workers need an updated runtime. Choose cooperative scheduling.", "此运行环境不支持共享内存并行，请选择协作调度。"),
            "missing-runtime" => T("Keep the complete Congeal folder together.", "请保留完整的 Congeal 文件夹，不要单独移动 EXE。"),
            "missing-python" when File.Exists(Path.Combine(Worker.Root, "local-files.json")) =>
                T("Restore the bundled Python runtime.", "请还原启动器目录内的 Python 运行环境。"),
            "missing-python" => T("Install 64-bit Python 3.11+ with Unicorn or set CONGEAL_PYTHON.",
                                  "需要已安装 Unicorn 的 64 位 Python 3.11+，可设置 CONGEAL_PYTHON。"),
            "missing-file" => T("This item may have moved. Choose it again.", "找不到应用，请重新选择文件夹。"),
            "no-arm64" => T("No ARM64 executable was found. Intel-only builds cannot run.",
                            "没有找到 ARM64 可执行文件，暂不支持纯 Intel 版本。"),
            "invalid-archive" => T("Choose a plain ZIP with one Mac app or an expanded .app folder.",
                                   "请选择只包含一个 Mac 应用的普通 ZIP 或已解压的 .app 文件夹。"),
            "insufficient space for app" => T("There is too little disk space to import this app.", "磁盘剩余空间不足。"),
            "archive-size" or "expanded bundle exceeds import budget" => T("The ZIP import limit is 12 GiB.", "ZIP 导入上限为 12 GiB。"),
            "invalid-app" or "choose-app" or "choose an archive containing one application" =>
                T("Select one .app folder with Contents and Info.plist.", "请选一个包含 Contents 和 Info.plist 的 .app 文件夹。"),
            _ => T("Check the runtime, selected profile and local dependencies.", "请检查运行环境、所选配置和本地依赖。")
        };
        Notice(input ? T("Cannot open app", "无法打开应用") : T("Could not continue", "无法继续"), message, "#CA513F");
    }

    private string StopReason(JsonElement e) => Text(e, "reason") switch {
        "AppKitEventLoop" => T("Try the MetalKit profile.", "可试用 MetalKit 配置。"),
        "UnresolvedImport" => T("A required macOS function is missing. See report.", "缺少所需的 macOS 函数，详见报告。"),
        "missing-api" => T("This app uses an unsupported API. See report.", "应用调用了暂不支持的接口，详见报告。"),
        "GuestTimeout" => T("Time limit reached. Check the selected profile.", "运行超时，请检查所选的应用配置。"),
        "MemoryError" => T("Low system memory. Close other apps and retry.", "可用内存不足，请关闭其他应用后重试。"),
        "gpu-memory" => T("Insufficient video memory. Free GPU resources and retry.", "显存不足，请关闭其他图形应用后重试。"),
        "gpu-lost" => T("GPU connection lost. Check the Vulkan driver.", "显卡连接已中断，请检查 Vulkan 驱动。"),
        "shader" => T("A shader failed to compile. See report.", "着色器编译失败，详见报告。"),
        "metal" => T("Metal operation failed. See report.", "Metal 操作失败，详见报告。"),
        "text-runtime" => T("Check the Python regex package.", "请检查 Python 的 regex 组件。"),
        _ => T("Exit code ", "退出码 ") + Number(e, "exitCode") + "   ·   " + T("See report", "详见报告")
    };

    private void Message(JsonElement e)
    {
        switch (Text(e, "event"))
        {
            case "doctor":
                ready = Flag(e, "ready");
                cpuReady = Flag(e.GetProperty("cpu"), "ready");
                var gpu = e.GetProperty("vulkan");
                gpuReady = Flag(gpu, "ready");
                var optional = e.GetProperty("optional");
                compiler = Flag(optional, "mslCompiler");
                sharedAvailable = Flag(optional, "sharedWorkers");
                sparseAvailable = Flag(optional, "sparseWorkers");
                cxx = Flag(optional, "guestLibcxx");
                Adapter.Items.Clear();
                foreach (var row in e.GetProperty("adapters").EnumerateArray())
                {
                    var option = new ComboBoxItem { Content = Text(row, "name"), Tag = Number(row, "index").ToString() };
                    option.ToolTip = $"[{option.Tag}] {option.Content}";
                    Adapter.Items.Add(option);
                    if (Number(row, "index") == Number(gpu, "index")) Adapter.SelectedItem = option;
                }
                defaultAdapter = Adapter.SelectedIndex;
                restoredAdapter = null;
                hostChecked = true;
                HostDetails();
                ReadyMessage();
                break;
            case "bundle":
                bundle = Text(e, "path");
                name = Text(e, "name");
                version = Text(e, "version");
                files = (int)Number(e, "files");
                detected = Text(e, "profile");
                SetIcon(Text(e, "icon"));
                Profile.SelectedIndex = Array.IndexOf(Ids, detected);
                Entry.ItemsSource = e.GetProperty("candidates").EnumerateArray().Select(item => item.GetString()).ToList();
                defaultEntry = Text(e, "entry");
                Entry.SelectedItem = defaultEntry;
                RestorePreference();
                BundleDetails();
                ReadyMessage();
                TrackBundle();
                break;
            case "import":
                Progress.IsIndeterminate = false;
                Progress.Value = Number(e, "percent");
                ClockText.Text = $"{Progress.Value}%";
                break;
            case "starting":
                SavePreference(Text(e, "entryDigest"));
                report = Text(e, "report");
                break;
            case "progress":
                progressTime = elapsed.Elapsed.TotalSeconds;
                LiveStats.UpdateStats(e, name, zh, true);
                threads = Number(e, "threads");
                ReadCounters(e);
                if (!stopping)
                {
                    long libs = Number(e, "libraries"), pipelines = Number(e, "pipelines"), mib = Number(e, "mappedMiB");
                    bool loading = frames + draws + dispatches == 0;
                    string detail = loading
                        ? T($"{threads} guest threads    ·    {mib:N0} MiB mapped    ·    {libs:N0} libraries    ·    {pipelines:N0} pipelines",
                            $"{threads} 个客体线程    ·    映射 {mib:N0} MiB    ·    {libs:N0} 个着色器库    ·    {pipelines:N0} 条管线")
                        : LiveCounters();
                    if (loading) detail += Peak();
                    Notice(frames > 0 ? T("Rendering", "正在渲染") :
                           !loading ? T("Processing GPU work", "正在处理 GPU 任务") :
                           libs + pipelines > 0 ? T("Preparing graphics", "正在准备图形资源") : T("Loading app", "正在加载应用"),
                           detail, frames > 0 ? "#129875" : "#6457DD");
                    if (loading && pipelines > 0 && captureLoading != null)
                    {
                        captureLoading("loading");
                        captureLoading = null;
                    }
                }
                break;
            case "finished":
                ReadCounters(e);
                safeSummary = BuildSummary(e, Selected, Workers.SelectedIndex);
                result = Text(e, "status");
                report = Text(e, "report");
                ended = true;
                failed = Number(e, "exitCode") != 0 || result == "blocked";
                if (failed)
                {
                    Notice(T("App stopped", "应用已中止"), StopReason(e), "#CA513F");
                }
                else if (Rendering && Text(e, "rendered") is string image && image != "")
                {
                    rendered = image;
                    renderHash = Text(e, "renderSha256");
                    string size = $"{Number(e, "renderWidth")} × {Number(e, "renderHeight")}";
                    string samples = T($"{Number(e, "samples")} samples", $"{Number(e, "samples")} 次采样");
                    Notice(T("PNG saved", "已保存 PNG"), $"Cycles    ·    {size}    ·    {samples}    ·    MSL {Text(e, "renderMSL")}",
                           "#129875");
                }
                else Notice(result switch {
                    "cancelled" => T("Stopped", "已停止"),
                    "window-closed" => T("Window closed", "窗口已关闭"),
                    "frame-limit" => T("Frame limit reached", "已达到帧数上限"),
                    _ => T("App exited", "应用已退出")
                } + (e.TryGetProperty("savedPreferences", out _) ?
                    T($"  ·  {Number(e, "savedPreferences")} prefs saved", $"  ·  已保存 {Number(e, "savedPreferences")} 项偏好") : ""),
                    Counters() + SchedulingResult() + DisplaySizes(e), "#129875");
                RecordSummary();
                break;
            case "error":
                failed = true;
                string code = Text(e, "code");
                if (!hostChecked && bundle == "") lastError = code;
                if (code == "entry-changed")
                {
                    if (preferences.TryGetValue(bundle, out var saved))
                    {
                        preferences[bundle] = saved with { Digest = "" };
                        WritePreferences();
                    }
                    ReviewSetup();
                }
                else Error(code);
                break;
        }
    }

    private void ReadCounters(JsonElement e)
    {
        frames = Number(e, "frames");
        draws = Number(e, "draws");
        dispatches = Number(e, "dispatches");
        swapFrames = Number(e, "swapchain");
        peakEngines = Number(e, "maxConcurrentEngines");
        sharedSlices = Number(e, "sharedSlices");
        sharedFallbacks = Number(e, "sharedFallbacks");
        committedSlices = Number(e, "committedSlices");
        fps = Metric(e, "fps");
    }

    private string Peak() => peakEngines > 1
        ? T($"    ·    Peak {peakEngines} concurrent", $"    ·    峰值并行 {peakEngines} 路") : "";

    private string LiveCounters() =>
        T($"{threads} guest threads    ·    ", $"{threads} 个客体线程    ·    ") + Counters() + Peak();

    private string Counters() =>
        (fps is double n ? (ended ? T("Avg ", "平均 ") : "") + $"{n:N2} FPS    ·    " : "") +
        T($"{frames:N0} frames    ·    {draws:N0} draws    ·    {dispatches:N0} dispatches",
                                   $"{frames:N0} 帧    ·    {draws:N0} 次绘制    ·    {dispatches:N0} 次计算");

    private string DisplaySizes(JsonElement e)
    {
        long w = Number(e, "drawableWidth"), h = Number(e, "drawableHeight");
        long sw = Number(e, "swapWidth"), sh = Number(e, "swapHeight");
        if (w <= 0 || h <= 0 || sw <= 0 || sh <= 0) return "";
        return w == sw && h == sh ? $"    ·    {w} × {h}" :
            T($"    ·    Rendered {w} × {h}, shown {sw} × {sh}",
              $"    ·    渲染 {w} × {h}，显示 {sw} × {sh}");
    }

    private string SchedulingResult()
    {
        if (Workers.SelectedIndex < 1) return "";
        string summary = peakEngines > 1
            ? T($"    ·    Peak {peakEngines} concurrent", $"    ·    峰值并行 {peakEngines} 路")
            : T("    ·    No overlap", "    ·    未观察到并行");
        if (SharedSelected)
        {
            if (sharedSlices > 0)
                summary += T($"    ·    {sharedSlices:N0} shared slices", $"    ·    共享执行 {sharedSlices:N0} 次");
            if (sharedFallbacks > 0)
                summary += T($"    ·    Fallbacks {sharedFallbacks:N0}", $"    ·    回退 {sharedFallbacks:N0} 次");
            else if (sharedSlices == 0)
                summary += T("    ·    No shared work", "    ·    未进入共享执行");
        }
        return summary;
    }

    private async Task Invoke(string[] parameters)
    {
        busy = true;
        failed = false;
        Progress.Visibility = Visibility.Visible;
        Progress.IsIndeterminate = true;
        ClockText.Text = "";
        UpdateControls();
        int code = -1;
        try { code = await worker.Run(parameters, Message); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or InvalidOperationException or Win32Exception)
        {
            worker.Kill();
        }
        finally
        {
            if (stopping && !ended)
                Notice(T("Process stopped", "进程已停止"), T("A partial run may have no report.", "本次运行可能没有生成完整报告。"), "#CE752B");
            else if (code != 0 && !ended && !failed && !(parameters[0] == "doctor" && hostChecked))
            {
                string error = code switch { -2 => "missing-runtime", -3 => "missing-python", _ => "launch-failed" };
                if (parameters[0] == "doctor") lastError = error;
                failed = true;
                Error(error);
            }
            Progress.Visibility = Visibility.Collapsed;
            busy = false;
            if (!running) ClockText.Text = "";
            UpdateControls();
        }
    }

    private async Task Doctor()
    {
        ready = ended = hostChecked = false;
        lastError = "";
        Notice(T("Checking runtime", "正在检查运行环境"), "ARM64    ·    Vulkan    ·    Metal");
        await Invoke(new[] { "doctor" });
        DrawLibrary();
    }

    private async Task Inspect(string path)
    {
        if (busy) return;
        ShowPage(false);
        ended = false;
        bundle = name = version = report = detected = safeSummary = defaultEntry = "";
        project = rendered = ProjectName.Text = "";
        ProjectName.ToolTip = null;
        Samples.SelectedIndex = 1;
        Entry.ItemsSource = null;
        if (restoredAdapter != null && Adapter.SelectedItem == restoredAdapter)
            Adapter.SelectedIndex = defaultAdapter;
        restoredAdapter = null;
        Remember.IsChecked = KeepPreferences.IsChecked = false;
        SetIcon("");
        Profile.SelectedIndex = Workers.SelectedIndex = WindowSize.SelectedIndex = 0;
        BundleDetails();
        History();
        Notice(T("Inspecting app", "正在检查应用"), T("Looking for an ARM64 executable…", "正在识别 ARM64 可执行文件…"));
        await Invoke(new[] { "inspect", path });
    }

    private async Task RunApp(int limit = 0, string? expected = null)
    {
        if (!Launch.IsEnabled || Entry.SelectedItem is not string entry || Adapter.SelectedItem is not ComboBoxItem gpu) return;
        result = report = safeSummary = rendered = "";
        fps = null;
        ended = stopping = false;
        running = true;
        LiveStats.UpdateStats(default, name, zh, true);
        frames = draws = dispatches = swapFrames = threads = 0;
        Notice(T("Starting app", "正在启动应用"), T("Shader compilation can take a few minutes.", "首次编译着色器可能需要几分钟。"));
        elapsed.Restart();
        timer.Start();
        try
        {
            peakEngines = sharedSlices = sharedFallbacks = committedSlices = 0;
            var args = new List<string> { "run", bundle, "--entry", entry, "--gpu", (string)gpu.Tag,
                "--profile", Selected, "--control", "--workers", new[] { "1", "2", "4", "2", "4" }[Workers.SelectedIndex],
                "--frames", limit.ToString(CultureInfo.InvariantCulture) };
            if (SharedSelected) args.Add("--shared-workers");
            if (Remember.IsChecked == true && !Rendering) args.Add("--remember-entry");
            if (expected != null) args.AddRange(new[] { "--expect-entry", expected });
            if (Rendering)
                args.AddRange(new[] { "--blend", project, "--samples", SampleCount.ToString(CultureInfo.InvariantCulture) });
            if (limit == 0 && CanKeepPreferences && KeepPreferences.IsChecked == true) args.Add("--keep-preferences");
            if (CanRequestSize)
            {
                args.Add("--resolution");
                args.Add(new[] { "540p", "720p", "1080p" }[SizeChoice]);
            }
            await Invoke(args.ToArray());
        }
        finally
        {
            timer.Stop();
            elapsed.Stop();
            ClockText.Text = elapsed.Elapsed.ToString(@"hh\:mm\:ss");
            running = stopping = false;
            Stop.Content = T("Stop", "停止");
            UpdateControls();
        }
    }

    private async Task RequestStop()
    {
        if (!running) return;
        if (stopping) { worker.Kill(); Stop.IsEnabled = false; return; }
        stopping = true;
        stopTime = elapsed.Elapsed.TotalSeconds;
        Stop.IsEnabled = false;
        Notice(T("Stopping", "正在停止"), T("Waiting for the next runtime checkpoint.", "等待客体到达下一个可中断位置。"));
        await worker.Stop();
    }

    private async void LoadedWindow(object sender, RoutedEventArgs e)
    {
        await Doctor();
        if (testing) { await SelfTest(); return; }
        if (arguments.Length == 1 && (Directory.Exists(arguments[0]) || File.Exists(arguments[0])))
            await Inspect(Path.GetFullPath(arguments[0]));
    }

    private async void PickFolder(object sender, RoutedEventArgs e)
    {
        var picker = new OpenFolderDialog { Title = T("Choose a Mac .app folder", "选择 Mac 的 .app 文件夹") };
        if (picker.ShowDialog(this) == true) await Inspect(picker.FolderName);
    }

    private async void PickZip(object sender, RoutedEventArgs e)
    {
        var picker = new OpenFileDialog { Filter = "ZIP (*.zip)|*.zip", CheckFileExists = true };
        if (picker.ShowDialog(this) == true) await Inspect(picker.FileName);
    }

    private void ChooseProject(string path)
    {
        if (busy || !CanRender) return;
        project = path;
        rendered = report = safeSummary = "";
        ProjectName.Text = Path.GetFileName(path);
        ProjectName.ToolTip = path;
        UpdateControls();
        ReadyMessage();
    }

    private void PickBlend(object sender, RoutedEventArgs e)
    {
        var picker = new OpenFileDialog { Filter = "Blender (*.blend)|*.blend", CheckFileExists = true,
            Title = T("Choose a trusted Blender project", "选择来源可信的 Blender 项目") };
        if (picker.ShowDialog(this) == true) ChooseProject(picker.FileName);
    }

    private void CloseBlend(object sender, RoutedEventArgs e) => ChooseProject("");

    private Window RenderPreview()
    {
        string folder = Path.GetFullPath(Path.Combine(Worker.Root, "target", "desktop", "renders"));
        string file = Path.GetFullPath(rendered);
        if (!String.Equals(Path.GetDirectoryName(file), folder, StringComparison.OrdinalIgnoreCase) ||
            !String.Equals(Path.GetFileName(file), Path.GetFileNameWithoutExtension(report) + ".png", StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException();
        byte[] bytes;
        using (var source = File.OpenRead(file))
        {
            if (source.Length is <= 0 or > 134217728) throw new InvalidDataException();
            bytes = new byte[checked((int)source.Length)];
            source.ReadExactly(bytes);
        }
        string digest = Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(bytes));
        if (!digest.Equals(renderHash, StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException();
        using var stream = new MemoryStream(bytes, writable: false);
        var decoder = new PngBitmapDecoder(stream, BitmapCreateOptions.PreservePixelFormat, BitmapCacheOption.OnLoad);
        var image = decoder.Frames[0];
        image.Freeze();
        var window = new Window { Owner = this, Title = $"Cycles  ·  {image.PixelWidth} × {image.PixelHeight}",
            Width = Math.Min(1040, SystemParameters.WorkArea.Width * 0.9),
            Height = Math.Min(770, SystemParameters.WorkArea.Height * 0.9),
            Background = ColorOf("#171D30"), WindowStartupLocation = WindowStartupLocation.CenterOwner };
        var content = new DockPanel();
        var footer = new DockPanel { Margin = new Thickness(18, 12, 18, 12) };
        var save = new Button { Content = T("Save a copy…", "另存为…"), Padding = new Thickness(18, 6, 18, 6) };
        save.Click += (_, _) =>
        {
            var dialog = new SaveFileDialog { Filter = "PNG (*.png)|*.png", FileName = "Cycles.png", OverwritePrompt = true };
            if (dialog.ShowDialog(window) != true) return;
            try
            {
                using var copy = dialog.OpenFile();
                copy.Write(bytes);
            }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or NotSupportedException)
            {
                MessageBox.Show(window, T("The image could not be saved.", "无法保存图片。"));
            }
        };
        DockPanel.SetDock(save, Dock.Right);
        footer.Children.Add(save);
        footer.Children.Add(new TextBlock { Text = Path.GetFileName(file), ToolTip = file, VerticalAlignment = VerticalAlignment.Center,
            Foreground = ColorOf("#C8CFE7"), TextTrimming = TextTrimming.CharacterEllipsis, Margin = new Thickness(0,0,12,0) });
        DockPanel.SetDock(footer, Dock.Bottom);
        content.Children.Add(footer);
        content.Children.Add(new Image { Source = image, Stretch = Stretch.Uniform });
        window.Content = content;
        return window;
    }

    private void ShowRender(object sender, RoutedEventArgs e)
    {
        try { RenderPreview().ShowDialog(); }
        catch (Exception error) when (error is IOException or InvalidDataException or UnauthorizedAccessException
                                      or ArgumentException or NotSupportedException or FileFormatException)
        {
            Error("render-failed");
        }
    }

    private void DragFile(object sender, DragEventArgs e)
    {
        e.Effects = !busy && e.Data.GetDataPresent(DataFormats.FileDrop)
                    && e.Data.GetData(DataFormats.FileDrop) is string[] { Length: 1 }
                    ? DragDropEffects.Copy : DragDropEffects.None;
        e.Handled = true;
    }

    private async void DropFile(object sender, DragEventArgs e)
    {
        e.Handled = true;
        if (!busy && e.Data.GetData(DataFormats.FileDrop) is string[] { Length: 1 } paths)
        {
            if (!home && CanRender && Path.GetExtension(paths[0]).Equals(".blend", StringComparison.OrdinalIgnoreCase))
                ChooseProject(paths[0]);
            else await Inspect(paths[0]);
        }
    }

    private void EntryChanged(object sender, SelectionChangedEventArgs e)
    {
        if (!IsLoaded || busy) return;
        KeepPreferences.IsChecked = false;
        Entry.ToolTip = Entry.SelectedItem;
        UpdateControls();
        ReadyMessage();
    }

    private void ProfileChanged(object sender, SelectionChangedEventArgs e)
    {
        if (!IsLoaded || busy || translating) return;
        UpdateControls();
        if (bundle != "" && Profile.SelectedIndex >= 0 && Workers.SelectedIndex >= 0)
            ReadyMessage();
    }

    private async void CheckHost(object sender, RoutedEventArgs e) => await Doctor();
    private async void StartGame(object sender, RoutedEventArgs e) => await RunApp();
    private async void StopGame(object sender, RoutedEventArgs e) => await RequestStop();
    private void ClearHistory(object sender, RoutedEventArgs e)
    {
        foreach (string path in recent.Where(path => !Pinned(path)).ToArray()) RemoveRecord(path);
        SaveHistory();
    }
    private void SwitchLanguage(object sender, RoutedEventArgs e)
    {
        zh = !zh;
        Translate();
        if (!ended) ReadyMessage();
        if (StorePath("language.json") is not string file) return;
        try { SaveLocal(file, zh ? "zh" : "en", false); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            Notice(T("Language changed for this session", "已切换界面语言"),
                   T("Could not save the language on this PC.", "无法保存语言设置，本次启动仍可使用。"), "#CE752B");
        }
    }

    private static readonly string[] Modes = { "cooperative", "isolated-2", "isolated-4", "shared-2", "shared-4" };

    private static string BuildSummary(JsonElement e, string profile, int schedule, bool cached = false)
    {
        // Only numeric counters and known enum literals cross this boundary.
        // Never add guest strings, device names, file names or paths here.
        string status = Text(e, cached ? "result" : "status") switch {
            "guest-exited" => "guest-exited", "cancelled" => "cancelled",
            "window-closed" => "window-closed", "frame-limit" => "frame-limit",
            "png-limit" => "png-limit", "blocked" => "blocked", _ => "unknown"
        };
        string reason = Text(e, "reason") switch {
            "UnresolvedImport" or "unresolved-import" => "unresolved-import", "GuestTimeout" or "timeout" => "timeout",
            "AppKitEventLoop" or "event-loop" => "event-loop", "MemoryError" or "host-memory" => "host-memory",
            "gpu-memory" => "gpu-memory", "gpu-lost" => "gpu-lost", "text-runtime" => "text-runtime",
            "metal" => "metal", "shader" => "shader", "missing-api" => "missing-api", _ => "unknown"
        };
        var summary = new Dictionary<string, object> {
            ["schema"] = "congeal-desktop-1",
            ["profile"] = Ids.Contains(profile) ? profile : "unknown",
            ["scheduler"] = schedule >= 0 && schedule < Modes.Length ? Modes[schedule] : "unknown",
            ["result"] = status,
        };
        if (status == "blocked" || Number(e, "exitCode") != 0 || cached && e.TryGetProperty("reason", out _))
            summary["reason"] = reason;
        foreach (string key in new[] { "frames", "swapchain", "draws", "dispatches", "submissions",
                                       "requestedWidth", "requestedHeight", "swapWidth", "swapHeight",
                                       "drawableWidth", "drawableHeight", "renderWidth", "renderHeight", "samples",
                                       "pipelineFailures", "versionFallbacks", "guestThreads", "guestCPUs",
                                       "guestBlockVisits", "sharedBlocks", "gpuTimedBatches", "backendBatches",
                                       "maxConcurrentEngines", "nativeRounds", "committedSlices",
                                       "sharedSlices", "replayedSlices", "sharedFallbacks", "mappedRounds",
                                       "mappedHeapRounds", "peakHeapMappings", "sparseTouches",
                                       "jitRounds", "jitChecks", "jitRetirements" })
            if (e.TryGetProperty(key, out var item) && item.ValueKind == JsonValueKind.Number &&
                item.TryGetInt64(out var n) && n >= 0)
                summary[key] = n;
        foreach (string key in new[] { "elapsedSeconds", "presentationSeconds", "fps", "overlapSeconds",
                                       "largeOverlapSeconds", "sharedBuildSeconds" })
            if (Metric(e, key) is double n) summary[key] = n;
        foreach (string key in new[] { "gpu", "wait", "workerCPU", "hostThread", "largeWidth1",
                                       "largeWidth2", "largeWidth3", "largeWidth4" })
            if (Metric(e, key + (cached ? "Milliseconds" : "Nanoseconds")) is double time)
                summary[key + "Milliseconds"] = cached ? time : Math.Round(time / 1e6, 3);
        return JsonSerializer.Serialize(summary, new JsonSerializerOptions { WriteIndented = true });
    }

    // A library file can be edited outside Congeal. Rebuild the summary from
    // the same allowlist instead of trusting cached JSON or reading a stored path.
    private static string ReadSummary(string? json)
    {
        if (string.IsNullOrEmpty(json) || json.Length > 16000) return "";
        try
        {
            using var doc = JsonDocument.Parse(json);
            var data = doc.RootElement;
            if (data.ValueKind != JsonValueKind.Object || Text(data, "schema") != "congeal-desktop-1") return "";
            return BuildSummary(data, Text(data, "profile"), Array.IndexOf(Modes, Text(data, "scheduler")), true);
        }
        catch (JsonException) { return ""; }
    }

    private Window ReportWindow(string? previous = null)
    {
        string contents = previous ?? safeSummary;
        TextBox Viewer(string text) => new() {
            Text = text, IsReadOnly = true, IsUndoEnabled = false, FontFamily = new FontFamily("Consolas"),
            FontSize = 14, HorizontalScrollBarVisibility = ScrollBarVisibility.Auto,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Padding = new Thickness(16),
            BorderThickness = new Thickness(0)
        };
        var tabs = new TabControl { FontSize = 14 };
        var summaryText = Viewer(contents);
        var fullText = Viewer("");
        var safe = new TabItem { Header = T("Shareable summary", "可分享摘要"), Content = summaryText,
                                 Padding = new Thickness(18, 8, 18, 8) };
        var local = new TabItem { Header = T("Full report · private", "完整报告 · 仅本机"), Content = fullText,
                                  Padding = new Thickness(18, 8, 18, 8) };
        var note = new TextBlock {
            TextWrapping = TextWrapping.Wrap, FontSize = 14
        };
        var select = new Button { Content = T("Select summary", "选中摘要"), HorizontalAlignment = HorizontalAlignment.Left };
        var close = new Button { Content = T("Close", "关闭"), IsCancel = true, HorizontalAlignment = HorizontalAlignment.Right };
        select.Style = close.Style = (Style)FindResource(typeof(Button));
        select.FontSize = close.FontSize = 14;
        select.MinWidth = close.MinWidth = 94;
        var row = new DockPanel { LastChildFill = false };
        DockPanel.SetDock(close, Dock.Right);
        row.Children.Add(close);
        row.Children.Add(select);
        var panel = new DockPanel { Background = ColorOf("#F5F6FA") };
        note.Margin = new Thickness(20, 20, 20, 14);
        row.Margin = new Thickness(20, 14, 20, 20);
        tabs.Margin = new Thickness(20, 0, 20, 0);
        DockPanel.SetDock(note, Dock.Top);
        DockPanel.SetDock(row, Dock.Bottom);
        panel.Children.Add(note);
        panel.Children.Add(row);
        panel.Children.Add(tabs);
        var viewer = new Window {
            Title = (previous == null ? T("Run report", "本次运行报告") : T("Last run", "上次运行")) + " · Congeal", Owner = this,
            Width = 720, Height = 610, MinWidth = 480, MinHeight = 360, ShowInTaskbar = false,
            WindowStartupLocation = WindowStartupLocation.CenterOwner, Background = ColorOf("#F5F6FA"),
            Content = panel, FontFamily = FontFamily
        };
        select.Click += (_, _) => { tabs.SelectedItem = safe; summaryText.Focus(); summaryText.SelectAll(); };
        tabs.SelectionChanged += (_, _) => {
            if (tabs.SelectedItem == safe)
            {
                note.Foreground = ColorOf("#166D58");
                note.Text = T("Only the profile and run statistics appear here. Select the summary and press Ctrl+C to copy it. Nothing is uploaded.",
                              "摘要只含配置类型和运行统计。选中后按 Ctrl+C 复制，不会自动上传。");
                select.Visibility = Visibility.Visible;
            }
            else if (tabs.SelectedItem is TabItem { Content: PerformanceView })
            {
                note.Foreground = ColorOf("#495578");
                note.Text = T("Totals cover this run including startup. Average FPS uses the interval between presentations. A dash means no sample.",
                              "累计时间包含启动阶段。平均帧率仅使用实际呈现帧之间的间隔。横线表示暂无采样。");
                select.Visibility = Visibility.Visible;
            }
            else if (tabs.SelectedItem == local)
            {
                select.Visibility = Visibility.Collapsed;
                note.Foreground = ColorOf("#994224");
                note.Text = T("This local file may include names, paths and guest data. Review it before sharing.",
                              "完整报告可能包含名称、路径和应用数据，分享前请检查内容。");
                if (fullText.Text.Length == 0)
                {
                    try { fullText.Text = File.ReadAllText(report); }
                    catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
                    { fullText.Text = T("Report unavailable.", "无法读取报告。"); }
                }
            }
        };
        if (contents != "")
        {
            using var summary = JsonDocument.Parse(contents);
            var view = new PerformanceView();
            var data = summary.RootElement;
            int profile = Array.IndexOf(Ids, Text(data, "profile")), mode = Array.IndexOf(Modes, Text(data, "scheduler"));
            string profileName = profile < 0 ? "—" : (string)Profile.Items[profile];
            string modeName = mode < 0 ? "—" : (string)Workers.Items[mode];
            view.UpdateStats(data, profileName + "   ·   " + modeName, zh, false);
            tabs.Items.Add(new TabItem { Header = T("Performance", "性能概览"), Content = view,
                                         Padding = new Thickness(18, 8, 18, 8) });
            tabs.Items.Add(safe);
        }
        if (previous == null) tabs.Items.Add(local);
        tabs.SelectedIndex = 0;
        return viewer;
    }

    private void OpenReport(object sender, RoutedEventArgs e)
    {
        if (safeSummary == "" && !File.Exists(report)) { Report.IsEnabled = false; return; }
        ReportWindow().ShowDialog();
    }

    private void ClosingWindow(object? sender, CancelEventArgs e)
    {
        if (!busy) return;
        if (!running) { e.Cancel = true; return; }
        if (MessageBox.Show(this, T("Stop the running app and close Congeal? Unsaved changes will be lost.",
                                    "强制停止应用并关闭 Congeal？未保存的更改会丢失。"),
                            "Congeal", MessageBoxButton.YesNo, MessageBoxImage.Warning, MessageBoxResult.No)
            != MessageBoxResult.Yes) { e.Cancel = true; return; }
        worker.Kill();
    }

    // Explicit local integration mode. Normal file arguments can only inspect.
    private async Task SelfTest()
    {
        int code = 1;
        try
        {
            string dir = Path.Combine(Worker.Root, "target", "desktop", "smoke", Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(dir);
            void Capture(string stage, FrameworkElement? source = null)
            {
                UpdateLayout();
                var surface = source ?? (FrameworkElement)Content;
                var bitmap = new RenderTargetBitmap((int)surface.ActualWidth, (int)surface.ActualHeight,
                     96, 96, PixelFormats.Pbgra32);
                bitmap.Render(surface);
                var png = new PngBitmapEncoder();
                png.Frames.Add(BitmapFrame.Create(bitmap));
                using var file = File.Create(Path.Combine(dir, stage + ".png"));
                png.Save(file);
            }
            bool checkLibrary = arguments.Contains("--library");
            if (checkLibrary) testStore = dir;
            Capture("empty");
            await Inspect(Path.GetFullPath(arguments[1]));
            if (arguments.Contains("--settings") && Launch.IsEnabled)
            {
                testStore = dir;
                Remember.IsChecked = true;
                Workers.SelectedIndex = 1;
                if (KeepPreferences.IsVisible != CanKeepPreferences || KeepPreferences.IsChecked != false) return;
                KeepPreferences.IsChecked = CanKeepPreferences;
                int chosen = CanRequestSize ? 2 : 0;
                if (WindowSizePanel.IsVisible != CanRequestSize || SizeChoice != 0) return;
                WindowSize.SelectedIndex = chosen;
                SavePreference();
                LoadPreferences();
                var saved = preferences[bundle];
                preferences[bundle] = saved with { GPU = "" };
                await Inspect(Path.GetFullPath(arguments[1]));
                if (Remember.IsChecked == true || KeepPreferences.IsChecked == true || Workers.SelectedIndex != 0 || SizeChoice != 0) return;
                preferences[bundle] = saved;
                await Inspect(Path.GetFullPath(arguments[1]));
                if (Remember.IsChecked != true || KeepPreferences.IsChecked != CanKeepPreferences ||
                    Workers.SelectedIndex != 1 || SizeChoice != chosen) return;
                KeepPreferences.IsChecked = false;
                Remember.IsChecked = false;
                RememberChanged(Remember, new RoutedEventArgs());
                if (File.Exists(PreferenceFile) || preferences.Count != 0) return;
                Workers.SelectedIndex = WindowSize.SelectedIndex = 0;
            }
            if (arguments.Contains("--720p") || arguments.Contains("--1080p"))
            {
                if (!CanRequestSize) return;
                WindowSize.SelectedIndex = arguments.Contains("--1080p") ? 2 : 1;
            }
            if (arguments.Contains("--shared-two")) Workers.SelectedIndex = 3;
            else if (arguments.Contains("--shared")) Workers.SelectedIndex = 4;
            else if (arguments.Contains("--isolated")) Workers.SelectedIndex = 1;
            bool keep = arguments.Contains("--keep-preferences");
            if (keep && (!CanKeepPreferences || !arguments.Contains("--cancel"))) return;
            KeepPreferences.IsChecked = keep;
            int blendArg = Array.IndexOf(arguments, "--blend");
            if (blendArg >= 0)
            {
                if (!CanRender || !OpenBlend.IsVisible || blendArg+1 >= arguments.Length || ProjectPanel.IsVisible) return;
                ChooseProject(Path.GetFullPath(arguments[blendArg+1]));
                if (!Rendering || !ProjectPanel.IsVisible || SampleCount != 16) return;
                Samples.SelectedIndex = 0;
                ClearBlend.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                if (Rendering || ProjectPanel.IsVisible) return;
                ChooseProject(Path.GetFullPath(arguments[blendArg+1]));
                if (!Rendering || SampleCount != 4 || Launch.Content.ToString() != T("Render PNG", "渲染 PNG")) return;
            }
            if (checkLibrary)
            {
                if (!Launch.IsEnabled || Rendering || !PinButton.IsVisible) return;
                string original = bundle;
                PinButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                Remember.IsChecked = true;
                SavePreference();
                // Exercise eviction without running or even opening any of the placeholder paths.
                for (int i = 0; i <= RecentLimit; i++)
                    recent.Insert(0, Path.Combine(dir, $"other-{i}.app"));
                TrimHistory();
                SaveHistory();
                LoadHistory();
                LoadPreferences();
                if (recent.Count != RecentLimit + 1 || !Pinned(original) || !preferences.ContainsKey(original)) return;
                LibraryNav.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                FindApp.Text = "other-";
                if (LibraryItems.Children.Count != RecentLimit) return;
                ClearSearch.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                Clear.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                LoadHistory();
                LoadPreferences();
                if (!home || !Pinned(original) || !preferences.ContainsKey(original) ||
                    LibraryItems.Children.Count != 1 || recent.Count != 1) return;
                Capture("pinned");
                // A GPU mismatch must stop in settings even with a saved entry fingerprint.
                var setup = preferences[original];
                preferences[original] = setup with { GPU = "", Digest = new string('0', 64) };
                await QuickLaunch(original);
                if (home || Remember.IsChecked == true || !Launch.IsEnabled || report.Length != 0) return;
                preferences[original] = setup;
                WritePreferences();
                RestorePreference();
                ReadyMessage();
                if (Remember.IsChecked != true || Workers.SelectedIndex != setup.Scheduler) return;
            }
            Capture("loaded");
            bool canRun = Launch.IsEnabled;
            bool run = arguments.Contains("--run"), cancel = arguments.Contains("--cancel");
            if (canRun && (run || cancel))
            {
                captureLoading = stage => Capture(stage);
                int savedEntry = Array.IndexOf(arguments, "--saved-entry");
                Task execution;
                if (savedEntry >= 0)
                {
                    if (!checkLibrary || cancel || savedEntry + 1 >= arguments.Length) return;
                    SavePreference(arguments[savedEntry + 1]);
                    LoadPreferences();
                    LibraryNav.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                    Capture("quick");
                    execution = QuickLaunch(bundle, 3);
                }
                else execution = RunApp(cancel || Rendering ? 0 : 3);
                if (cancel)
                {
                    if (keep)
                    {
                        var until = Stopwatch.StartNew();
                        while (!execution.IsCompleted && frames < 3 && until.Elapsed.TotalSeconds < 90)
                            await Task.Delay(150);
                    }
                    else await Task.Delay(3500);
                    await RequestStop();
                }
                await execution;
                Capture("result");
                if (ended)
                {
                    if (safeSummary == "" || !Report.IsEnabled) return;
                    if (keep)
                    {
                        using var full = JsonDocument.Parse(File.ReadAllText(report));
                        var first = full.RootElement.GetProperty("processes")[0];
                        if (frames < 3 || !first.TryGetProperty("exportedDefaults", out _) ||
                            arguments.Contains("--restored") && !first.TryGetProperty("importedDefaults", out _) ||
                            safeSummary.Contains("Preferences") || safeSummary.Contains("Defaults")) return;
                    }
                    using var summary = JsonDocument.Parse(safeSummary);
                    if (Rendering && !cancel)
                    {
                        if (!File.Exists(rendered) || !ViewRender.IsVisible || safeSummary.Contains(".blend") ||
                            safeSummary.Contains(".png") || renderHash.Length != 64 || safeSummary.Contains(renderHash) ||
                            Number(summary.RootElement, "samples") != 4 ||
                            Number(summary.RootElement, "renderWidth") <= 0 || Number(summary.RootElement, "renderHeight") <= 0)
                            return;
                        string expected = renderHash;
                        renderHash = "invalid";
                        try { RenderPreview(); return; }
                        catch (InvalidDataException) { }
                        renderHash = expected;
                        var preview = RenderPreview();
                        preview.ShowActivated = false;
                        preview.WindowStartupLocation = WindowStartupLocation.Manual;
                        preview.Left = preview.Top = -16000;
                        preview.Show();
                        try { Capture("render", (DockPanel)preview.Content); }
                        finally { preview.Close(); }
                    }
                    if (CanRequestSize != summary.RootElement.TryGetProperty("requestedHeight", out var requested) ||
                        CanRequestSize && requested.GetInt32() != new[] { 540, 720, 1080 }[SizeChoice]) return;
                    if (swapFrames > 0 && (Number(summary.RootElement, "drawableWidth") <= 0 ||
                                           Number(summary.RootElement, "drawableHeight") <= 0 ||
                                           Number(summary.RootElement, "swapWidth") <= 0 ||
                                           Number(summary.RootElement, "swapHeight") <= 0)) return;
                    using var hostile = JsonDocument.Parse("""
                        {"status":"private","reason":"private","report":"private","name":"private",
                         "frames":"private","gpuNanoseconds":-1,"draws":3,"exitCode":1,"fps":null,
                         "entryDigest":"private","workerCPUNanoseconds":"private","largeWidth1Nanoseconds":-1}
                        """);
                    string redacted = BuildSummary(hostile.RootElement, "private", -1);
                    if (redacted.Contains("private") || redacted.Contains("gpuMilliseconds") ||
                        !redacted.Contains("draws")) return;
                    File.WriteAllText(Path.Combine(dir, "share.json"), safeSummary);
                    var viewer = ReportWindow();
                    viewer.ShowActivated = false;
                    viewer.Left = -16000;
                    viewer.Top = -16000;
                    viewer.WindowStartupLocation = WindowStartupLocation.Manual;
                    viewer.Show();
                    try
                    {
                        viewer.UpdateLayout();
                        var content = (DockPanel)viewer.Content;
                        var tabs = (TabControl)content.Children[2];
                        if (tabs.Items.Count != 3 || tabs.SelectedIndex != 0 ||
                            ((TabItem)tabs.Items[0]).Content is not PerformanceView ||
                            ((TextBox)((TabItem)tabs.Items[1]).Content).Text != safeSummary ||
                            ((TextBox)((TabItem)tabs.Items[2]).Content).Text.Length != 0 ||
                            safeSummary.Contains("Digest") || safeSummary.Contains("entryDigest")) return;
                        Capture("report", content);
                        var select = (Button)((DockPanel)content.Children[1]).Children[1];
                        select.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                        if (tabs.SelectedIndex != 1 || ((TextBox)((TabItem)tabs.Items[1]).Content).SelectedText != safeSummary) return;
                        tabs.SelectedIndex = 2;
                        if (select.Visibility != Visibility.Collapsed ||
                            ((TextBox)((TabItem)tabs.Items[2]).Content).Text != File.ReadAllText(report)) return;
                        tabs.SelectedIndex = 0;
                        if (select.Visibility != Visibility.Visible) return;
                    }
                    finally { viewer.Close(); }
                }
            }
            bool ok = canRun && (cancel ? ended && result == "cancelled" :
                !run || ended && !failed && (Rendering
                    ? result == "guest-exited" && frames == 0 && dispatches > 0 && rendered != ""
                    : frames == 3 && draws > 0 && (Selected == "metalkit" || swapFrames == 3)));
            if (checkLibrary)
            {
                LoadHistory();
                LoadPreferences();
                if (run && preferences[bundle].Digest is not { Length: 64 }) return;
                int previous = Array.IndexOf(arguments, "--previous");
                if (previous >= 0)
                {
                    if (run || cancel || previous + 1 >= arguments.Length) return;
                    var file = new FileInfo(arguments[previous + 1]);
                    if (!file.Exists || file.Length > 16000) return;
                    safeSummary = ReadSummary(File.ReadAllText(file.FullName));
                    if (safeSummary == "" || ReadSummary("""{"schema":"congeal-desktop-1","result":"private","profile":"private","report":"private","scheduler":"private","frames":"private"}""").Contains("private"))
                        return;
                    RecordSummary();
                    LoadHistory();
                    LoadPreferences();
                    if (library[bundle].Summary != safeSummary) return;
                    var history = ReportWindow(library[bundle].Summary);
                    history.ShowActivated = false;
                    history.WindowStartupLocation = WindowStartupLocation.Manual;
                    history.Left = history.Top = -16000;
                    history.Show();
                    try
                    {
                        var panel = (DockPanel)history.Content;
                        var tabs = (TabControl)panel.Children[2];
                        if (tabs.Items.Count != 2 || ((TabItem)tabs.Items[0]).Content is not PerformanceView ||
                            ((TextBox)((TabItem)tabs.Items[1]).Content).Text != safeSummary) return;
                        Capture("previous", panel);
                    }
                    finally { history.Close(); }
                    using var sample = JsonDocument.Parse(safeSummary);
                    LiveStats.UpdateStats(sample.RootElement, name, zh, false);
                    running = true;
                    UpdateControls();
                    Capture("layout");
                    running = false;
                    UpdateControls();
                }
                LibraryNav.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                Capture("library");
                Forget(bundle);
                LoadHistory();
                LoadPreferences();
                if (recent.Count != 0 || preferences.Count != 0 || library.Count != 0 ||
                    !Directory.Exists(bundle) || File.Exists(PreferenceFile)) return;
                SetupNav.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                Remember.IsChecked = true;
                RememberChanged(Remember, new RoutedEventArgs());
                SavePreference();
                if (!preferences.ContainsKey(bundle) || !library.ContainsKey(bundle)) return;
                var before = (zh, Entry.SelectedIndex, Selected, Workers.SelectedIndex, Adapter.SelectedIndex, SizeChoice);
                LanguageButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                if (zh == before.zh) return;
                zh = before.zh;
                LoadLanguage();
                if (zh == before.zh) return;
                LanguageButton.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                if ((zh, Entry.SelectedIndex, Selected, Workers.SelectedIndex, Adapter.SelectedIndex, SizeChoice) != before) return;
                Clear.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                if (recent.Count != 0 || preferences.Count != 0 || library.Count != 0 || File.Exists(PreferenceFile)) return;
            }
            File.WriteAllText(Path.Combine(dir, "summary.json"), JsonSerializer.Serialize(
                new { ok, ready, canRun, checkLibrary, result, frames, swapFrames, draws, dispatches, profile = Selected,
                      icon = BundleIcon.Source != null, scheduler = Workers.SelectedIndex, sharedAvailable, peakEngines,
                      sharedSlices, sharedFallbacks, committedSlices, sparseAvailable, size = SizeChoice, fps }));
            code = ok ? 0 : 1;
        }
        finally { Application.Current.Shutdown(code); }
    }
}
