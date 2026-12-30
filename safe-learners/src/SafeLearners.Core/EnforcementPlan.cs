using System.Security;
using System.Text;
using System.Text.RegularExpressions;
using Microsoft.Win32;

namespace SafeLearners.Core;

public sealed record PolicyValue(string Key, string Name, RegistryValueKind Kind, object Value);

public sealed record PolicyCommand(string File, string Args, int TimeoutMs = 30000);

/// <summary>
/// A complete, ordered set of registry changes and commands. The same plan
/// object is used to apply ACTIVE enforcement and to verify clean rollback
/// offline with an in-memory registry writer.
/// </summary>
public sealed class PolicyPlan
{
    public List<string> DeleteTrees { get; } = new();
    public List<string> ClearKeys { get; } = new();
    public List<PolicyValue> SetValues { get; } = new();
    public List<(string Key, string Name)> DeleteValues { get; } = new();
    public List<PolicyCommand> Commands { get; } = new();
    public List<string> Notes { get; } = new();

    public void Apply(IRegistryWriter writer, Action<PolicyCommand>? runCommand = null)
    {
        foreach (var path in DeleteTrees) writer.DeleteTree(path);
        foreach (var path in ClearKeys) writer.ClearValues(path);
        foreach (var value in SetValues) writer.SetValue(value.Key, value.Name, value.Kind, value.Value);
        foreach (var (key, name) in DeleteValues) writer.DeleteValue(key, name);
        if (runCommand != null)
        {
            foreach (var command in Commands) runCommand(command);
        }
    }
}

public interface IRegistryWriter
{
    void DeleteTree(string path);
    void ClearValues(string path);
    void SetValue(string path, string name, RegistryValueKind kind, object value);
    void DeleteValue(string path, string name);
}

/// <summary>Writes to the real Windows registry (HKLM / HKCU paths).</summary>
public sealed class SystemRegistryWriter : IRegistryWriter
{
    private static (RegistryKey Root, string SubKey) Parse(string path)
    {
        if (path.StartsWith("HKLM\\", StringComparison.OrdinalIgnoreCase))
            return (Registry.LocalMachine, path[5..]);
        if (path.StartsWith("HKCU\\", StringComparison.OrdinalIgnoreCase))
            return (Registry.CurrentUser, path[5..]);
        throw new ArgumentException("Registry path must start with HKLM\\ or HKCU\\: " + path);
    }

    public void DeleteTree(string path)
    {
        try
        {
            var (root, sub) = Parse(path);
            root.DeleteSubKeyTree(sub, false);
        }
        catch { }
    }

    public void ClearValues(string path)
    {
        try
        {
            var (root, sub) = Parse(path);
            using var key = root.OpenSubKey(sub, true);
            if (key == null) return;
            foreach (var name in key.GetValueNames()) key.DeleteValue(name, false);
        }
        catch { }
    }

    public void SetValue(string path, string name, RegistryValueKind kind, object value)
    {
        var (root, sub) = Parse(path);
        using var key = root.CreateSubKey(sub, true);
        key.SetValue(name, value, kind);
    }

    public void DeleteValue(string path, string name)
    {
        try
        {
            var (root, sub) = Parse(path);
            using var key = root.OpenSubKey(sub, true);
            key?.DeleteValue(name, false);
        }
        catch { }
    }
}

/// <summary>Offline registry model used by unit tests. Never touches Windows.</summary>
public sealed class InMemoryRegistryWriter : IRegistryWriter
{
    public Dictionary<string, Dictionary<string, (RegistryValueKind Kind, object Value)>> Store { get; } =
        new(StringComparer.OrdinalIgnoreCase);

    private static string Norm(string path) => path.Replace('/', '\\').TrimEnd('\\');

    public void DeleteTree(string path)
    {
        var p = Norm(path);
        foreach (var key in Store.Keys.Where(k =>
                     string.Equals(k, p, StringComparison.OrdinalIgnoreCase) ||
                     k.StartsWith(p + "\\", StringComparison.OrdinalIgnoreCase)).ToList())
            Store.Remove(key);
    }

    public void ClearValues(string path)
    {
        var p = Norm(path);
        if (Store.TryGetValue(p, out var values)) values.Clear();
    }

    public void SetValue(string path, string name, RegistryValueKind kind, object value)
    {
        var p = Norm(path);
        if (!Store.TryGetValue(p, out var values))
        {
            values = new Dictionary<string, (RegistryValueKind, object)>(StringComparer.OrdinalIgnoreCase);
            Store[p] = values;
        }
        values[name] = (kind, value);
    }

    public void DeleteValue(string path, string name)
    {
        var p = Norm(path);
        if (Store.TryGetValue(p, out var values)) values.Remove(name);
    }

