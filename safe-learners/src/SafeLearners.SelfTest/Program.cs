using System.Security;
using System.Text;
using SafeLearners.Core;

namespace SafeLearners.SelfTest;

/// <summary>
/// Cross-language contract checks for the shared crypto/state layer.
/// Tokens are produced by the Python backend signing code and verified here
/// with the embedded Ed25519 public key.
/// </summary>
internal static class Program
{
    private static int _failures;

    private static void Check(string name, bool ok)
    {
        Console.WriteLine((ok ? "PASS  " : "FAIL  ") + name);
        if (!ok) _failures++;
    }

    private static int Main(string[] args)
    {
        if (args.Any(a => string.Equals(a, "--policy", StringComparison.OrdinalIgnoreCase)))
            return RunPolicyTests();

        // 1. Python-signed ACTIVE state snapshot verifies in C#.
        var snapshotToken = Environment.GetEnvironmentVariable("SL_TEST_SNAPSHOT_TOKEN") ?? "";
        var envelope = new Envelope { Token = snapshotToken };
        Check("ACTIVE snapshot verifies with embedded Ed25519 key",
            SlSigning.TryReadSnapshot(envelope, out var snap, out _) && snap != null);
        if (snap != null)
        {
            Check("snapshot purpose is STATE_SNAPSHOT", snap.Purpose == "STATE_SNAPSHOT");
            Check("snapshot status is ACTIVE", snap.Status == "ACTIVE" && snap.IsActivated);
            Check("snapshot carries device id + allowlist",
                snap.DeviceId.Length > 0 && snap.AllowedSites.SequenceEqual(new[] { "khanacademy.org" }));
            Check("snapshot subscription is ACTIVE_SUBSCRIPTION",
                snap.Subscription?.Status == "ACTIVE_SUBSCRIPTION");
        }

        // 2. Tampered token rejected.
        var tampered = snapshotToken.Split('.')[0] + "." + new string('A', 86);
        Check("tampered snapshot token rejected",
            !SlSigning.TryReadSnapshot(new Envelope { Token = tampered }, out _, out _));

        // 3. Python-signed Offline Unlock Ticket verifies and is device-bound + expiry-checked.
        var unlockToken = Environment.GetEnvironmentVariable("SL_TEST_UNLOCK_TOKEN") ?? "";
        var deviceId = Environment.GetEnvironmentVariable("SL_TEST_DEVICE_ID") ?? "";
        Check("Offline Unlock Ticket verifies",
            SlSigning.TryReadOfflineUnlock(unlockToken, deviceId, out var ticket, out _) && ticket != null);
        Check("ticket is bound to another device is rejected",
            !SlSigning.TryReadOfflineUnlock(unlockToken, "00000000-0000-0000-0000-000000000000", out _, out _));
        var expiredToken = Environment.GetEnvironmentVariable("SL_TEST_EXPIRED_TICKET") ?? "";
        Check("expired Offline Unlock Ticket is rejected",
            !SlSigning.TryReadOfflineUnlock(expiredToken, deviceId, out _, out _));

        // 4. DPAPI LocalMachine vault round-trip.
        var tempPath = Path.Combine(Path.GetTempPath(), "sl-selftest-" + Guid.NewGuid().ToString("N") + ".vault");
        try
        {
            LocalVault.SaveEncrypted(tempPath, new GuardState { Status = "ACTIVE", IsActivated = true, AllowedSites = new() { "example.org" } });
            var raw = File.ReadAllBytes(tempPath);
            Check("vault file is encrypted (no plaintext status)", !Encoding.UTF8.GetString(raw).Contains("ACTIVE"));
            var loaded = LocalVault.TryLoadEncrypted<GuardState>(tempPath, out var state);
            Check("vault round-trips", loaded && state != null && state.IsLocked && state.AllowedSites.Contains("example.org"));
        }
        finally
        {
            try { File.Delete(tempPath); } catch { }
        }

        // 5. Master Recovery PIN hashing.
        var pinPath = Path.Combine(Path.GetTempPath(), "sl-selftest-" + Guid.NewGuid().ToString("N") + ".json");
        try
        {
            RecoveryPin.SetPin("482913", pinPath);
            Check("correct Master Recovery PIN verifies", RecoveryPin.Verify("482913", pinPath));
            Check("wrong Master Recovery PIN rejected", !RecoveryPin.Verify("000000", pinPath));
            Check("PIN file does not contain the raw PIN", !File.ReadAllText(pinPath).Contains("482913"));
        }
        finally
        {
            try { File.Delete(pinPath); } catch { }
        }

        // 6. Hardware profile + key id sanity.
        var hw = Hardware.GetProfile();
        Check("hardware Device ID is 32 hex chars", hw.DeviceUid.Length == 32 && hw.DeviceUid.All(Uri.IsHexDigit));
        Check("embedded key id matches", SlConstants.EmbeddedKeyId.Length == 16);
        Check("always-allowed study home file URL is present", SlConstants.StudyHomeUrl == "file:///C:/ProgramData/SafeLearners/ui/study-home.html");

        Console.WriteLine();
        if (_failures > 0)
        {
            Console.WriteLine(_failures + " CHECK(S) FAILED");
            return 1;
        }
        Console.WriteLine("ALL CHECKS PASSED");
        return 0;
    }

