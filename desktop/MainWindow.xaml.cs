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
    private static string HistoryFile => Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Congeal", "recent.json");
    private bool zh = CultureInfo.CurrentUICulture.TwoLetterISOLanguageName == "zh";
    private bool busy, ready, running, stopping, ended, failed, compiler, cxx, hostChecked;
    private string bundle = "", name = "", version = "", report = "", detected = "", lastError = "";
    private int files;
    private long frames, draws, dispatches, threads, swapFrames;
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
        obj.TryGetProperty(key, out var v) && v.TryGetInt64(out long n) ? n : 0;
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
        if (!testing && File.Exists(HistoryFile))
        {
            try
            {
                if (new FileInfo(HistoryFile).Length <= 64000)
                    recent.AddRange((JsonSerializer.Deserialize<string[]>(File.ReadAllText(HistoryFile))
                                    ?? Array.Empty<string>()).Where(p => !string.IsNullOrWhiteSpace(p) &&
                                    Path.IsPathFullyQualified(p) && p.EndsWith(".app", StringComparison.OrdinalIgnoreCase)).Take(6));
            }
            catch (Exception ex) when (ex is IOException or JsonException or UnauthorizedAccessException) { }
        }
        timer.Tick += (_, _) => {
            ClockText.Text = elapsed.Elapsed.ToString(@"hh\:mm\:ss");
            if (stopping && elapsed.Elapsed.TotalSeconds - stopTime >= 8)
            {
                Stop.Content = T("Force stop", "强制停止");
                Stop.IsEnabled = true;
            }
        };
        Translate();
        Loaded += LoadedWindow;
    }

    private void Translate()
    {
        TitleText.Text = T("Open a Mac app", "打开 Mac 应用");
        LanguageButton.Content = T("简体中文", "English");
        RecentTitle.Text = T("RECENT APPS", "最近打开");
        EmptyRecent.Text = T("Apps you open appear here on this PC.", "打开过的应用会显示在这里，记录仅保存在本机。");
        Clear.Content = T("Clear", "清空");
        HostTitle.Text = T("RUNTIME", "运行环境");
        Refresh.Content = T("Check", "检测");
        OpenFolder.Content = T("Choose .app folder", "选择 .app 文件夹");
        OpenZip.Content = T("Import ZIP", "导入 ZIP");
        EntryTitle.Text = T("ARM64 executable", "ARM64 可执行文件");
        ProfileTitle.Text = T("Launch profile", "启动配置");
        AdapterTitle.Text = T("Vulkan device", "Vulkan 显卡");
        WorkersTitle.Text = T("ARM64 scheduling", "ARM64 调度方式");
        Launch.Content = T("Launch", "启动应用");
        Stop.Content = T("Stop", "停止");
        Report.Content = T("View report", "查看报告");
        int previous = Profile.SelectedIndex, selectedWorker = Workers.SelectedIndex;
        Profile.ItemsSource = new[] { T("Metal window", "通用 Metal 窗口"), "MetalKit · MTKView",
            "Unity · Mono", "Unity · IL2CPP", "Godot · Metal", "Blender 4.5", "GravityMark · 1080p",
            T("Unreal Engine 5 · Experimental", "Unreal Engine 5 · 实验性"), T("No window", "无窗口运行") };
        Profile.SelectedIndex = Math.Max(0, previous);
        Workers.ItemsSource = new[] { T("Cooperative · Default", "协作调度 · 默认"),
            T("2 workers · Experimental", "2 路并行 · 实验性"), T("4 workers · Experimental", "4 路并行 · 实验性") };
        Workers.SelectedIndex = Math.Max(0, selectedWorker);
        if (hostChecked) HostDetails();
        BundleDetails();
        History();
        UpdateControls();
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
        else
            Notice(T("Ready to launch", "可以启动"), T("Detected profile", "识别到的配置") + "   ·   " +
                   Profile.Items[Array.IndexOf(Ids, detected)], "#129875");
    }

    private void UpdateControls()
    {
        bool loaded = bundle != "";
        Launch.IsEnabled = !busy && ready && loaded && Entry.SelectedIndex >= 0 &&
                           Adapter.SelectedIndex >= 0 && Profile.SelectedIndex >= 0;
        Settings.IsEnabled = !busy;
        Entry.IsEnabled = Profile.IsEnabled = loaded;
        OpenFolder.IsEnabled = OpenZip.IsEnabled = Clear.IsEnabled = Refresh.IsEnabled =
            Recent.IsEnabled = LanguageButton.IsEnabled = !busy;
        Stop.IsEnabled = running && !stopping;
        Report.IsEnabled = !busy && File.Exists(report);
        string hint = Selected switch {
            "unreal" => T("UE5 is experimental and may stop during startup. ", "UE5 仍在适配，可能在初始化时停止。"),
            "unity-mono" => T("Enables guest JIT and selected Windows fonts. ", "启用客体 JIT 和指定的 Windows 字体。"),
            "unity-il2cpp" => T("Shares selected Windows fonts read-only. ", "向客体只读提供指定的 Windows 字体。"),
            "gravitymark" => T("One million asteroids with TAA. ", "100 万颗小行星，启用 TAA。"),
            "blender" => T("Factory scene, no automatic scripts. ", "使用出厂场景，禁用自动脚本。"),
            "metalkit" => T("Up to 10,000 frames. ", "最多显示 10,000 帧。"),
            _ => ""
        };
        Warning.Text = hint + T("Only run apps you trust. Congeal is experimental and does not provide a security sandbox.",
                                "仅运行可信来源的应用。Congeal 为实验性兼容层，不提供安全沙箱。");
    }

    private void History()
    {
        Recent.Children.Clear();
        EmptyRecent.Visibility = recent.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        foreach (var path in recent)
        {
            var title = new TextBlock { Text = Path.GetFileNameWithoutExtension(path),
                Foreground = ColorOf("#E3E7FA"), TextTrimming = TextTrimming.CharacterEllipsis,
                Width = 153, FontSize = 13 };
            var button = new Button { Style = (Style)FindResource("SideAction"), Content = title, ToolTip = path,
                Background = path == bundle ? ColorOf("#323856") : Brushes.Transparent,
                Padding = new Thickness(6, 10, 6, 10), Margin = new Thickness(0, 0, 0, 3) };
            button.Click += async (_, _) => await Inspect(path);
            Recent.Children.Add(button);
        }
    }

    private void SaveHistory()
    {
        History();
        if (testing) return;
        try
        {
            if (recent.Count == 0) { if (File.Exists(HistoryFile)) File.Delete(HistoryFile); return; }
            Directory.CreateDirectory(Path.GetDirectoryName(HistoryFile)!);
            File.WriteAllText(HistoryFile, JsonSerializer.Serialize(recent));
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
                cxx = Flag(optional, "guestLibcxx");
                Adapter.Items.Clear();
                foreach (var row in e.GetProperty("adapters").EnumerateArray())
                {
                    var option = new ComboBoxItem { Content = Text(row, "name"), Tag = Number(row, "index").ToString() };
                    option.ToolTip = $"[{option.Tag}] {option.Content}";
                    Adapter.Items.Add(option);
                    if (Number(row, "index") == Number(gpu, "index")) Adapter.SelectedItem = option;
                }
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
                Profile.SelectedIndex = Array.IndexOf(Ids, detected);
                Entry.ItemsSource = e.GetProperty("candidates").EnumerateArray().Select(item => item.GetString()).ToList();
                Entry.SelectedItem = Text(e, "entry");
                BundleDetails();
                recent.RemoveAll(p => string.Equals(bundle, p, StringComparison.OrdinalIgnoreCase));
                recent.Insert(0, bundle);
                if (recent.Count > 6) recent.RemoveAt(6);
                ReadyMessage();
                SaveHistory();
                break;
            case "import":
                Progress.IsIndeterminate = false;
                Progress.Value = Number(e, "percent");
                ClockText.Text = $"{Progress.Value}%";
                break;
            case "starting":
                report = Text(e, "report");
                break;
            case "progress":
                threads = Number(e, "threads");
                ReadCounters(e);
                if (!stopping)
                {
                    long libs = Number(e, "libraries"), pipelines = Number(e, "pipelines"), mib = Number(e, "mappedMiB");
                    bool loading = frames + draws + dispatches == 0;
                    string detail = loading
                        ? T($"{threads} guest threads    ·    {mib:N0} MiB mapped    ·    {libs:N0} libraries    ·    {pipelines:N0} pipelines",
                            $"{threads} 个客体线程    ·    映射 {mib:N0} MiB    ·    {libs:N0} 个着色器库    ·    {pipelines:N0} 条管线")
                        : T($"{threads} guest threads    ·    ", $"{threads} 个客体线程    ·    ") + Counters();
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
                result = Text(e, "status");
                report = Text(e, "report");
                ended = true;
                failed = Number(e, "exitCode") != 0 || result == "blocked";
                if (failed)
                {
                    Notice(T("App stopped", "应用已中止"), StopReason(e), "#CA513F");
                }
                else Notice(result switch {
                    "cancelled" => T("Stopped", "已停止"),
                    "window-closed" => T("Window closed", "窗口已关闭"),
                    "frame-limit" => T("Frame limit reached", "已达到帧数上限"),
                    _ => T("App exited", "应用已退出")
                }, Counters(), "#129875");
                break;
            case "error":
                failed = true;
                string code = Text(e, "code");
                if (!hostChecked && bundle == "") lastError = code;
                Error(code);
                break;
        }
    }

    private void ReadCounters(JsonElement e)
    {
        frames = Number(e, "frames");
        draws = Number(e, "draws");
        dispatches = Number(e, "dispatches");
        swapFrames = Number(e, "swapchain");
    }

    private string Counters() => T($"{frames:N0} frames    ·    {draws:N0} draws    ·    {dispatches:N0} dispatches",
                                   $"{frames:N0} 帧    ·    {draws:N0} 次绘制    ·    {dispatches:N0} 次计算");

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
    }

    private async Task Inspect(string path)
    {
        if (busy) return;
        ended = false;
        bundle = name = version = report = detected = "";
        Entry.ItemsSource = null;
        Profile.SelectedIndex = 0;
        BundleDetails();
        History();
        Notice(T("Inspecting app", "正在检查应用"), T("Looking for an ARM64 executable…", "正在识别 ARM64 可执行文件…"));
        await Invoke(new[] { "inspect", path });
    }

    private async Task RunApp(int limit = 0)
    {
        if (!Launch.IsEnabled || Entry.SelectedItem is not string entry || Adapter.SelectedItem is not ComboBoxItem gpu) return;
        result = report = "";
        ended = stopping = false;
        running = true;
        frames = draws = dispatches = swapFrames = threads = 0;
        Notice(T("Starting app", "正在启动应用"), T("Shader compilation can take a few minutes.", "首次编译着色器可能需要几分钟。"));
        elapsed.Restart();
        timer.Start();
        try
        {
            await Invoke(new[] { "run", bundle, "--entry", entry, "--gpu", (string)gpu.Tag,
                "--profile", Selected, "--control", "--workers", new[] { "1", "2", "4" }[Workers.SelectedIndex],
                "--frames", limit.ToString(CultureInfo.InvariantCulture) });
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
            await Inspect(paths[0]);
    }

    private void EntryChanged(object sender, SelectionChangedEventArgs e)
    {
        if (!IsLoaded || busy) return;
        Entry.ToolTip = Entry.SelectedItem;
        UpdateControls();
        ReadyMessage();
    }

    private void ProfileChanged(object sender, SelectionChangedEventArgs e)
    {
        if (IsLoaded && !busy) UpdateControls();
    }

    private async void CheckHost(object sender, RoutedEventArgs e) => await Doctor();
    private async void StartGame(object sender, RoutedEventArgs e) => await RunApp();
    private async void StopGame(object sender, RoutedEventArgs e) => await RequestStop();
    private void ClearHistory(object sender, RoutedEventArgs e) { recent.Clear(); SaveHistory(); }
    private void SwitchLanguage(object sender, RoutedEventArgs e)
    {
        zh = !zh;
        Translate();
        if (!ended) ReadyMessage();
    }

    private void OpenReport(object sender, RoutedEventArgs e)
    {
        if (!File.Exists(report)) { Report.IsEnabled = false; return; }
        // Read the JSON as plain text inside the app, independent of file associations.
        try
        {
            var viewer = new Window {
                Title = T("Run report", "本次运行报告") + " · Congeal", Owner = this,
                Width = 730, Height = 570, WindowStartupLocation = WindowStartupLocation.CenterOwner,
                Content = new TextBox { Text = File.ReadAllText(report), IsReadOnly = true,
                    FontFamily = new FontFamily("Consolas"), FontSize = 14,
                    HorizontalScrollBarVisibility = ScrollBarVisibility.Auto,
                    VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Padding = new Thickness(18) }
            };
            viewer.ShowDialog();
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { Error("missing-file"); }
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
            void Capture(string stage)
            {
                UpdateLayout();
                var surface = (FrameworkElement)Content;
                var bitmap = new RenderTargetBitmap((int)surface.ActualWidth, (int)surface.ActualHeight,
                     96, 96, PixelFormats.Pbgra32);
                bitmap.Render(surface);
                var png = new PngBitmapEncoder();
                png.Frames.Add(BitmapFrame.Create(bitmap));
                using var file = File.Create(Path.Combine(dir, stage + ".png"));
                png.Save(file);
            }
            Capture("empty");
            await Inspect(Path.GetFullPath(arguments[1]));
            Capture("loaded");
            bool canRun = Launch.IsEnabled;
            bool run = arguments.Contains("--run"), cancel = arguments.Contains("--cancel");
            if (canRun && (run || cancel))
            {
                captureLoading = Capture;
                Task execution = RunApp(cancel ? 0 : 3);
                if (cancel)
                {
                    await Task.Delay(3500);
                    await RequestStop();
                }
                await execution;
                Capture("result");
            }
            bool ok = canRun && (cancel ? ended && result == "cancelled" :
                !run || ended && !failed && frames == 3 && draws > 0 &&
                (Selected == "metalkit" || swapFrames == 3));
            File.WriteAllText(Path.Combine(dir, "summary.json"), JsonSerializer.Serialize(
                new { ok, ready, canRun, result, frames, swapFrames, draws, dispatches, profile = Selected }));
            code = ok ? 0 : 1;
        }
        finally { Application.Current.Shutdown(code); }
    }
}
