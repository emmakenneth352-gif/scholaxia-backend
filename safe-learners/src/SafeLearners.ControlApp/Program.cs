using System.Windows.Forms;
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
        var blockedIndex = Array.FindIndex(args, a => string.Equals(a, SlConstants.BlockedFileSwitch, StringComparison.OrdinalIgnoreCase));
        if (blockedIndex >= 0)
        {
            var file = blockedIndex + 1 < args.Length ? args[blockedIndex + 1] : "Video file";
            var name = Path.GetFileName(file);
            if (string.IsNullOrWhiteSpace(name)) name = file;
            try
            {
                Directory.CreateDirectory(SlConstants.LogsDir);
                File.AppendAllText(SlConstants.BlockedMediaLogPath,
                    $"{DateTimeOffset.UtcNow:O} [file-open] {name}" + Environment.NewLine);
                File.AppendAllText(SlConstants.ControlLogPath,
                    $"{DateTimeOffset.UtcNow:O} Video locked: {name}" + Environment.NewLine);
            }
            catch { }
            MessageBox.Show(
                "Video Locked by Safe Learners Policy\n\n" + name + "\n\n" +
                "Video files cannot open while protection is active.\n" +
                "Documents (Word, Excel, PowerPoint, PDF, CorelDRAW, text) open normally.",
                "Safe Learners", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return 0;
        }
        var showBuy = args.Any(a => string.Equals(a, "--buy", StringComparison.OrdinalIgnoreCase));
        Application.SetHighDpiMode(HighDpiMode.SystemAware);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new MainForm(showBuy));
        return 0;
    }
}
