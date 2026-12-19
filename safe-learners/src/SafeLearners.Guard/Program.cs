using SafeLearners.Core;

namespace SafeLearners.Guard;

internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        var mode = args.Length > 0 ? args[0].ToLowerInvariant() : "";
        try
        {
            if (mode is "--service" or "-service" or "/service")
            {
                NativeServiceHost.RunService();
                return 0;
            }
            if (mode is "--session" or "-session" or "/session")
            {
                return SessionAgent.Run();
            }
            if (mode is "--unlock")
            {
                return SessionAgent.RunUnlockOnly();
            }
            if (mode is "--set-pin")
            {
                // Used once by the installer while the device is NOT ACTIVE.
                if (args.Length < 2 || !RecoveryPin.IsValidFormat(args[1]))
                {
                    SlLog.Write(SlConstants.GuardLogPath, "--set-pin requires a 6-64 digit PIN");
                    return 2;
                }
                RecoveryPin.SetPin(args[1]);
                SlLog.Write(SlConstants.GuardLogPath, "Master Recovery PIN configured by setup");
                return 0;
            }
            if (mode is "--version")
            {
                MessageBox.Show("Safe Learners Guard " + SlConstants.Version, "Safe Learners",
                    MessageBoxButtons.OK, MessageBoxIcon.Information);
                return 0;
            }
            // No switch: explain that the guard runs as a service / session agent.
            MessageBox.Show(
                "SafeLearnersGuard runs as a Windows service (--service) and a per-user session agent (--session).\n\n" +
                "No lockdown is applied while the device is waiting for activation.",
                "Safe Learners Guard", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return 0;
        }
        catch (Exception ex)
        {
            SlLog.Write(SlConstants.GuardLogPath, "FATAL: " + ex);
            return 1;
        }
    }
}
