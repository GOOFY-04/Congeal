using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;

namespace Congeal;

// One interpreter per action. DLL selection happens before importing Unicorn.
// Never hand a bundle path, an entry point or an argument string to a shell.
internal sealed class Worker
{
    public static string Root { get; } = FindRoot();
    private Process? child;
    private string? interpreter;

    private static string FindRoot()
    {
        for (var dir = new DirectoryInfo(AppContext.BaseDirectory); dir != null; dir = dir.Parent)
        {
            if (File.Exists(Path.Combine(dir.FullName, "tools", "app_launch.py")) &&
                File.Exists(Path.Combine(dir.FullName, "congeal.py")))
                return dir.FullName;
            if (File.Exists(Path.Combine(dir.FullName, "local-files.json"))) break;
        }
        return "";
    }

    private static IEnumerable<string> PythonPaths()
    {
        string user = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        string? preference = Environment.GetEnvironmentVariable("CONGEAL_PYTHON");
        if (!string.IsNullOrEmpty(preference))
        {
            yield return preference;
            yield break;
        }
        // A local portable build has its own interpreter. Do not silently
        // mix a damaged or incomplete copy with packages from the host.
        string local = Path.Combine(Root, "runtime", "python");
        if (Directory.Exists(local) || File.Exists(Path.Combine(Root, "local-files.json")))
        {
            yield return Path.Combine(local, "python.exe");
            yield break;
        }
        yield return Path.Combine(Root, ".venv", "Scripts", "python.exe");
        foreach (string dir in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'))
        {
            string location = dir.Trim().Trim('"');
            if (!Path.IsPathFullyQualified(location) ||
                location.Contains("WindowsApps", StringComparison.OrdinalIgnoreCase)) continue;
            yield return Path.Combine(location, "python.exe");
        }
        foreach (string env in new[] { "anaconda3", "miniconda3" })
            yield return Path.Combine(user, env, "python.exe");
    }

    private static ProcessStartInfo Options(string python, IEnumerable<string> args)
    {
        var options = new ProcessStartInfo {
            FileName = python, WorkingDirectory = Root, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, StandardOutputEncoding = Encoding.UTF8,
            RedirectStandardError = true, RedirectStandardInput = true
        };
        string home = Path.GetDirectoryName(python)!;
        options.Environment["PATH"] = string.Join(';', home, Path.Combine(home, "Library", "bin"),
            Path.Combine(home, "Scripts"), options.Environment["PATH"] ?? "");
        foreach (var arg in new[] { "-I", "-B", "-u", "-X", "utf8" }.Concat(args))
            options.ArgumentList.Add(arg);
        return options;
    }

    private async Task<string?> FindPython()
    {
        foreach (var path in PythonPaths().Distinct(StringComparer.OrdinalIgnoreCase))
        {
            if (!Path.IsPathFullyQualified(path) || !File.Exists(path)) continue;
            try
            {
                const string test = "import sys,importlib.util;sys.path.insert(0,'pebble-lab/build/deps');sys.exit(0 if sys.version_info >= (3,11) and " +
                                    "sys.maxsize > 2**32 and importlib.util.find_spec('unicorn') else 1)";
                using var probe = Process.Start(Options(path, new[] { "-c", test }));
                if (probe == null) continue;
                await Task.WhenAny(probe.WaitForExitAsync(), Task.Delay(6000));
                if (!probe.HasExited)
                {
                    probe.Kill(true);
                    continue;
                }
                if (probe.ExitCode == 0) return path;
            }
            catch (Exception ex) when (ex is IOException or System.ComponentModel.Win32Exception or InvalidOperationException) { }
        }
        return null;
    }

    public async Task<int> Run(IEnumerable<string> args, Action<JsonElement> message)
    {
        if (Root.Length == 0) return -2;
        interpreter ??= await FindPython();
        if (interpreter == null) return -3;
        using var process = new Process { StartInfo = Options(interpreter,
            new[] { Path.Combine(Root, "tools", "app_launch.py") }.Concat(args)) };
        if (!process.Start()) return -1;
        child = process;
        try
        {
            Task drain = process.StandardError.BaseStream.CopyToAsync(Stream.Null);
            while (await process.StandardOutput.ReadLineAsync() is string line)
            {
                if (line.Length == 0 || line[0] != '{' || line.Length > 2_000_000) continue;
                try
                {
                    using var json = JsonDocument.Parse(line);
                    if (json.RootElement.TryGetProperty("event", out _)) message(json.RootElement);
                }
                catch (JsonException) { }
            }
            await process.WaitForExitAsync();
            await drain;
            return process.ExitCode;
        }
        finally
        {
            if (!process.HasExited) Kill();
            child = null;
        }
    }

    public async Task Stop()
    {
        Process? running = child;
        if (running == null) return;
        try
        {
            await running.StandardInput.WriteAsync('!');
            await running.StandardInput.FlushAsync();
        }
        catch (Exception ex) when (ex is IOException or InvalidOperationException) { }
    }

    public void Kill()
    {
        try
        {
            if (child is { HasExited: false }) child.Kill(entireProcessTree: true);
        }
        catch (Exception ex) when (ex is InvalidOperationException or System.ComponentModel.Win32Exception) { }
    }
}
