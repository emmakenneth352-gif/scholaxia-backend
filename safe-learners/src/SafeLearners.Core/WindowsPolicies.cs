using System.Diagnostics;
using System.Management;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;
using Microsoft.Win32;

namespace SafeLearners.Core;

/// <summary>
/// Applies and rolls back Safe Learners enforcement. Every method here is
/// ONLY called by SafeLearnersGuard while the verified state is ACTIVE (or
/// during explicit deactivation / emergency restore). Installation and the
/// pre-activation app never call them.
/// </summary>
public static class WindowsPolicies
{
    private const string Log = SlConstants.GuardLogPath;

    // ------------------------------------------------------------- helpers

    public static (int ExitCode, string Output) RunHidden(string fileName, string arguments, int timeoutMs = 30000)
    {
        try
        {
            var psi = new ProcessStartInfo
            {
                FileName = fileName,
                Arguments = arguments,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                WindowStyle = ProcessWindowStyle.Hidden,
            };
            using var proc = Process.Start(psi);
            if (proc == null) return (-1, "Could not start " + fileName);
            var stdout = proc.StandardOutput.ReadToEndAsync();
            var stderr = proc.StandardError.ReadToEndAsync();
            if (!proc.WaitForExit(timeoutMs))
            {
                try { proc.Kill(true); } catch { }
                return (-2, "Timed out: " + fileName);
            }
            return (proc.ExitCode, (stdout.Result + " " + stderr.Result).Trim());
        }
        catch (Exception ex)
        {
            return (-1, ex.Message);
        }
    }

    private static void EnsureDirectories()
    {
        foreach (var dir in new[]
                 {
                     SlConstants.DataDir, SlConstants.SystemDir, SlConstants.UiDir,
                     SlConstants.ChromeDataDir, SlConstants.LogsDir,
                 })
        {
            try { Directory.CreateDirectory(dir); } catch { }
        }
    }

    /// <summary>Applies a policy plan. Tests pass an in-memory writer + command collector.</summary>
    public static void ApplyPlan(PolicyPlan plan, IRegistryWriter? writer = null, Action<PolicyCommand>? commandRunner = null)
    {
        writer ??= new SystemRegistryWriter();
        commandRunner ??= command =>
        {
            var result = RunHidden(command.File, command.Args, command.TimeoutMs);
            if (result.ExitCode != 0)
                SlLog.Write(Log, $"Policy command exit {result.ExitCode}: {command.File} {command.Args} -> {result.Output}");
        };
        plan.Apply(writer, commandRunner);
    }

