using System.Windows;

namespace Congeal;

internal static class Program
{
    [STAThread]
    public static int Main(string[] args)
    {
        var app = new Application();
        return app.Run(new MainWindow(args));
    }
}