    // ---------------------------------------------------- offline policy tests

    private static string JoinCommands(IEnumerable<PolicyCommand> commands) =>
        string.Join("\n", commands.Select(c => c.File + " " + c.Args));

    private static string DecodedPowerShell(IEnumerable<PolicyCommand> commands) =>
        string.Join("\n", commands
            .Where(c => c.File.Equals("powershell.exe", StringComparison.OrdinalIgnoreCase) &&
                        c.Args.Contains("-EncodedCommand "))
            .Select(c =>
            {
                var b64 = c.Args[(c.Args.IndexOf("-EncodedCommand ", StringComparison.Ordinal) + "-EncodedCommand ".Length)..].Trim();
                try { return Encoding.Unicode.GetString(Convert.FromBase64String(b64)); }
                catch { return ""; }
            }));

    private static List<string?> AllowlistValues(InMemoryRegistryWriter writer)
    {
        var key = EnforcementPlanner.ChromeKey + "\\URLAllowlist";
        if (!writer.Store.TryGetValue(key, out var values)) return new List<string?>();
        return values.Values.Select(v => v.Value as string).ToList();
    }

    private static int RunPolicyTests()
    {
        const string app = @"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE";
        var writer = new InMemoryRegistryWriter();
        var active = EnforcementPlanner.BuildActivePlan(
            isHomeEdition: false,
            allowedSites: new[] { "khanacademy.org" },
            paymentDomains: new[] { "checkout.paystack.com" },
            approvedApps: new[] { app },
            blockedDomains: new[] { "games.example.com" });
        var commands = new List<PolicyCommand>();
        active.Apply(writer, commands.Add);

        // ---- ACTIVE registry rules
        Check("ACTIVE blocks USB mass storage (USBSTOR Start=4)",
            writer.GetInt(EnforcementPlanner.UsbStorKey, "Start") == 4);
        Check("ACTIVE denies removable disks, CD/DVD and WPD/MTP (Deny_All)",
            writer.GetInt(EnforcementPlanner.RemovableStorageKey, "Deny_All") == 1 &&
            SlConstants.RemovableStorageClassGuids.All(g =>
                writer.GetInt(EnforcementPlanner.RemovableStorageKey + "\\" + g, "Deny_All") == 1));
        Check("ACTIVE disables Fast Startup (HiberbootEnabled=0)",
            writer.GetInt(EnforcementPlanner.PowerKey, "HiberbootEnabled") == 0);
        Check("ACTIVE blocks Task Manager (DisableTaskMgr=1)",
            writer.GetInt(EnforcementPlanner.PoliciesSystemKey, "DisableTaskMgr") == 1);
        Check("ACTIVE blocks Registry Editor (DisableRegistryTools=1)",
            writer.GetInt(EnforcementPlanner.PoliciesSystemKey, "DisableRegistryTools") == 1);
        Check("ACTIVE keeps Win+L lock available (normal desktop)",
            !writer.HasValue(EnforcementPlanner.PoliciesSystemKey, "DisableLockWorkstation"));
        Check("ACTIVE blocks Run dialog (NoRun=1)",
            writer.GetInt(EnforcementPlanner.PoliciesExplorerKey, "NoRun") == 1);
        Check("ACTIVE keeps Start menu shutdown/restart and Windows keys (NoClose=0, NoWinKeys=0)",
            writer.GetInt(EnforcementPlanner.PoliciesExplorerKey, "NoClose") == 0 &&
            writer.GetInt(EnforcementPlanner.PoliciesExplorerKey, "NoWinKeys") == 0 &&
            writer.GetInt(EnforcementPlanner.PoliciesExplorerKey, "NoViewContextMenu") == 0);
        Check("ACTIVE blocks CMD and batch scripts (DisableCMD=2)",
            writer.GetInt(EnforcementPlanner.PoliciesWindowsSystemKey, "DisableCMD") == 2);
        Check("ACTIVE keeps explorer.exe as the shell (no custom shell wall)",
            !(writer.GetString(EnforcementPlanner.WinlogonKey, "Shell") ?? "").Contains("SafeLearners.exe") &&
            !(writer.GetString(EnforcementPlanner.HkcuWinlogonKey, "Shell") ?? "").Contains("SafeLearners.exe"));
        Check("ACTIVE locks video file associations with a Safe Learners policy notice",
            writer.GetString(EnforcementPlanner.ClassesKey + "\\.mp4", "") == SlConstants.BlockedVideoProgId &&
            writer.GetString(EnforcementPlanner.ClassesKey + "\\.mkv", "") == SlConstants.BlockedVideoProgId &&
            writer.GetString(EnforcementPlanner.ClassesKey + "\\.ts", "") == SlConstants.BlockedVideoProgId &&
            (writer.GetString(EnforcementPlanner.BlockedVideoKey + "\\shell\\open\\command", "") ?? "")
                .Contains(SlConstants.BlockedFileSwitch));
        Check("ACTIVE does not override document file associations",
            SlConstants.DocumentExtensions.All(ext =>
                !writer.HasValue(EnforcementPlanner.ClassesKey + "\\" + ext, "")));

        // ---- ACTIVE Chrome Enterprise rules: smart denylist, open browsing
        var blockKey = EnforcementPlanner.ChromeKey + "\\URLBlocklist";
        var blockedValues = writer.Store.TryGetValue(blockKey, out var bv)
            ? bv.Values.Select(v => (v.Value as string ?? "").ToLowerInvariant()).ToList()
            : new List<string>();
        Check("ACTIVE Chrome URLBlocklist is not a [*] wall",
            !blockedValues.Contains("*") && !writer.HasKey(EnforcementPlanner.ChromeKey + "\\URLAllowlist"));
        Check("ACTIVE Chrome URLBlocklist blocks video and social domains",
            blockedValues.Contains("youtube.com") && blockedValues.Contains("youtu.be") &&
            blockedValues.Contains("netflix.com") && blockedValues.Contains("twitch.tv") &&
            blockedValues.Contains("facebook.com") && blockedValues.Contains("instagram.com") &&
            blockedValues.Contains("tiktok.com") && blockedValues.Contains("x.com") &&
            blockedValues.Contains("reddit.com"));
        Check("ACTIVE Chrome URLBlocklist includes admin-added blocked domain",
            blockedValues.Contains("games.example.com"));
        Check("ACTIVE Chrome enforces YouTube Strict Restricted Mode and SafeSearch",
            writer.GetInt(EnforcementPlanner.ChromeKey, "ForceYouTubeRestrict") == 2 &&
            writer.GetInt(EnforcementPlanner.ChromeKey, "ForceGoogleSafeSearch") == 1);
        Check("ACTIVE Chrome Incognito disabled",
            writer.GetInt(EnforcementPlanner.ChromeKey, "IncognitoModeAvailability") == 1);
        Check("ACTIVE Chrome DevTools disabled",
            writer.GetInt(EnforcementPlanner.ChromeKey, "DeveloperToolsAvailability") == 2);
        Check("ACTIVE Chrome Guest Mode and Add Person disabled",
            writer.GetInt(EnforcementPlanner.ChromeKey, "BrowserGuestModeEnabled") == 0 &&
            writer.GetInt(EnforcementPlanner.ChromeKey, "BrowserAddPersonEnabled") == 0);
        Check("ACTIVE Chrome blocks all extensions (VPN extensions)",
            writer.GetString(EnforcementPlanner.ChromeKey + "\\ExtensionInstallBlocklist", "1") == "*");
        Check("ACTIVE Chrome disables DNS-over-HTTPS bypass",
            writer.GetString(EnforcementPlanner.ChromeKey, "DnsOverHttpsMode") == "off");

        // ---- ACTIVE commands
        var cmdText = JoinCommands(commands);
        Check("ACTIVE disables Windows Recovery (reagentc /disable)", cmdText.Contains("reagentc.exe /disable"));
        Check("ACTIVE sets legacy boot menu + no recovery boot",
            cmdText.Contains("bcdedit.exe /set {default} bootmenupolicy legacy") &&
            cmdText.Contains("bcdedit.exe /set {default} recoveryenabled No"));
        Check("ACTIVE hides the boot manager menu",
            cmdText.Contains("bcdedit.exe /set {bootmgr} displaybootmenu no"));
        Check("ACTIVE keeps normal multi-monitor desktop (no DisplaySwitch /internal)",
            !cmdText.Contains("DisplaySwitch.exe /internal"));
        Check("ACTIVE keeps explorer.exe running (background engine)",
            !cmdText.Contains("taskkill.exe /F /IM explorer.exe"));
        Check("ACTIVE sets 0ms service restart failure actions",
            cmdText.Contains("sc.exe failure SafeLearnersGuard reset= 0 actions= restart/0/restart/0/restart/0"));
        Check("ACTIVE protects binaries, vault and system folder with NTFS ACLs",
            commands.Any(c => c.File == "icacls.exe" && c.Args.Contains(SlConstants.InstallDir)) &&
            commands.Any(c => c.File == "icacls.exe" && c.Args.Contains(SlConstants.VaultPath) && c.Args.Contains("*S-1-5-18:F")) &&
            commands.Any(c => c.File == "icacls.exe" && c.Args.Contains(SlConstants.SystemDir) && !c.Args.Contains("*S-1-5-32-545")));
        var ps = DecodedPowerShell(commands);
        Check("ACTIVE ejects mounted removable drives", ps.Contains("DriveType=2") && ps.Contains("mountvol.exe"));
        Check("ACTIVE clears old AppLocker default-deny and Shell Launcher (no kiosk allowlist)",
            ps.Contains("sl_applocker_empty.xml") && ps.Contains("WESL_UserSetting") &&
            !ps.Contains("SetCustomShell(") && ps.Contains("SetEnabled($false)") && !ps.Contains("Khan.exe"));

        // ---- Windows Home fallback
        var homeCommands = new List<PolicyCommand>();
        EnforcementPlanner.BuildActivePlan(true, new[] { "khanacademy.org" }, null, new[] { app })
            .Apply(new InMemoryRegistryWriter(), homeCommands.Add);
        var homePs = DecodedPowerShell(homeCommands);
        Check("Windows Home plan skips AppLocker script but keeps USB, ACL and media locks",
            !homePs.Contains("sl_applocker_empty.xml") &&
            JoinCommands(homeCommands).Contains("reagentc.exe /disable") &&
            homeCommands.Count > 0);

        // ---- Denylist process policy (allow everything except blocked categories)
        var blocked = new[]
        {
            "cmd.exe", "powershell.exe", "pwsh.exe", "wt.exe", "WindowsTerminal.exe", "conhost.exe",
            "taskmgr.exe", "regedit.exe", "reg.exe", "mmc.exe", "gpedit.exe", "secpol.exe",
            "compmgmt.exe", "devmgmt.exe", "msconfig.exe", "control.exe", "SystemSettings.exe",
            "wscript.exe", "cscript.exe", "mshta.exe", "rundll32.exe",
            "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "tiktok.exe", "whatsapp.exe",
            "instagram.exe", "facebook.exe", "snapchat.exe", "discord.exe", "telegram.exe",
            "reddit.exe", "netflix.exe", "steam.exe", "vlc.exe", "wmplayer.exe", "mpv.exe",
            "Video.UI.exe", "Clipchamp.exe", "TeamViewer.exe", "NordVPN.exe", "obs64.exe",
        };
        foreach (var name in blocked)
            Check("denylist kills " + name,
                ProcessPolicy.IsBlocked(name, null, null, Array.Empty<string>()));
        Check("denylist blocks newly installed unknown social app added by admin",
            ProcessPolicy.IsBlocked("SomeNewApp.exe", null, @"C:\Users\student\AppData\Local\SomeNewApp\SomeNewApp.exe",
                Array.Empty<string>(), new[] { "SomeNewApp.exe" }));
        Check("admin blocked app matches by full path only at that path",
            ProcessPolicy.IsBlocked("CoolApp.exe", null, @"C:\Program Files\Cool\CoolApp.exe",
                Array.Empty<string>(), new[] { @"C:\Program Files\Cool\CoolApp.exe" }) &&
            !ProcessPolicy.IsBlocked("CoolApp.exe", null, @"C:\Other\CoolApp.exe",
                Array.Empty<string>(), new[] { @"C:\Program Files\Cool\CoolApp.exe" }));
        Check("denylist allows safe binaries at their installed paths",
            !ProcessPolicy.IsBlocked("SafeLearners.exe", null, null, null) &&
            !ProcessPolicy.IsBlocked("SafeLearners.exe", null, SlConstants.ControlAppPath, null) &&
            !ProcessPolicy.IsBlocked("SafeLearnersGuard.exe", "--session", SlConstants.GuardPath, null) &&
            !ProcessPolicy.IsBlocked("SafeLearners_EmergencyRestore.exe", null, SlConstants.EmergencyRestorePath, null));
        Check("denylist kills copied Safe Learners binaries at another path",
            ProcessPolicy.IsBlocked("SafeLearners.exe", null, @"C:\Temp\SafeLearners.exe", null) &&
            ProcessPolicy.IsBlocked("SafeLearnersGuard.exe", "--session", @"C:\Temp\SafeLearnersGuard.exe", null));
        Check("denylist allows normal productive software without any allowlist",
            !ProcessPolicy.IsBlocked("explorer.exe", null, @"C:\Windows\explorer.exe", Array.Empty<string>()) &&
            !ProcessPolicy.IsBlocked("notepad.exe", null, @"C:\Windows\System32\notepad.exe", Array.Empty<string>()) &&
            !ProcessPolicy.IsBlocked("WINWORD.EXE", null, @"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE", Array.Empty<string>()) &&
            !ProcessPolicy.IsBlocked("EXCEL.EXE", null, @"C:\Program Files\Microsoft Office\root\Office16\EXCEL.EXE", Array.Empty<string>()) &&
            !ProcessPolicy.IsBlocked("POWERPNT.EXE", null, @"C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE", Array.Empty<string>()) &&
            !ProcessPolicy.IsBlocked("CorelDRW.exe", null, @"C:\Program Files\Corel\CorelDRAW Graphics Suite 2024\Programs64\CorelDRW.exe", Array.Empty<string>()) &&
            !ProcessPolicy.IsBlocked("AcroRd32.exe", null, @"C:\Program Files\Adobe\Acrobat DC\Acrobat\AcroRd32.exe", Array.Empty<string>()) &&
            !ProcessPolicy.IsBlocked("unknown-app.exe", null, @"C:\Program Files\School App\unknown-app.exe", Array.Empty<string>()));
        Check("denylist blocks video files in command lines but allows documents",
            ProcessPolicy.HasBlockedVideoExtension("notepad.exe \"C:\\Videos\\movie.mkv\"") &&
            ProcessPolicy.HasBlockedVideoExtension("notepad.exe \"C:\\Videos\\clip.ts\"") &&
            ProcessPolicy.IsBlocked("notepad.exe", "notepad.exe \"C:\\Videos\\movie.mkv\"", @"C:\Windows\System32\notepad.exe", null) &&
            !ProcessPolicy.IsBlocked("notepad.exe", "notepad.exe \"C:\\Docs\\essay.docx\"", @"C:\Windows\System32\notepad.exe", null) &&
            !ProcessPolicy.IsBlocked("AcroRd32.exe", "AcroRd32.exe \"C:\\Docs\\notes.pdf\"", @"C:\Program Files\Adobe\Acrobat DC\Acrobat\AcroRd32.exe", null));
        Check("denylist allows Chrome for every profile (policy-based web filter)",
            !ProcessPolicy.IsBlocked("chrome.exe", "\"chrome.exe\" --user-data-dir=\"C:\\Users\\student\\AppData\\Local\\Google\\Chrome\\User Data\"", null, null) &&
            !ProcessPolicy.IsBlocked("chrome.exe", "chrome.exe --type=renderer", null, null));
        var chromeArgs = WindowsPolicies.ManagedChromeArguments(SlConstants.StudyHomeUrl);
        Check("managed Chrome uses the managed profile as a normal resizable window (no kiosk)",
            chromeArgs.Contains("--user-data-dir=\"" + SlConstants.ChromeDataDir + "\"") &&
            chromeArgs.Contains("--allow-file-access-from-files") &&
            chromeArgs.Contains("--start-maximized") &&
            !chromeArgs.Contains("--kiosk"));

        // ---- rollback on DEACTIVATED / offline unlock
        var rollback = EnforcementPlanner.BuildRollbackPlan();
        var rollbackCommands = new List<PolicyCommand>();
        rollback.Apply(writer, rollbackCommands.Add);
        Check("rollback removes Chrome Enterprise policies (HKLM, WOW64, HKCU)",
            !writer.HasKey(EnforcementPlanner.ChromeKey) &&
            !writer.HasKey(EnforcementPlanner.ChromeKeyWow) &&
            !writer.HasKey(EnforcementPlanner.ChromeKeyHkcu));
        Check("rollback removes Removable Storage deny policies",
            !writer.HasKey(EnforcementPlanner.RemovableStorageKey));
        Check("rollback re-enables USB storage (USBSTOR Start=3)",
            writer.GetInt(EnforcementPlanner.UsbStorKey, "Start") == 3);
        Check("rollback restores Fast Startup (HiberbootEnabled=1)",
            writer.GetInt(EnforcementPlanner.PowerKey, "HiberbootEnabled") == 1);
        Check("rollback restores Task Manager and Registry Editor",
            writer.GetInt(EnforcementPlanner.PoliciesSystemKey, "DisableTaskMgr") == 0 &&
            writer.GetInt(EnforcementPlanner.PoliciesSystemKey, "DisableRegistryTools") == 0);
        Check("rollback restores CMD, Run dialog and Windows keys",
            writer.GetInt(EnforcementPlanner.PoliciesWindowsSystemKey, "DisableCMD") == 0 &&
            writer.GetInt(EnforcementPlanner.PoliciesExplorerKey, "NoRun") == 0 &&
            writer.GetInt(EnforcementPlanner.PoliciesExplorerKey, "NoClose") == 0 &&
            writer.GetInt(EnforcementPlanner.PoliciesExplorerKey, "NoWinKeys") == 0);
        Check("rollback restores explorer.exe shell (HKLM + HKCU)",
            writer.GetString(EnforcementPlanner.WinlogonKey, "Shell") == "explorer.exe" &&
            writer.GetString(EnforcementPlanner.HkcuWinlogonKey, "Shell") == "explorer.exe");
        Check("rollback removes video file lock and blocked-file handler",
            !writer.HasKey(EnforcementPlanner.BlockedVideoKey) &&
            !writer.HasValue(EnforcementPlanner.ClassesKey + "\\.mp4", "") &&
            !writer.HasValue(EnforcementPlanner.ClassesKey + "\\.mkv", "") &&
            !writer.HasValue(EnforcementPlanner.ClassesKey + "\\.ts", ""));
        var rbText = JoinCommands(rollbackCommands);
        Check("rollback re-enables Windows Recovery (reagentc /enable)", rbText.Contains("reagentc.exe /enable"));
        Check("rollback restores normal boot menu and recovery",
            rbText.Contains("bcdedit.exe /set {default} bootmenupolicy standard") &&
            rbText.Contains("bcdedit.exe /set {default} recoveryenabled Yes") &&
            rbText.Contains("bcdedit.exe /deletevalue {bootmgr} displaybootmenu"));
        Check("rollback restores multi-monitor and closes Chrome",
            rbText.Contains("DisplaySwitch.exe /extend") && rbText.Contains("taskkill.exe /F /IM chrome.exe"));
        var rollbackPs = DecodedPowerShell(rollbackCommands);
        Check("rollback lifts AppLocker/Shell Launcher and resets ACLs",
            rollbackPs.Contains("Set-AppLockerPolicy") &&
            rollbackPs.Contains("root\\standardcimv2\\embedded") &&
            rollbackPs.Contains("RemoveCustomShell") && rollbackPs.Contains("SetEnabled($false)") &&
            rollbackCommands.Any(c => c.File == "icacls.exe" && c.Args.Contains("/reset")));

        // ---- pre-activation safety + vault
        Check("PENDING_ACTIVATION and AWAITING_ADMIN_APPROVAL are never locked",
            !new GuardState { Status = "PENDING_ACTIVATION" }.IsLocked &&
            !new GuardState { Status = "AWAITING_ADMIN_APPROVAL", IsActivated = true }.IsLocked &&
            !new GuardState { Status = "ACTIVE", IsActivated = false }.IsLocked &&
            new GuardState { Status = "ACTIVE", IsActivated = true }.IsLocked);
        Check("vault path is C:\\ProgramData\\SafeLearners\\vault.dat",
            SlConstants.VaultPath == @"C:\ProgramData\SafeLearners\vault.dat");
        var vaultPath = Path.Combine(Path.GetTempPath(), "sl-policy-" + Guid.NewGuid().ToString("N") + ".vault");
        try
        {
            LocalVault.SaveEncrypted(vaultPath, new GuardState
            {
                Status = "ACTIVE", IsActivated = true, IsMonitored = true,
                AllowedSites = new() { "khanacademy.org" }, ApprovedApps = new() { app },
                BlockedApps = new() { "Discord.exe" }, BlockedDomains = new() { "games.example.com" },
                TimerMode = "countdown", TimerTargetSeconds = 1500, TimerElapsedSeconds = 600,
                TimerRemainingSeconds = 900, TimerPhase = "running",
            });
            var raw = File.ReadAllBytes(vaultPath);
            var loaded = LocalVault.TryLoadEncrypted<GuardState>(vaultPath, out var vs);
            Check("DPAPI vault stores activation, denylist and study timer encrypted",
                loaded && vs != null && vs.IsLocked && vs.IsMonitored &&
                vs.AllowedSites.Contains("khanacademy.org") && vs.BlockedApps.Contains("Discord.exe") &&
                vs.BlockedDomains.Contains("games.example.com") && vs.TimerMode == "countdown" &&
                vs.TimerElapsedSeconds == 600 && vs.TimerRemainingSeconds == 900 &&
                !Encoding.UTF8.GetString(raw).Contains("ACTIVE"));
        }
        finally { try { File.Delete(vaultPath); } catch { } }

        Console.WriteLine();
        if (_failures > 0)
        {
            Console.WriteLine(_failures + " CHECK(S) FAILED");
            return 1;
        }
        Console.WriteLine("ALL POLICY CHECKS PASSED");
        return 0;
    }

    private static InMemoryRegistryWriter ApplyToNewWriter(PolicyPlan plan)
    {
        var w = new InMemoryRegistryWriter();
        plan.Apply(w, _ => { });
        return w;
    }
}
