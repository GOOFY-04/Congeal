using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;

namespace Congeal;

public partial class MainWindow
{
    private const int RecentLimit = 6, PinLimit = 32, LibraryLimit = RecentLimit + PinLimit;
    private sealed record LibraryItem(string Name, string Version, string Profile, string Icon,
                                      bool Pinned = false, string Summary = "");
    private readonly Dictionary<string, LibraryItem> library = new(StringComparer.OrdinalIgnoreCase);
    private bool home = true;
    private string? testStore;
    private string? StorePath(string file) => testing ? testStore == null ? null : Path.Combine(testStore, file)
        : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Congeal", file);

    private void LoadLanguage()
    {
        if (StorePath("language.json") is not string file || !File.Exists(file)) return;
        try
        {
            if (new FileInfo(file).Length > 32) return;
            zh = JsonSerializer.Deserialize<string>(File.ReadAllText(file)) switch { "zh" => true, "en" => false, _ => zh };
        }
        catch (Exception ex) when (ex is IOException or JsonException or UnauthorizedAccessException) { }
    }

    // All state is local. No app (including a network path) is opened when enumerating the library.
    private void LoadHistory()
    {
        recent.Clear();
        library.Clear();
        if (StorePath("recent.json") is not string history || !File.Exists(history)) return;
        try
        {
            if (new FileInfo(history).Length > 512000) return;
            var paths = JsonSerializer.Deserialize<string[]>(File.ReadAllText(history)) ?? Array.Empty<string>();
            recent.AddRange(paths.Where(p => !string.IsNullOrWhiteSpace(p) && p.Length <= 32767 &&
                !p.Any(char.IsControl) && Path.IsPathFullyQualified(p) &&
                p.EndsWith(".app", StringComparison.OrdinalIgnoreCase))
                .Distinct(StringComparer.OrdinalIgnoreCase).Take(LibraryLimit));
            string file = StorePath("library.json")!;
            if (File.Exists(file) && new FileInfo(file).Length <= 2000000)
            {
                var items = JsonSerializer.Deserialize<Dictionary<string, LibraryItem>>(File.ReadAllText(file));
                foreach (var path in recent)
                {
                    if (items == null || !items.TryGetValue(path, out var item) || item == null ||
                        item.Name is not { Length: <= 1200 } || item.Version is not { Length: <= 1200 } ||
                        item.Icon is not { Length: 0 or 21848 } || !Ids.Contains(item.Profile)) continue;
                    library[path] = item with { Pinned = item.Pinned && Pins < PinLimit, Summary = ReadSummary(item.Summary) };
                }
            }
        }
        catch (Exception ex) when (ex is IOException or JsonException or UnauthorizedAccessException) { }
        TrimHistory();
    }