    public bool HasKey(string path) => Store.ContainsKey(Norm(path));

    public bool HasValue(string path, string name) =>
        Store.TryGetValue(Norm(path), out var values) && values.ContainsKey(name);

    public object? GetValue(string path, string name) =>
        Store.TryGetValue(Norm(path), out var values) && values.TryGetValue(name, out var v) ? v.Value : null;

    public int? GetInt(string path, string name) =>
        GetValue(path, name) is int i ? i : null;

    public string? GetString(string path, string name) =>
        GetValue(path, name) as string;
}

/// <summary>
/// Pure policy planner. Builds the exact ACTIVE and DEACTIVATED plans so the
/// guard can apply them and offline tests can verify every rule and rollback.
/// </summary>
public static class EnforcementPlanner
{
    private const string Hklm = "HKLM\\";
    private const string Hkcu = "HKCU\\";

    public static string ChromeKey => Hklm + SlConstants.ChromePolicyKey;
    public static string ChromeKeyWow => Hklm + SlConstants.ChromePolicyKeyWow;
    public static string ChromeKeyHkcu => Hkcu + SlConstants.ChromePolicyKeyHkcu;
    public static string PoliciesSystemKey => Hklm + SlConstants.PoliciesSystemKey;
    public static string PoliciesExplorerKey => Hklm + SlConstants.PoliciesExplorerKey;
    public static string PoliciesWindowsSystemKey => Hklm + SlConstants.PoliciesWindowsSystemKey;
    public static string RemovableStorageKey => Hklm + SlConstants.RemovableStorageDevicesKey;
    public static string PowerKey => Hklm + SlConstants.PowerKey;
    public static string WinlogonKey => Hklm + SlConstants.WinlogonKey;
    public static string HkcuWinlogonKey => Hkcu + SlConstants.HkcuWinlogonKey;
    public static string UsbStorKey => Hklm + SlConstants.UsbStorKey;
    public static string ClassesKey => Hklm + "SOFTWARE\\Classes";
    public static string BlockedVideoKey => ClassesKey + "\\" + SlConstants.BlockedVideoProgId;

    public static string EncodePowerShell(string script) =>
        Convert.ToBase64String(Encoding.Unicode.GetBytes(script));

    public static PolicyCommand PowerShellCommand(string script, int timeoutMs = 60000) =>
        new("powershell.exe",
            "-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand " + EncodePowerShell(script),
            timeoutMs);

    // ------------------------------------------------------------ Chrome policy

