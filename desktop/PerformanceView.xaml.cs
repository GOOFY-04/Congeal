using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace Congeal;

public partial class PerformanceView : UserControl
{
    private readonly TextBlock[] laneLabels = new TextBlock[4];
    private readonly Border[] bars = new Border[4];
    private bool chinese;
    private string T(string en, string cn) => chinese ? cn : en;

    public PerformanceView()
    {
        InitializeComponent();
        string[] colors = { "#929DB9", "#5146D6", "#1682AF", "#10947E" };
        for (int i = 0; i < colors.Length; ++i)
        {
            var brush = (Brush)new BrushConverter().ConvertFromString(colors[i])!;
            var band = bars[i] = new Border { Background = brush };
            Bands.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(0) });
            Grid.SetColumn(band, i);
            Bands.Children.Add(band);
            var caption = laneLabels[i] = new TextBlock { FontSize = 12.5, Margin = new Thickness(0, 0, 16, 0) };
            var entry = new StackPanel { Orientation = Orientation.Horizontal };
            entry.Children.Add(new Border { Width = 9, Height = 9, Background = brush, CornerRadius = new CornerRadius(2),
                                            Margin = new Thickness(0, 0, 6, 0) });
            entry.Children.Add(caption);
            Legend.Children.Add(entry);
        }
    }

    private static string Time(double? ms) => ms switch {
        null => "—", 0 => "0 ms", < .01 => "< 0.01 ms", < 1000 => $"{ms:N2} ms", _ => $"{ms / 1000:N3} s"
    };

    public void ClearRate() => FpsValue.Text = "—";

    public void UpdateStats(JsonElement data, string heading, bool zh, bool live)
    {
        chinese = zh;
        if (data.ValueKind == JsonValueKind.Undefined) Scroll.ScrollToTop();
        double? Get(string key) => data.ValueKind == JsonValueKind.Object && data.TryGetProperty(key, out var v) &&
            v.ValueKind == JsonValueKind.Number && v.TryGetDouble(out double n) && double.IsFinite(n) && n >= 0 ? n : null;
        string Count(string key) => Get(key)?.ToString("N0") ?? "—";
        double? Milliseconds(string key) => live ? Get(key + "Nanoseconds") / 1e6 : Get(key + "Milliseconds");
        Heading.Text = heading;
        Heading.ToolTip = heading;
        Duration.Text = live ? T("Live", "实时数据") : T("Run time  ", "运行时间  ") + Time(Get("elapsedSeconds") * 1000);
        FpsLabel.Text = live ? T("Recent FPS", "近期帧率") : T("Average FPS", "平均帧率");
        FrameLabel.Text = T("Frames", "帧数");
        DrawLabel.Text = T("Draws", "绘制次数");
        DispatchLabel.Text = T("Dispatches", "计算次数");
        FpsValue.Text = Get("fps")?.ToString("N2") ?? "—";
        FrameValue.Text = Count("frames");
        DrawValue.Text = Count("draws");
        DispatchValue.Text = Count("dispatches");

        CpuTitle.Text = T("ARM64 execution", "ARM64 执行");
        string cpus = Count("guestCPUs"), threads = Count(live ? "threads" : "guestThreads");
        Threads.Text = live ? T($"{cpus} guest CPUs   ·   {threads} live threads", $"{cpus} 个客体 CPU   ·   {threads} 个活动线程")
                            : T($"{cpus} guest CPUs   ·   {threads} guest threads", $"{cpus} 个客体 CPU   ·   {threads} 个客体线程");
        double total = 0;
        for (int i = 0; i < laneLabels.Length; i++)
        {
            double? ms = Milliseconds($"largeWidth{i + 1}");
            var width = ms ?? 0;
            total += width;
            Bands.ColumnDefinitions[i].Width = new GridLength(width, GridUnitType.Star);
            bars[i].Visibility = width > 0 ? Visibility.Visible : Visibility.Collapsed;
            laneLabels[i].Text = $"{i+1}×  {Time(ms)}";
            Legend.Children[i].Visibility = ms.HasValue ? Visibility.Visible : Visibility.Collapsed;
        }
        Legend.Visibility = total > 0 ? Visibility.Visible : Visibility.Collapsed;
        var overlap = Get("largeOverlapSeconds");
        var shared = Get("sharedBlocks");
        var visits = Get("guestBlockVisits");
        string fraction = visits is > 0 && shared is > 0 && shared <= visits ?
            T($"    ·    {shared / visits:P1} of blocks on shared lanes", $"    ·    共享执行块占比 {shared / visits:P1}") : "";
        Overlap.Text = total > 0 ? T("2+ engines in flight   ", "两路及以上重叠时间   ") + Time(overlap * 1000) + fraction :
            T("No qualifying parallel intervals measured", "尚未测到符合条件的并行区间");
        CpuTimes.Text = T("Main thread CPU   ", "主线程 CPU   ") + Time(Milliseconds("hostThread")) +
            T("     ·     Shared worker CPU   ", "     ·     共享工作线程 CPU   ") + Time(Milliseconds("workerCPU"));
        GpuTitle.Text = "Vulkan";
        string timed = Count("gpuTimedBatches"), batches = Count("backendBatches");
        Batches.Text = T($"{timed} / {batches} timed batches", $"已计时批次   {timed} / {batches}");
        GpuLabel.Text = T("GPU execution", "GPU 执行时间");
        WaitLabel.Text = T("Host wait for Vulkan", "主机等待 Vulkan");
        GpuValue.Text = Time(Get("gpuTimedBatches") is > 0 ? Milliseconds("gpu") : null);
        WaitValue.Text = Time(Milliseconds("wait"));
        Note.Text = T("Bands count concurrent engines. GPU work can overlap host waits.",
                      "色带表示同时执行的引擎数，与 CPU 占用率不同。GPU 执行与主机等待可能重叠。");
        Note.ToolTip = Bands.ToolTip = T("Includes only committed slices of at least 4,096 blocks without a YIELD exit.",
                                         "仅统计至少执行 4,096 个翻译块且未因 YIELD 退出的已提交片段。");
    }
}