    private static void SaveLocal<T>(string path, T data, bool empty)
    {
        if (empty) { if (File.Exists(path)) File.Delete(path); return; }
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        string temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            File.WriteAllText(temp, JsonSerializer.Serialize(data));
            File.Move(temp, path, true);
        }
        finally { if (File.Exists(temp)) File.Delete(temp); }
    }

    private int Pins => library.Values.Count(item => item.Pinned);
    private bool Pinned(string path) => library.GetValueOrDefault(path)?.Pinned == true;
    private string AppName(string path) => library.GetValueOrDefault(path)?.Name is { Length: > 0 } title
        ? title : Path.GetFileNameWithoutExtension(path);

    private void TrackBundle(bool pin = false)
    {
        recent.RemoveAll(p => string.Equals(bundle, p, StringComparison.OrdinalIgnoreCase));
        recent.Insert(0, bundle);
        var prior = library.GetValueOrDefault(bundle);
        string summary = prior != null && prior.Version == version && prior.Profile == detected ? prior.Summary : "";
        library[bundle] = new(name, version, detected, bundlePixels, pin || Pinned(bundle), summary);
        TrimHistory();
        SaveHistory();
    }

    private void RecordSummary()
    {
        if (!library.TryGetValue(bundle, out var item)) return;
        library[bundle] = item with { Summary = safeSummary };
        SaveHistory();
    }

    private void TrimHistory()
    {
        foreach (string path in recent.Where(p => !Pinned(p)).Skip(RecentLimit).ToArray()) RemoveRecord(path);
    }

    private void RemoveRecord(string path)
    {
        recent.Remove(path);
        library.Remove(path);
        preferences.Remove(path);
        if (string.Equals(path, bundle, StringComparison.OrdinalIgnoreCase))
            Remember.IsChecked = KeepPreferences.IsChecked = false;
    }

    private void Forget(string path)
    {
        if (busy) return;
        RemoveRecord(path);
        Notice(T("Removed from library", "已从应用库移除"),
               T("The app and its files are still on this PC.", "应用和文件仍保留在本机。"), "#129875");
        SaveHistory();
    }

    private void UpdatePin()
    {
        PinButton.Visibility = home || bundle == "" ? Visibility.Collapsed : Visibility.Visible;
        PinButton.IsEnabled = !busy;
        PinButton.Content = Pinned(bundle) ? T("★  Unpin", "★  取消固定") : T("☆  Pin", "☆  固定");
        PinButton.ToolTip = T("Keep the app and its launch settings in the library.", "在应用库中保留此应用和启动配置。");
    }

    private void PinCurrent(object sender, RoutedEventArgs e) => TogglePin(bundle);

    private void TogglePin(string path)
    {
        if (busy) return;
        if (!Pinned(path) && Pins >= PinLimit)
        {
            Notice(T("Pin limit reached", "已达固定上限"),
                   T($"Unpin one of the {PinLimit} pinned apps first.", $"请先取消固定一个应用，最多可固定 {PinLimit} 个。"), "#CE752B");
            return;
        }
        if (!library.TryGetValue(path, out var item))
        {
            if (path == bundle && bundle != "") TrackBundle(true);
            return;
        }
        library[path] = item with { Pinned = !item.Pinned };
        // Unpinning puts the item back at the head of the six recent apps.
        recent.Remove(path);
        recent.Insert(0, path);
        TrimHistory();
        SaveHistory();
        LibraryScroll.ScrollToTop();
    }

    private void OpenLibrary(object sender, RoutedEventArgs e)
    {
        if (busy) return;
        ShowPage(true);
        FindApp.Clear();
        LibraryScroll.ScrollToTop();
        History();
    }

    private void OpenSetup(object sender, RoutedEventArgs e)
    {
        if (busy) return;
        ShowPage(false);
        if (!ended && !failed) ReadyMessage();
        History();
    }

    private void ShowPage(bool libraryPage)
    {
        home = libraryPage;
        LibraryView.Visibility = home ? Visibility.Visible : Visibility.Collapsed;
        RunActions.Visibility = home ? Visibility.Collapsed : Visibility.Visible;
        LibraryNav.Background = home ? ColorOf("#393D62") : Brushes.Transparent;
        SetupNav.Background = !home ? ColorOf("#393D62") : Brushes.Transparent;
        UpdateControls();
    }

    private void LibraryLabels()
    {
        LibraryNavText.Text = T("App library", "应用库");
        SetupNavText.Text = T("Launch settings", "启动设置");
        AddTitle.Text = T("Add a Mac app", "添加 Mac 应用");
        AddHint.Text = T("Drop an ARM64 .app folder or a ZIP here to inspect it.", "拖入含 ARM64 代码的 .app 文件夹或 ZIP，即可检查应用。");
        AddFolder.Content = OpenFolder.Content;
        AddZip.Content = OpenZip.Content;
        FindHint.Text = T("Search apps", "搜索应用");
        AutomationProperties.SetName(FindApp, FindHint.Text);
        ClearSearch.ToolTip = T("Clear search", "清空搜索");
        Clear.ToolTip = T("Forget unpinned apps and their launch settings.", "清除未固定的应用记录及其启动配置。");
        ShowPage(home);
    }

    private void ResetSearch(object sender, RoutedEventArgs e) { FindApp.Clear(); FindApp.Focus(); }
    private void FilterLibrary(object sender, TextChangedEventArgs e)
    {
        if (!IsLoaded) return;
        DrawLibrary();
        LibraryScroll.ScrollToTop();
    }

    private void DrawLibrary()
    {
        if (!home) return;
        LibraryItems.Children.Clear();
        string query = FindApp.Text.Trim();
        FindHint.Visibility = FindApp.Text.Length == 0 ? Visibility.Visible : Visibility.Collapsed;
        ClearSearch.Visibility = FindApp.Text.Length != 0 ? Visibility.Visible : Visibility.Collapsed;
        SearchBox.Visibility = recent.Count != 0 || query != "" ? Visibility.Visible : Visibility.Collapsed;
        foreach (var path in recent.OrderByDescending(Pinned))
        {
            string title = AppName(path);
            if (!title.Contains(query, StringComparison.OrdinalIgnoreCase) &&
                !Path.GetFileName(path).Contains(query, StringComparison.OrdinalIgnoreCase)) continue;
            LibraryItems.Children.Add(LibraryRow(path, title));
        }
        int count = LibraryItems.Children.Count;
        LibraryCount.Text = query.Length != 0 ? T($"Matches  ·  {count}", $"搜索结果  ·  {count}") :
            T($"My apps  ·  {count}", $"我的应用  ·  {count}") + (Pins == 0 ? "" :
            T($"    /    {Pins} pinned", $"    /    已固定 {Pins} 个"));
        LibraryEmpty.Visibility = count == 0 ? Visibility.Visible : Visibility.Collapsed;
        EmptyHeading.Text = query.Length > 0 ? T("No matches", "没有找到匹配的应用") : T("Add your first app", "还没有添加应用");
        EmptyHint.Text = query.Length > 0 ? T("Try a different name or clear the search.", "换个名称试试，或清空搜索。") :
            T("Open a bundle above to review its launch settings. Pin an app to keep it here when your recent list changes.",
              "选择应用后可以查看和调整启动设置。固定常用应用后，即使最近记录更新，它们也会保留在这里。");
    }

    private FrameworkElement LibraryRow(string path, string title)
    {
        library.TryGetValue(path, out var item);
        bool pinned = Pinned(path);
        bool quick = preferences.TryGetValue(path, out var pref) && pref.Digest is { Length: 64 } &&
                     item?.Version == pref.Version && item?.Profile == pref.Detected;
        var row = new DockPanel { Margin = new Thickness(10, 12, 10, 12) };
        Button ActionButton(string label, string description, bool primary = false)
        {
            var button = new Button { Content = label, FontSize = 13, ToolTip = description,
                VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(6, 0, 0, 0),
                Padding = new Thickness(12, 7, 12, 7) };
            if (primary)
            {
                button.Background = ColorOf("#5146D6");
                button.Foreground = Brushes.White;
                button.BorderBrush = Brushes.Transparent;
            }
            AutomationProperties.SetName(button, description + " " + title);
            DockPanel.SetDock(button, Dock.Right);
            row.Children.Add(button);
            return button;
        }
        var more = ActionButton("•••", T("More actions", "更多操作"));
        var menu = new ContextMenu { PlacementTarget = more,
            Placement = System.Windows.Controls.Primitives.PlacementMode.Bottom };
        if (item != null)
        {
            var pin = new MenuItem { Header = pinned ? T("Unpin", "取消固定") : T("Pin to top", "置顶并固定") };
            pin.Click += (_, _) => TogglePin(path);
            menu.Items.Add(pin);
            menu.Items.Add(new Separator());
        }
        var remove = new MenuItem { Header = T("Remove from library", "从应用库移除"),
            ToolTip = T("Forget the launch settings. Keeps all app files.", "仅移除记录和启动配置，保留应用文件。") };
        remove.Click += (_, _) => Forget(path);
        menu.Items.Add(remove);
        more.ContextMenu = menu;
        more.Click += (_, _) => menu.IsOpen = true;
        if (quick)
        {
            var launch = ActionButton(T("Launch", "启动"), T("Launch with saved setup", "用已保存的配置启动"), true);
            launch.Click += async (_, _) => await QuickLaunch(path);
            launch.IsEnabled = ready;
        }
        if (item?.Summary is { Length: > 0 } savedReport)
        {
            var previous = ActionButton(T("Report", "报告"), T("View last run", "查看上次运行摘要"));
            previous.Click += (_, _) => ReportWindow(savedReport).ShowDialog();
        }
        var open = ActionButton(quick ? T("Settings", "设置") : T("Open", "打开"),
                                T("Inspect and review settings", "检查应用并查看启动设置"));
        open.Click += async (_, _) => await Inspect(path);

        var icon = DecodeIcon(item?.Icon ?? "");
        var badge = new Border { Background = ColorOf("#EFEEFF"), Width = 44, Height = 44,
            VerticalAlignment = VerticalAlignment.Center, CornerRadius = new CornerRadius(10),
            Margin = new Thickness(2, 0, 14, 0) };
        if (icon != null)
        {
            badge.Child = new Image { Source = icon };
            RenderOptions.SetBitmapScalingMode(badge, BitmapScalingMode.HighQuality);
        }
        else badge.Child = new TextBlock { Text = title.Length == 0 ? "?" :
                System.Globalization.StringInfo.GetNextTextElement(title).ToUpperInvariant(),
            FontSize = 20, FontWeight = FontWeights.SemiBold, Foreground = ColorOf("#5146D6"),
            VerticalAlignment = VerticalAlignment.Center, HorizontalAlignment = HorizontalAlignment.Center };
        row.Children.Add(badge);
        var text = new StackPanel { ToolTip = path, VerticalAlignment = VerticalAlignment.Center };
        var header = new DockPanel();
        if (pinned) header.Children.Add(new TextBlock { Text = "★", Foreground = ColorOf("#6253E0"),
            Margin = new Thickness(0, 0, 6, 0), VerticalAlignment = VerticalAlignment.Center, ToolTip = T("Pinned", "已固定") });
        header.Children.Add(new TextBlock { Text = title, FontWeight = FontWeights.SemiBold,
            FontSize = 15, TextTrimming = TextTrimming.CharacterEllipsis });
        text.Children.Add(header);
        var labels = new List<string>();
        if (item != null)
        {
            int index = Array.IndexOf(Ids, quick ? pref!.Profile : item.Profile);
            if (index >= 0) labels.Add((string)Profile.Items[index]);
            if (quick) labels.Add((string)Workers.Items[pref!.Scheduler]);
            if (item.Version.Length > 0) labels.Add(item.Version);
        }
        else labels.Add(T("Open to inspect this app", "打开以检查应用"));
        text.Children.Add(new TextBlock { Text = string.Join("   ·   ", labels),
            Foreground = ColorOf("#606A84"), FontSize = 12.5, TextTrimming = TextTrimming.CharacterEllipsis,
            Margin = new Thickness(0, 3, 0, 0) });
        row.Children.Add(text);
        return new Border { Child = row, BorderThickness = new Thickness(0, LibraryItems.Children.Count == 0 ? 0 : 1, 0, 0),
                            BorderBrush = ColorOf("#ECEEF5") };
    }

    private async Task QuickLaunch(string path, int limit = 0)
    {
        if (busy || !preferences.TryGetValue(path, out var saved) || saved.Digest is not { Length: 64 }) return;
        await Inspect(path);
        if (failed || bundle == "" || !Launch.IsEnabled) return;
        if (!string.Equals(bundle, path, StringComparison.OrdinalIgnoreCase) ||
            Remember.IsChecked != true || !preferences.TryGetValue(bundle, out var restored) || restored != saved)
        {
            if (preferences.ContainsKey(path))
            {
                preferences[path] = saved with { Digest = "" };
                WritePreferences();
            }
            ReviewSetup();
            return;
        }
        await RunApp(limit, saved.Digest);
    }

    private void ReviewSetup() =>
        Notice(T("Review launch settings", "请确认启动设置"),
               T("The app or device changed. Check your settings before launching again.",
                 "应用或设备发生变化，已暂停快速启动。请确认设置后再启动。"), "#CE752B");
}