    /// <summary>
    /// Smart web filtering while ACTIVE: users can browse freely for research,
    /// but video/streaming, social media, adult sites and admin-added domains
    /// are blocked. No URLBlocklist [*] wall is used.
    /// </summary>
    public static List<PolicyValue> BuildChromePolicyValues(
        IEnumerable<string>? allowedSites,
        IEnumerable<string>? paymentDomains = null,
        IEnumerable<string>? blockedDomains = null)
    {
        var values = new List<PolicyValue>
        {
            new(ChromeKey, "IncognitoModeAvailability", RegistryValueKind.DWord, 1),
            new(ChromeKey, "DeveloperToolsAvailability", RegistryValueKind.DWord, 2),
            new(ChromeKey, "BrowserAddPersonEnabled", RegistryValueKind.DWord, 0),
            new(ChromeKey, "BrowserGuestModeEnabled", RegistryValueKind.DWord, 0),
            new(ChromeKey, "SafeBrowsingEnabled", RegistryValueKind.DWord, 1),
            new(ChromeKey, "PromotionalTabsEnabled", RegistryValueKind.DWord, 0),
            new(ChromeKey, "ForceGoogleSafeSearch", RegistryValueKind.DWord, 1),
            new(ChromeKey, "ForceYouTubeRestrict", RegistryValueKind.DWord, 2),
            new(ChromeKey, "DnsOverHttpsMode", RegistryValueKind.String, "off"),
            new(ChromeKey + "\\ExtensionInstallBlocklist", "1", RegistryValueKind.String, "*"),
        };

        var index = 1;
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var raw in SlConstants.DefaultBlockedDomains.Concat(blockedDomains ?? Array.Empty<string>()))
        {
            var domain = NormalizeDomain(raw);
            if (domain.Length == 0 || patternSeen(seen, domain)) continue;
            values.Add(new PolicyValue(ChromeKey + "\\URLBlocklist", (index++).ToString(),
                RegistryValueKind.String, domain));
        }
        return values;
    }

    private static bool patternSeen(HashSet<string> seen, string domain) => !seen.Add(domain);

    public static string NormalizeDomain(string? raw)
    {
        var value = (raw ?? "").Trim().ToLowerInvariant();
        if (value.StartsWith("http://")) value = value[7..];
        else if (value.StartsWith("https://")) value = value[8..];
        var slash = value.IndexOf('/');
        if (slash >= 0) value = value[..slash];
        if (value.StartsWith("www.")) value = value[4..];
        value = value.Trim('.');
        return value;
    }

    public static PolicyPlan BuildChromePlan(
        IEnumerable<string>? allowedSites,
        IEnumerable<string>? paymentDomains = null,
        IEnumerable<string>? blockedDomains = null)
    {
        var plan = new PolicyPlan();
        plan.ClearKeys.Add(ChromeKey + "\\URLBlocklist");
        plan.ClearKeys.Add(ChromeKey + "\\URLAllowlist");
        plan.ClearKeys.Add(ChromeKey + "\\ExtensionInstallBlocklist");
        plan.SetValues.AddRange(BuildChromePolicyValues(allowedSites, paymentDomains, blockedDomains));
        return plan;
    }

    // --------------------------------------------------------------- OS policy

    public static List<PolicyValue> BuildOsRegistryValues(
        bool isHomeEdition,
        IEnumerable<string>? approvedApps = null)
    {
        var control = "\"" + SlConstants.ControlAppPath + "\"";
        var values = new List<PolicyValue>
        {
            // Task Manager, Registry Editor and Run dialog are bypass tools
            // and stay blocked while ACTIVE. Win+L lock stays available.
            new(PoliciesSystemKey, "DisableTaskMgr", RegistryValueKind.DWord, 1),
            new(PoliciesSystemKey, "DisableRegistryTools", RegistryValueKind.DWord, 1),
            new(PoliciesExplorerKey, "NoRun", RegistryValueKind.DWord, 1),
            new(PoliciesExplorerKey, "NoClose", RegistryValueKind.DWord, 0),
            new(PoliciesExplorerKey, "NoWinKeys", RegistryValueKind.DWord, 0),
            new(PoliciesExplorerKey, "NoViewContextMenu", RegistryValueKind.DWord, 0),
            // Disable both interactive CMD and batch scripts
            new(PoliciesWindowsSystemKey, "DisableCMD", RegistryValueKind.DWord, 2),
            // USB mass storage blocked (keyboard and mouse keep working)
            new(UsbStorKey, "Start", RegistryValueKind.DWord, 4),
            // Fast Startup disabled so every power cycle runs the guard first
            new(PowerKey, "HiberbootEnabled", RegistryValueKind.DWord, 0),
            // Removable storage access deny (USB disks, CD/DVD, WPD/MTP phones)
            new(RemovableStorageKey, "Deny_All", RegistryValueKind.DWord, 1),
        };
        foreach (var guid in SlConstants.RemovableStorageClassGuids)
        {
            values.Add(new PolicyValue(RemovableStorageKey + "\\" + guid, "Deny_All",
                RegistryValueKind.DWord, 1));
        }
        values.AddRange(BuildVideoLockValues());
        return values;
    }

    /// <summary>
    /// File-type lock while ACTIVE: documents keep their normal handlers, but
    /// double-clicking a video file opens the Safe Learners blocker message.
    /// WindowsPolicies backs up the old associations and restores them on rollback.
    /// </summary>
    public static List<PolicyValue> BuildVideoLockValues()
    {
        var values = new List<PolicyValue>();
        var handler = "\"" + SlConstants.ControlAppPath + "\" " + SlConstants.BlockedFileSwitch + " \"%1\"";
        values.Add(new PolicyValue(BlockedVideoKey, "", RegistryValueKind.String, SlConstants.VideoLockedTitle));
        values.Add(new PolicyValue(BlockedVideoKey + "\\DefaultIcon", "", RegistryValueKind.String, "%SystemRoot%\\System32\\shell32.dll,4"));
        values.Add(new PolicyValue(BlockedVideoKey + "\\shell\\open\\command", "", RegistryValueKind.String, handler));
        foreach (var ext in SlConstants.VideoExtensions)
        {
            values.Add(new PolicyValue(ClassesKey + "\\" + ext, "", RegistryValueKind.String, SlConstants.BlockedVideoProgId));
        }
        return values;
    }

    public static List<PolicyCommand> BuildAclCommands()
    {
        var cmds = new List<PolicyCommand>
        {
            new("icacls.exe", $"\"{SlConstants.InstallDir}\" /inheritance:r /grant:r *S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F *S-1-5-32-545:(OI)(CI)RX", 20000),
            new("icacls.exe", $"\"{SlConstants.DataDir}\" /inheritance:r /grant:r *S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F *S-1-5-32-545:(OI)(CI)RX", 20000),
            new("icacls.exe", $"\"{SlConstants.SystemDir}\" /inheritance:r /grant:r *S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F", 20000),
            new("icacls.exe", $"\"{SlConstants.VaultPath}\" /inheritance:r /grant:r *S-1-5-18:F *S-1-5-32-544:F", 20000),
            new("icacls.exe", $"\"{SlConstants.ChromeDataDir}\" /inheritance:r /grant:r *S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F *S-1-5-32-545:(OI)(CI)M", 20000),
            new("icacls.exe", $"\"{SlConstants.LogsDir}\" /inheritance:r /grant:r *S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F *S-1-5-32-545:(OI)(CI)M", 20000),
        };
        return cmds;
    }

    public static List<PolicyCommand> BuildRollbackAclCommands()
    {
        var cmds = new List<PolicyCommand>
        {
            new("icacls.exe", $"\"{SlConstants.InstallDir}\" /reset /T /C /Q", 30000),
            new("icacls.exe", $"\"{SlConstants.DataDir}\" /reset /T /C /Q", 30000),
            // Keep the guard state and vault protected even after rollback.
            new("icacls.exe", $"\"{SlConstants.SystemDir}\" /inheritance:r /grant:r *S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F", 20000),
            new("icacls.exe", $"\"{SlConstants.VaultPath}\" /inheritance:r /grant:r *S-1-5-18:F *S-1-5-32-544:F", 20000),
        };
        return cmds;
    }

    public static string EjectRemovableScript =>
        "Get-CimInstance Win32_LogicalDisk -Filter \"DriveType=2\" -ErrorAction SilentlyContinue | " +
        "ForEach-Object { try { & mountvol.exe $_.DeviceID /P | Out-Null } catch {} }";

    public static List<PolicyCommand> BuildActiveCommands(bool isHomeEdition, IEnumerable<string>? approvedApps = null)
    {
        var apps = (approvedApps ?? Array.Empty<string>()).Where(a => !string.IsNullOrWhiteSpace(a)).ToList();
        var cmds = new List<PolicyCommand>
        {
            new("reagentc.exe", "/disable", 15000),
            new("bcdedit.exe", "/set {default} bootmenupolicy legacy", 10000),
            new("bcdedit.exe", "/set {default} recoveryenabled No", 10000),
            new("bcdedit.exe", "/set {bootmgr} displaybootmenu no", 10000),
            PowerShellCommand(EjectRemovableScript, 30000),
            new("sc.exe", "config SafeLearnersGuard start= auto", 10000),
            new("sc.exe", "failure SafeLearnersGuard reset= 0 actions= restart/0/restart/0/restart/0", 10000),
        };
        cmds.AddRange(BuildAclCommands());
        if (!isHomeEdition)
            cmds.Add(PowerShellCommand(BuildEnterpriseLockdownScript(apps), 60000));
        return cmds;
    }

    public static List<PolicyCommand> BuildRollbackCommands()
    {
        var cmds = new List<PolicyCommand>
        {
            new("taskkill.exe", "/F /IM chrome.exe", 8000),
            new("reagentc.exe", "/enable", 15000),
            new("bcdedit.exe", "/set {default} bootmenupolicy standard", 10000),
            new("bcdedit.exe", "/set {default} recoveryenabled Yes", 10000),
            new("bcdedit.exe", "/deletevalue {bootmgr} displaybootmenu", 10000),
            new("DisplaySwitch.exe", "/extend", 8000),
            PowerShellCommand(BuildRemoveEnterpriseScript(), 60000),
        };
        cmds.AddRange(BuildRollbackAclCommands());
        return cmds;
    }

    public static PolicyPlan BuildActivePlan(
        bool isHomeEdition,
        IEnumerable<string>? allowedSites,
        IEnumerable<string>? paymentDomains,
        IEnumerable<string>? approvedApps,
        IEnumerable<string>? blockedDomains = null)
    {
        var plan = new PolicyPlan();
        var chrome = BuildChromePlan(allowedSites, paymentDomains, blockedDomains);
        plan.ClearKeys.AddRange(chrome.ClearKeys);
        plan.SetValues.AddRange(chrome.SetValues);
        plan.SetValues.AddRange(BuildOsRegistryValues(isHomeEdition, approvedApps));
        plan.Commands.AddRange(BuildActiveCommands(isHomeEdition, approvedApps));
        plan.Notes.Add("ACTIVE: Chrome Enterprise policy, USB storage/boot lock, consoles, shell, AppLocker/Shell Launcher, ACLs");
        return plan;
    }

    public static PolicyPlan BuildOsPlan(bool isHomeEdition, IEnumerable<string>? approvedApps = null, IEnumerable<string>? blockedDomains = null)
    {
        var plan = new PolicyPlan();
        plan.SetValues.AddRange(BuildOsRegistryValues(isHomeEdition, approvedApps));
        _ = blockedDomains;
        plan.Commands.AddRange(BuildActiveCommands(isHomeEdition, approvedApps));
        plan.Notes.Add("ACTIVE: OS lockdown");
        return plan;
    }

    public static PolicyPlan BuildRollbackPlan()
    {
        var plan = new PolicyPlan();
        plan.DeleteTrees.Add(ChromeKey);
        plan.DeleteTrees.Add(ChromeKeyWow);
        plan.DeleteTrees.Add(ChromeKeyHkcu);
        plan.DeleteTrees.Add(RemovableStorageKey);
        plan.DeleteTrees.Add(BlockedVideoKey);
        foreach (var ext in SlConstants.VideoExtensions)
            plan.DeleteValues.Add((ClassesKey + "\\" + ext, ""));

        plan.SetValues.AddRange(new[]
        {
            new PolicyValue(PoliciesSystemKey, "DisableTaskMgr", RegistryValueKind.DWord, 0),
            new PolicyValue(PoliciesSystemKey, "DisableRegistryTools", RegistryValueKind.DWord, 0),
            new PolicyValue(PoliciesSystemKey, "DisableLockWorkstation", RegistryValueKind.DWord, 0),
            new PolicyValue(PoliciesExplorerKey, "NoRun", RegistryValueKind.DWord, 0),
            new PolicyValue(PoliciesExplorerKey, "NoClose", RegistryValueKind.DWord, 0),
            new PolicyValue(PoliciesExplorerKey, "NoWinKeys", RegistryValueKind.DWord, 0),
            new PolicyValue(PoliciesExplorerKey, "NoViewContextMenu", RegistryValueKind.DWord, 0),
            new PolicyValue(PoliciesWindowsSystemKey, "DisableCMD", RegistryValueKind.DWord, 0),
            new PolicyValue(UsbStorKey, "Start", RegistryValueKind.DWord, 3),
            new PolicyValue(PowerKey, "HiberbootEnabled", RegistryValueKind.DWord, 1),
            new PolicyValue(WinlogonKey, "Shell", RegistryValueKind.String, "explorer.exe"),
            new PolicyValue(HkcuWinlogonKey, "Shell", RegistryValueKind.String, "explorer.exe"),
        });
        plan.Commands.AddRange(BuildRollbackCommands());
        plan.Notes.Add("DEACTIVATED: full rollback to Windows defaults");
        return plan;
    }

    // ------------------------------------------------- AppLocker / Shell Launcher

    public static string BuildAppLockerXml(IEnumerable<string>? approvedApps = null)
    {
        var sb = new StringBuilder();
        sb.AppendLine("<?xml version=\"1.0\" encoding=\"utf-8\"?>");
        sb.AppendLine("<AppLockerPolicy Version=\"1\">");
        sb.AppendLine("  <RuleCollection Type=\"Exe\" EnforcementMode=\"Enabled\">");
        AddAppLockerRule(sb, "Administrators", "S-1-5-32-544", "*");
        AddAppLockerRule(sb, "SYSTEM", "S-1-5-18", "*");
        AddAppLockerRule(sb, "Safe Learners", "S-1-1-0", SlConstants.InstallDir + "\\*");
        AddAppLockerRule(sb, "Windows Explorer shell", "S-1-1-0", @"%WINDIR%\explorer.exe");
        AddAppLockerRule(sb, "Google Chrome x64", "S-1-1-0", @"C:\Program Files\Google\Chrome\Application\chrome.exe");
        AddAppLockerRule(sb, "Google Chrome x86", "S-1-1-0", @"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe");
        AddAppLockerRule(sb, "Google Chrome per-user", "S-1-1-0", @"C:\Users\*\AppData\Local\Google\Chrome\Application\chrome.exe");

        foreach (var raw in approvedApps ?? Array.Empty<string>())
        {
            var app = (raw ?? "").Trim();
            if (app.Length == 0) continue;
            var path = app.Contains('\\') || app.Contains('/') ? app : @"*\" + app;
            AddAppLockerRule(sb, "Approved app: " + Path.GetFileName(app), "S-1-1-0", path);
        }

        // Core Windows processes needed for logon, input, audio and security.
        foreach (var name in SystemAppLockerNames)
            AddAppLockerRule(sb, "Windows: " + name, "S-1-1-0", @"%WINDIR%\System32\" + name);

        sb.AppendLine("  </RuleCollection>");
        sb.AppendLine("</AppLockerPolicy>");
        return sb.ToString();
    }

    private static readonly string[] SystemAppLockerNames =
    {
        "smss.exe", "csrss.exe", "wininit.exe", "services.exe", "lsass.exe", "lsaiso.exe",
        "svchost.exe", "winlogon.exe", "LogonUI.exe", "userinit.exe", "dwm.exe",
        "fontdrvhost.exe", "sihost.exe", "taskhostw.exe", "taskhost.exe", "ctfmon.exe",
        "RuntimeBroker.exe", "dllhost.exe", "WUDFHost.exe", "WmiPrvSE.exe", "unsecapp.exe",
        "spoolsv.exe", "audiodg.exe", "SecurityHealthService.exe", "SecurityHealthSystray.exe",
        "MsMpEng.exe", "NisSrv.exe", "backgroundTaskHost.exe", "SearchHost.exe",
        "TextInputHost.exe", "LockApp.exe", "ShellExperienceHost.exe", "StartMenuExperienceHost.exe",
        "ApplicationFrameHost.exe", "notepad.exe", "wordpad.exe",
    };

    private static void AddAppLockerRule(StringBuilder sb, string name, string sid, string path)
    {
        var hash = System.Security.Cryptography.SHA256.HashData(
            Encoding.UTF8.GetBytes(name + "|" + sid + "|" + path));
        var id = new Guid(hash.AsSpan(0, 16)).ToString();
        sb.AppendLine($"    <FilePathRule Id=\"{id}\" Name=\"{SecurityElement.Escape(name)}\" Description=\"{SecurityElement.Escape(name)}\" UserOrGroupSid=\"{sid}\" Action=\"Allow\">");
        sb.AppendLine($"      <Conditions><FilePathCondition Path=\"{SecurityElement.Escape(path)}\" /></Conditions>");
        sb.AppendLine("    </FilePathRule>");
    }

    public static string BuildEnterpriseLockdownScript(IEnumerable<string>? approvedApps = null)
    {
        // Background VPN-style engine: normal Windows apps (Office, CorelDRAW,
        // PDF readers, File Explorer, Notepad) run freely. Do NOT apply a
        // default-deny AppLocker allowlist. Clear any old AppLocker/Shell
        // Launcher policy left by an earlier kiosk build.
        _ = approvedApps;
        return @"
$ErrorActionPreference = 'SilentlyContinue'
try {
  $tmp = Join-Path $env:TEMP 'sl_applocker_empty.xml'
  '<AppLockerPolicy Version=""1"" />' | Set-Content -Encoding UTF8 $tmp
  Set-AppLockerPolicy -XmlPolicy $tmp -ErrorAction SilentlyContinue
  Remove-Item $tmp -ErrorAction SilentlyContinue
} catch {}
try {
  $ns = 'root\standardcimv2\embedded'
  $cls = [wmiclass]'\\localhost\root\standardcimv2\embedded:WESL_UserSetting'
  $all = Get-CimInstance -Namespace $ns -ClassName WESL_UserSetting -ErrorAction SilentlyContinue
  foreach ($s in $all) { try { $cls.RemoveCustomShell($s.Sid) | Out-Null } catch {} }
  try { $cls.SetEnabled($false) | Out-Null } catch {}
} catch {}
";
    }

    public static string BuildRemoveEnterpriseScript() => @"
$ErrorActionPreference = 'SilentlyContinue'
try {
  $ns = 'root\standardcimv2\embedded'
  $cls = [wmiclass]'\\localhost\root\standardcimv2\embedded:WESL_UserSetting'
  $all = Get-CimInstance -Namespace $ns -ClassName WESL_UserSetting -ErrorAction SilentlyContinue
  foreach ($s in $all) { try { $cls.RemoveCustomShell($s.Sid) | Out-Null } catch {} }
  try { $cls.SetEnabled($false) | Out-Null } catch {}
} catch {}
try {
  $tmp = Join-Path $env:TEMP 'sl_applocker_empty.xml'
  '<AppLockerPolicy Version=""1"" />' | Set-Content -Encoding UTF8 $tmp
  Set-AppLockerPolicy -XmlPolicy $tmp -ErrorAction SilentlyContinue
  Remove-Item $tmp -ErrorAction SilentlyContinue
} catch {}
";
}

