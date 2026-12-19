using SafeLearners.Core;

namespace SafeLearners.ControlApp;

internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            Directory.CreateDirectory(SlConstants.LogsDir);
        }
        catch { }
        var showBuy = args.Any(a => string.Equals(a, "--buy", StringComparison.OrdinalIgnoreCase));
        Application.SetHighDpiMode(HighDpiMode.SystemAware);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new MainForm(showBuy));
        return 0;
    }
}