    public static bool IsAdministrator()
    {
        try
        {
            using var identity = WindowsIdentity.GetCurrent();
            return new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator);
        }
        catch { return false; }
    }

    // --------------------------------------------------- Chrome Enterprise policy

    /// <summary>
    /// Writes every required Google Chrome Enterprise policy for an ACTIVE
    /// device. Calling it again updates URLAllowlist live (Chrome re-reads
    /// policies continuously; no browser restart needed).
    /// </summary>
    public static void ApplyChromePolicy(IEnumerable<string> allowedSites, IEnumerable<string>? paymentDomains = null)
    {
        ApplyPlan(EnforcementPlanner.BuildChromePlan(allowedSites, paymentDomains));
    }

    /// <summary>Deletes all Chrome policies so personal browsing works again.</summary>
    public static void RemoveChromePolicy()
    {
        var writer = new SystemRegistryWriter();
        writer.DeleteTree(EnforcementPlanner.ChromeKey);
        writer.DeleteTree(EnforcementPlanner.ChromeKeyWow);
        writer.DeleteTree(EnforcementPlanner.ChromeKeyHkcu);
    }

    public static string ManagedChromeArguments(string startUrl)
    {
        return $"--user-data-dir=\"{SlConstants.ChromeDataDir}\" --no-first-run --no-default-browser-check " +
               $"--disable-features=Translate --kiosk \"{startUrl}\" --disable-pinch " +
               "--allow-file-access-from-files " +
               "--overscroll-history-navigation=0 --disable-session-crashed-bubble";
    }

    // --------------------------------------------------------- OS lockdown

    public static void ApplyOsLockdown(bool isHomeEdition, IEnumerable<string>? approvedApps = null, bool applyEnterprise = true)
    {
        EnsureDirectories();
        var plan = EnforcementPlanner.BuildOsPlan(isHomeEdition, approvedApps);
        if (!applyEnterprise && !isHomeEdition)
        {
            plan.Commands.RemoveAll(c => c.File.Equals("powershell.exe", StringComparison.OrdinalIgnoreCase) &&
                                         c.Args.Contains(EnforcementPlanner.EncodePowerShell(
                                             EnforcementPlanner.BuildEnterpriseLockdownScript(approvedApps))));
        }
        ApplyPlan(plan);
        ForcePrimaryDisplayOnly();
        SlLog.Write(Log, "OS lockdown applied (edition=" + (isHomeEdition ? "Home" : "Pro+)") + ")");
    }

    /// <summary>Re-asserts every lock registry value while ACTIVE (every 30s).</summary>
    public static void AssertOsRegistry(bool isHomeEdition = false, IEnumerable<string>? approvedApps = null)
    {
        var writer = new SystemRegistryWriter();
        foreach (var value in EnforcementPlanner.BuildOsRegistryValues(isHomeEdition, approvedApps))
            writer.SetValue(value.Key, value.Name, value.Kind, value.Value);
    }

    /// <summary>Re-asserts boot/recovery lock commands while ACTIVE (every 5 min).</summary>
    public static void ReassertBootLocks(bool isHomeEdition, IEnumerable<string>? approvedApps = null)
    {
        EnsureDirectories();
        foreach (var command in EnforcementPlanner.BuildActiveCommands(isHomeEdition, approvedApps))
        {
            // ACLs and the one-time shell/enterprise script are already applied.
            if (command.File.Equals("icacls.exe", StringComparison.OrdinalIgnoreCase)) continue;
            if (command.File.Equals("powershell.exe", StringComparison.OrdinalIgnoreCase) &&
                command.Args.Contains(EnforcementPlanner.EncodePowerShell(
                    EnforcementPlanner.BuildEnterpriseLockdownScript(approvedApps)))) continue;
            RunHidden(command.File, command.Args, command.TimeoutMs);
        }
        ForcePrimaryDisplayOnly();
        EjectRemovableDrives();
    }

    public static void ApplyRestrictedAcls()
    {
        EnsureDirectories();
        foreach (var command in EnforcementPlanner.BuildAclCommands())
            RunHidden(command.File, command.Args, command.TimeoutMs);
    }

    public static void ResetAcls()
    {
        foreach (var command in EnforcementPlanner.BuildRollbackAclCommands())
            RunHidden(command.File, command.Args, command.TimeoutMs);
    }

    // ------------------------------------------------------------ display + USB

    private const uint SdcTopologyInternal = 0x00000001;
    private const uint SdcTopologyExtend = 0x00000008;
    private const uint SdcApply = 0x00000080;

    [DllImport("user32.dll")]
    private static extern int SetDisplayConfig(
        uint numPathArrayElements, IntPtr pathArray,
        uint numModeInfoArrayElements, IntPtr modeInfoArray,
        uint flags);

    /// <summary>Force Primary Display Only so a second monitor/HDMI cannot be used.</summary>
    public static void ForcePrimaryDisplayOnly()
    {
        try { SetDisplayConfig(0, IntPtr.Zero, 0, IntPtr.Zero, SdcTopologyInternal | SdcApply); } catch { }
        RunHidden("DisplaySwitch.exe", "/internal", 8000);
    }

    public static void RestoreExtendedDisplay()
    {
        try { SetDisplayConfig(0, IntPtr.Zero, 0, IntPtr.Zero, SdcTopologyExtend | SdcApply); } catch { }
        RunHidden("DisplaySwitch.exe", "/extend", 8000);
    }

    public static void EjectRemovableDrives()
    {
        var command = EnforcementPlanner.PowerShellCommand(EnforcementPlanner.EjectRemovableScript, 30000);
        RunHidden(command.File, command.Args, command.TimeoutMs);
    }

    // ------------------------------------------------------------ rollback

    /// <summary>
    /// Complete clean deactivation: removes Chrome policies, restores
    /// explorer.exe shell, Task Manager, Registry Editor, CMD, Run, USB
    /// storage, Windows Recovery/boot menu, Fast Startup, monitors, AppLocker,
    /// Shell Launcher and ACLs.
    /// </summary>
    public static void RestoreAll(bool keepData = true)
    {
        EnsureDirectories();
        ApplyPlan(EnforcementPlanner.BuildRollbackPlan());
        RestoreExtendedDisplay();

        // Start explorer.exe if it is not running.
        if (Process.GetProcessesByName("explorer").Length == 0)
        {
            try { Process.Start(new ProcessStartInfo("explorer.exe") { UseShellExecute = true }); } catch { }
        }

        if (!keepData)
        {
            try { if (Directory.Exists(SlConstants.DataDir)) Directory.Delete(SlConstants.DataDir, true); } catch { }
        }
        SlLog.Write(Log, "Full rollback complete");
    }

    // ------------------------------------------------------- process control

    public static void KillByName(params string[] names)
    {
        foreach (var name in names)
        {
            try
            {
                foreach (var proc in Process.GetProcessesByName(name))
                {
                    try { proc.Kill(true); } catch { }
                }
            }
            catch { }
        }
    }

    /// <summary>Kills every unapproved process using the default-deny process policy.</summary>
    public static int KillBlockedProcessesFast(IEnumerable<string>? approvedApps = null)
    {
        var killed = 0;
        Process[] processes;
        try { processes = Process.GetProcesses(); }
        catch { return 0; }
        foreach (var proc in processes)
        {
            try
            {
                var name = proc.ProcessName;
                if (name.Equals("chrome", StringComparison.OrdinalIgnoreCase)) continue;
                if (!ProcessPolicy.IsBlocked(name, null, null, approvedApps)) continue;
                proc.Kill(true);
                killed++;
            }
            catch { }
        }
        return killed;
    }

    /// <summary>
    /// Full default-deny pass using WMI command line + executable path. This
    /// validates approved-app paths, kills unmanaged Chrome browsers and
    /// terminates every other unapproved process while ACTIVE.
    /// </summary>
    public static int EnforceAllProcessesWmi(IEnumerable<string>? approvedApps = null)
    {
        var killed = 0;
        try
        {
            using var searcher = new ManagementObjectSearcher(
                "SELECT ProcessId, Name, CommandLine, ExecutablePath FROM Win32_Process");
            foreach (var obj in searcher.Get())
            {
                var pid = Convert.ToInt32(obj["ProcessId"] ?? 0);
                if (pid <= 4 || pid == Environment.ProcessId) continue;
                var name = obj["Name"]?.ToString() ?? "";
                var cmd = obj["CommandLine"]?.ToString() ?? "";
                var exe = obj["ExecutablePath"]?.ToString() ?? "";
                if (!ProcessPolicy.IsBlocked(name, cmd, exe, approvedApps)) continue;
                try
                {
                    using var proc = Process.GetProcessById(pid);
                    proc.Kill(true);
                    killed++;
                }
                catch { }
            }
        }
        catch { }
        return killed;
    }

    /// <summary>
    /// Kills every chrome.exe browser process that was not started with the
    /// managed profile directory (personal shortcuts, other profiles, etc.).
    /// Chrome child processes (--type=...) are skipped so the managed browser
    /// is not damaged; killing its browser parent closes them too.
    /// </summary>
    public static int KillUnmanagedChrome()
    {
        var killed = 0;
        try
        {
            using var searcher = new ManagementObjectSearcher(
                "SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name = 'chrome.exe'");
            foreach (var obj in searcher.Get())
            {
                var pid = Convert.ToInt32(obj["ProcessId"] ?? 0);
                var cmd = obj["CommandLine"]?.ToString() ?? "";
                if (cmd.Contains("--type=", StringComparison.OrdinalIgnoreCase)) continue;
                if (ProcessPolicy.IsManagedChromeCommandLine(cmd, SlConstants.ChromeDataDir)) continue;
                try
                {
                    using var proc = Process.GetProcessById(pid);
                    proc.Kill(true);
                    killed++;
                }
                catch { }
            }
        }
        catch
        {
            // WMI unavailable: do nothing rather than kill the managed browser.
        }
        return killed;
    }

    public static List<int> GetManagedChromeBrowserPids()
    {
        var result = new List<int>();
        try
        {
            using var searcher = new ManagementObjectSearcher(
                "SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name = 'chrome.exe'");
            foreach (var obj in searcher.Get())
            {
                var pid = Convert.ToInt32(obj["ProcessId"] ?? 0);
                var cmd = obj["CommandLine"]?.ToString() ?? "";
                if (cmd.Contains("--type=", StringComparison.OrdinalIgnoreCase)) continue;
                if (ProcessPolicy.IsManagedChromeCommandLine(cmd, SlConstants.ChromeDataDir)) result.Add(pid);
            }
        }
        catch { }
        return result;
    }

    public static bool IsChromeRunningManaged() => GetManagedChromeBrowserPids().Count > 0;

    /// <summary>True when every thread of the process is suspended (tamper attempt).</summary>
    public static bool IsProcessSuspended(Process proc)
    {
        try
        {
            var any = false;
            foreach (ProcessThread thread in proc.Threads)
            {
                any = true;
                if (thread.ThreadState != System.Diagnostics.ThreadState.Wait ||
                    thread.WaitReason != ThreadWaitReason.Suspended)
                    return false;
            }
            return any;
        }
        catch { return false; }
    }
}