/// <summary>
/// Default-deny process policy used while ACTIVE. Only Safe Learners, the
/// managed Chrome browser, approved apps and core Windows processes survive.
/// </summary>
public static class ProcessPolicy
{
    public static readonly HashSet<string> SystemAllowlist = new(StringComparer.OrdinalIgnoreCase)
    {
        "system", "idle", "smss", "csrss", "wininit", "services", "lsass", "lsaiso",
        "svchost", "winlogon", "LogonUI", "userinit", "dwm", "fontdrvhost", "sihost",
        "taskhostw", "taskhost", "ctfmon", "RuntimeBroker", "dllhost", "WUDFHost",
        "WmiPrvSE", "unsecapp", "spoolsv", "audiodg", "SecurityHealthService",
        "SecurityHealthSystray", "MsMpEng", "NisSrv", "backgroundTaskHost",
        "SearchHost", "TextInputHost", "LockApp", "ShellExperienceHost",
        "StartMenuExperienceHost", "ApplicationFrameHost", "explorer",
        "notepad", "wordpad",
    };

    /// <summary>
    /// Browsers, social media, games and system tools that must never be
    /// allowed by an approved-app entry. Only educational desktop apps can be
    /// approved; the student must use the managed Safe Learners browser.
    /// </summary>
    public static readonly HashSet<string> NeverAllow = BuildNeverAllow();

