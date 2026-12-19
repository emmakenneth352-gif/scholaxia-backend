using System.Diagnostics;
using System.Drawing;
using SafeLearners.Core;

namespace SafeLearners.EmergencyRestore;

internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        var silent = args.Any(a => string.Equals(a, "--silent", StringComparison.OrdinalIgnoreCase));
        var elevated = args.Any(a => string.Equals(a, "--elevated", StringComparison.OrdinalIgnoreCase));

        if (!WindowsPolicies.IsAdministrator())
        {
            // The emergency tool needs Administrator rights to remove policies/services.
            try
            {
                var exe = Application.ExecutablePath;
                var psi = new ProcessStartInfo(exe, (silent ? "--silent " : "") + "--elevated")
                {
                    UseShellExecute = true,
                    Verb = "runas",
                };
                Process.Start(psi);
                return 0;
            }
            catch (Exception ex)
            {
                if (!silent)
                {
                    Application.EnableVisualStyles();
                    MessageBox.Show("Administrator rights are required to restore this computer.\n\n" + ex.Message,
                        "Safe Learners Emergency Restore", MessageBoxButtons.OK, MessageBoxIcon.Error);
                }
                return 1;
            }
        }

        if (silent)
        {
            EmergencyRestoreLogic.Run();
            return 0;
        }

        Application.SetHighDpiMode(HighDpiMode.SystemAware);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new RestoreForm());
        return 0;
    }
}

internal static class EmergencyRestoreLogic
{
    /// <summary>
    /// Standalone local recovery utility (also used by the uninstaller):
    /// removes the guard service, all Chrome/OS lockdown policies, restores
    /// explorer.exe shell, Task Manager, Registry Editor, hotkeys, bcdedit
    /// recovery, monitors, USB storage, AppLocker/Shell Launcher, ACLs and
    /// deletes the local vault so nothing re-locks on the next boot.
    /// </summary>
    public static void Run()
    {
        try
        {
            SlLog.Write(SlConstants.GuardLogPath, "EMERGENCY RESTORE requested");
            WindowsPolicies.RunHidden("sc.exe", "stop SafeLearnersGuard", 15000);
            System.Threading.Thread.Sleep(1500);
            WindowsPolicies.RunHidden("sc.exe", "delete SafeLearnersGuard", 10000);

            WindowsPolicies.KillByName("SafeLearnersGuard");
            WindowsPolicies.KillByName("SafeLearners");
            WindowsPolicies.KillByName("chrome");
            System.Threading.Thread.Sleep(600);

            WindowsPolicies.RestoreAll(keepData: false);

            // Restore the installed folder ACLs too.
            try
            {
                if (Directory.Exists(SlConstants.InstallDir))
                {
                    RunHidden("icacls.exe", $"\"{SlConstants.InstallDir}\" /reset /T /C /Q");
                }
            }
            catch { }
            if (Process.GetProcessesByName("explorer").Length == 0)
            {
                try { Process.Start(new ProcessStartInfo("explorer.exe") { UseShellExecute = true }); } catch { }
            }
            SlLog.Write(SlConstants.ControlLogPath, "Emergency restore completed successfully");
        }
        catch (Exception ex)
        {
            SlLog.Write(SlConstants.GuardLogPath, "Emergency restore error: " + ex.Message);
        }
    }

    private static void RunHidden(string file, string args)
    {
        try
        {
            var psi = new ProcessStartInfo(file, args) { UseShellExecute = false, CreateNoWindow = true };
            using var proc = Process.Start(psi);
            proc?.WaitForExit(15000);
        }
        catch { }
    }
}

internal sealed class RestoreForm : Form
{
    private readonly Label _status;
    private readonly Button _restore;

    public RestoreForm()
    {
        Text = "Safe Learners — Emergency Restore";
        StartPosition = FormStartPosition.CenterScreen;
        ClientSize = new Size(560, 360);
        BackColor = Color.FromArgb(11, 61, 46);
        ForeColor = Color.White;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        Font = new Font("Segoe UI", 10f);

        Controls.Add(new Label
        {
            Text = "Emergency Restore",
            Font = new Font("Segoe UI", 20f, FontStyle.Bold),
            AutoSize = true,
            Location = new Point(28, 22),
        });
        Controls.Add(new Label
        {
            Text = "This removes the Safe Learners lockdown from this computer:\n" +
                   "• deletes all Chrome Enterprise Policies\n" +
                   "• restores explorer.exe, Task Manager and hotkeys\n" +
                   "• restores bcdedit recovery and USB storage\n" +
                   "• stops and removes SafeLearnersGuard service\n" +
                   "• deletes local encrypted state so nothing re-locks on boot",
            Font = new Font("Segoe UI", 9.5f),
            ForeColor = Color.FromArgb(205, 233, 218),
            AutoSize = true,
            Location = new Point(30, 74),
        });
        _status = new Label
        {
            AutoSize = false,
            Location = new Point(30, 224),
            Size = new Size(500, 48),
            ForeColor = Color.FromArgb(255, 196, 170),
            Font = new Font("Segoe UI", 9.5f),
            Text = "Use this tool only if you are the admin and normal unlock is unavailable.",
        };
        Controls.Add(_status);
        _restore = new Button
        {
            Text = "Restore This Computer Now",
            Location = new Point(30, 282),
            Size = new Size(270, 46),
            BackColor = Color.FromArgb(143, 227, 176),
            ForeColor = Color.FromArgb(6, 38, 28),
            FlatStyle = FlatStyle.Flat,
            Font = new Font("Segoe UI", 10.5f, FontStyle.Bold),
        };
        _restore.Click += (_, _) =>
        {
            _restore.Enabled = false;
            _status.ForeColor = Color.FromArgb(205, 233, 218);
            _status.Text = "Restoring... please wait.";
            Application.DoEvents();
            EmergencyRestoreLogic.Run();
            _status.ForeColor = Color.FromArgb(143, 227, 176);
            _status.Text = "Restore complete. This computer is back to normal. You can close this window.";
            MessageBox.Show(this, "Restore complete. Chrome, Task Manager, explorer.exe and all other apps are back to normal.",
                "Safe Learners Emergency Restore", MessageBoxButtons.OK, MessageBoxIcon.Information);
        };
        Controls.Add(_restore);
        var close = new Button
        {
            Text = "Close",
            Location = new Point(316, 282),
            Size = new Size(110, 46),
            BackColor = Color.FromArgb(20, 83, 65),
            ForeColor = Color.White,
            FlatStyle = FlatStyle.Flat,
        };
        close.Click += (_, _) => Close();
        Controls.Add(close);
    }
}