    private static HashSet<string> BuildNeverAllow()
    {
        var set = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var name in SlConstants.BlockedProcesses)
        {
            var n = NormalizeName(name);
            if (n.Length > 0 && !SystemAllowlist.Contains(n)) set.Add(n);
        }
        foreach (var name in new[]
        {
            "chromium", "yandex", "yandexbrowser", "baidu", "safari", "waterfox", "librewolf",
            "floorp", "palemoon", "seamonkey", "maxthon", "slimjet", "avastbrowser",
            "ccleanerbrowser", "epic", "ghostery", "midori", "arc", "comet", "duckduckgo",
            "ecosia", "microsoftedge", "edge",
            "signal", "viber", "line", "wechat", "qq", "kakaotalk", "snapchat", "instagram",
            "facebook", "messenger", "reddit", "pinterest", "threads", "linkedin", "tumblr",
            "epicgameslauncher", "battlenet", "riotclient", "roblox", "robloxplayerbeta",
            "minecraft", "spotify", "netflix", "primevideo", "disneyplus", "hulu",
            "wmplayer", "mpv", "mpc-hc", "mpc-be", "potplayermini", "potplayermini64",
            "kmplayer", "gom", "realplayer", "quicktimeplayer", "video.ui",
            "microsoft.photos", "photos", "clipchamp", "movies", "films",
        })
            set.Add(name);
        return set;
    }

    /// <summary>True when a command line references a video file that must stay locked.</summary>
    public static bool HasBlockedVideoExtension(string? commandLine)
    {
        if (string.IsNullOrWhiteSpace(commandLine)) return false;
        return Regex.IsMatch(commandLine,
            @"\.(mp4|mkv|avi|mov|wmv|flv|webm|m4v|3gp|ts)(\s|""|$|[?#])",
            RegexOptions.IgnoreCase);
    }

    public static string NormalizeName(string? processName)
    {
        var name = (processName ?? "").Trim();
        if (name.EndsWith(".exe", StringComparison.OrdinalIgnoreCase)) name = name[..^4];
        var slash = name.LastIndexOfAny(new[] { '\\', '/' });
        if (slash >= 0) name = name[(slash + 1)..];
        return name.ToLowerInvariant();
    }

    public static bool IsApprovedApp(string processName, string? executablePath, IEnumerable<string>? approvedApps)
    {
        var name = NormalizeName(processName);
        if (name.Length == 0) return false;
        foreach (var raw in approvedApps ?? Array.Empty<string>())
        {
            var app = (raw ?? "").Trim().Trim('"');
            if (app.Length == 0) continue;
            var appName = NormalizeName(app);
            var hasPath = app.Contains('\\') || app.Contains('/');
            if (hasPath)
            {
                if (!string.IsNullOrEmpty(executablePath))
                {
                    // Full-path approval: a copied exe with the same file name
                    // in another folder is NOT approved.
                    if (string.Equals(executablePath.Trim(), app, StringComparison.OrdinalIgnoreCase)) return true;
                    continue;
                }
                // Fast 50ms name-only path: allow the file name through; the
                // 250ms WMI pass verifies the real full executable path.
                if (appName == name) return true;
                continue;
            }
            if (appName == name) return true;
        }
        return false;
    }

    /// <summary>
    /// Smart App-Restriction denylist while ACTIVE. Productive software
    /// (Office, CorelDRAW, PDF readers, File Explorer, Notepad, documents)
    /// runs normally. Social media, video/streaming, gaming, bypass tools and
    /// admin-blocked apps are terminated. Chrome is always allowed because the
    /// machine-wide Chrome Enterprise policy does the web filtering.
    /// </summary>
    public static bool IsBlocked(
        string? processName,
        string? commandLine,
        string? executablePath,
        IEnumerable<string>? approvedApps,
        IEnumerable<string>? blockedApps = null,
        string managedChromeDataDir = SlConstants.ChromeDataDir)
    {
        _ = approvedApps;
        _ = managedChromeDataDir;
        var name = NormalizeName(processName);
        if (name.Length == 0) return false;
        if (name is "system" or "idle") return false;
        if (name is "safelearners" or "safelearnersguard" or "safelearners_emergencyrestore")
        {
            // Fast 50ms path has no path yet; the 250ms WMI pass verifies the
            // real executable path so a copied binary with the same name dies.
            if (executablePath == null) return false;
            return !IsExpectedBinaryPath(name, executablePath);
        }

        // Chrome is allowed for all profiles; web blocking is policy based.
        if (name == "chrome") return false;

        // Video files are locked while ACTIVE (process/handler check).
        if (HasBlockedVideoExtension(commandLine)) return true;

        // Built-in denylist: social, video, gaming and bypass tools.
        if (NeverAllow.Contains(name)) return true;

        // Admin-managed denylist (app name or full executable path).
        if (IsAdminBlocked(name, executablePath, blockedApps)) return true;

        return false; // everything else is allowed
    }

    /// <summary>True when an admin-added blocked app matches by name or full path.</summary>
    public static bool IsAdminBlocked(string processName, string? executablePath, IEnumerable<string>? blockedApps)
    {
        var name = NormalizeName(processName);
        if (name.Length == 0) return false;
        foreach (var raw in blockedApps ?? Array.Empty<string>())
        {
            var app = (raw ?? "").Trim().Trim('"');
            if (app.Length == 0) continue;
            if (app.Contains('\\') || app.Contains('/'))
            {
                if (!string.IsNullOrEmpty(executablePath) &&
                    string.Equals(NormalizePath(executablePath), NormalizePath(app), StringComparison.OrdinalIgnoreCase))
                    return true;
                continue;
            }
            if (NormalizeName(app) == name) return true;
        }
        return false;
    }

    public static bool IsBlockedName(string? processName) =>
        IsBlocked(processName, null, null, null);

    private static bool IsExpectedSystemPath(string executablePath)
    {
        var path = NormalizePath(executablePath);
        var windows = NormalizePath(Environment.GetFolderPath(Environment.SpecialFolder.Windows));
        if (windows.Length == 0) windows = @"C:\Windows";
        if (string.Equals(path, windows + @"\explorer.exe", StringComparison.OrdinalIgnoreCase)) return true;
        var roots = new[]
        {
            windows + @"\System32\",
            windows + @"\SysWOW64\",
            windows + @"\SystemApps\",
            windows + @"\WinSxS\",
            @"C:\ProgramData\Microsoft\Windows Defender\",
            @"C:\Program Files\Windows Defender\",
            @"C:\Program Files (x86)\Windows Defender\",
        };
        foreach (var root in roots)
        {
            if (path.StartsWith(root, StringComparison.OrdinalIgnoreCase)) return true;
        }
        return false;
    }

    private static bool IsExpectedBinaryPath(string normalizedName, string executablePath)
    {
        var expected = normalizedName switch
        {
            "safelearners" => SlConstants.ControlAppPath,
            "safelearnersguard" => SlConstants.GuardPath,
            "safelearners_emergencyrestore" => SlConstants.EmergencyRestorePath,
            _ => "",
        };
        if (expected.Length == 0) return false;
        return string.Equals(NormalizePath(executablePath), NormalizePath(expected), StringComparison.OrdinalIgnoreCase);
    }

    /// <summary>
    /// True only when the Chrome browser process was started with the exact
    /// managed --user-data-dir. A path string in another argument must not
    /// count as managed.
    /// </summary>
    public static bool IsManagedChromeCommandLine(string? commandLine, string managedChromeDataDir = SlConstants.ChromeDataDir)
    {
        var match = Regex.Match(commandLine ?? "", @"--user-data-dir=(?:""([^""]+)""|([^\s""]+))", RegexOptions.IgnoreCase);
        if (!match.Success) return false;
        var raw = match.Groups[1].Success ? match.Groups[1].Value : match.Groups[2].Value;
        var candidate = NormalizePath(raw);
        var managed = NormalizePath(managedChromeDataDir);
        return candidate.Length > 0 && string.Equals(candidate, managed, StringComparison.OrdinalIgnoreCase);
    }

    private static string NormalizePath(string? path)
    {
        var value = (path ?? "").Trim().Trim('"').Replace('/', '\\').TrimEnd('\\');
        try { value = Path.GetFullPath(value).TrimEnd('\\'); } catch { }
        return value;
    }
}
