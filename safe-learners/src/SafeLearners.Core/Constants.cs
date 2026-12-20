namespace SafeLearners.Core;

/// <summary>Shared constants for the Safe Learners ecosystem.</summary>
public static class SlConstants
{
    public const string ProductName = "Safe Learners";
    public const string Version = "1.0.0";

    public const string InstallDir = @"C:\Program Files\Safe Learners";
    public const string ControlAppPath = @"C:\Program Files\Safe Learners\SafeLearners.exe";
    public const string GuardPath = @"C:\Program Files\Safe Learners\SafeLearnersGuard.exe";
    public const string EmergencyRestorePath = @"C:\Program Files\Safe Learners\SafeLearners_EmergencyRestore.exe";
    public const string GuardServiceName = "SafeLearnersGuard";

    public const string DataDir = @"C:\ProgramData\SafeLearners";
    public const string UiDir = DataDir + @"\ui";
    public const string StudyHomePath = UiDir + @"\study-home.html";
    public const string StudyHomeUrl = "file:///C:/ProgramData/SafeLearners/ui/study-home.html";
    public const string StudyHomeAllowPattern = "file:///C:/ProgramData/SafeLearners/ui/*";

    /// <summary>Internal browser schemes that must never be blocked by URLBlocklist.</summary>
    public static readonly string[] InternalAllowPatterns =
    {
        "about:*",
        "data:*",
        "blob:*",
        "app://*",
    };
    public const string ChromeDataDir = DataDir + @"\ChromeData";
    public const string SystemDir = DataDir + @"\system";
    public const string LogsDir = DataDir + @"\logs";
    public const string VaultPath = DataDir + @"\vault.dat";
    public const string LegacyVaultPath = SystemDir + @"\state.vault";
    public const string PinPath = SystemDir + @"\pin.json";
    public const string GuardLogPath = LogsDir + @"\guard.log";
    public const string ControlLogPath = LogsDir + @"\control.log";

    public const string ChromePolicyKey = @"SOFTWARE\Policies\Google\Chrome";
    public const string ChromePolicyKeyWow = @"SOFTWARE\WOW6432Node\Policies\Google\Chrome";
    public const string ChromePolicyKeyHkcu = @"Software\Policies\Google\Chrome";
    public const string PoliciesSystemKey = @"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System";
    public const string PoliciesExplorerKey = @"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\Explorer";
    public const string PoliciesWindowsSystemKey = @"SOFTWARE\Policies\Microsoft\Windows\System";
    public const string RemovableStorageDevicesKey = @"SOFTWARE\Policies\Microsoft\Windows\RemovableStorageDevices";
    public const string PowerKey = @"SYSTEM\CurrentControlSet\Control\Session Manager\Power";
    public const string WinlogonKey = @"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon";
    public const string HkcuWinlogonKey = @"Software\Microsoft\Windows NT\CurrentVersion\Winlogon";
    public const string UsbStorKey = @"SYSTEM\CurrentControlSet\Services\USBSTOR";

    /// <summary>Removable storage device class GUIDs denied while ACTIVE.</summary>
    public static readonly string[] RemovableStorageClassGuids =
    {
        "{53f56307-b6bf-11d0-94f2-00a0c91efb8b}", // Removable disks / USB flash drives
        "{53f56308-b6bf-11d0-94f2-00a0c91efb8b}", // CD / DVD drives
        "{53f56311-b6bf-11d0-94f2-00a0c91efb8b}", // Floppy drives
        "{6AC27878-A6FA-4155-BA85-F98F491D4F33}", // WPD / MTP phones and cameras
        "{F33FDC04-D1AC-4E8E-9A30-19BBD4B108AE}", // WPD / MTP devices
    };

    public const string GuardPipeName = "SafeLearnersGuard";

    /// <summary>File associations used while ACTIVE: documents open, videos are blocked.</summary>
    public const string BlockedVideoProgId = "SafeLearners.BlockedVideo";
    public const string BlockedFileSwitch = "--blocked-file";
    public static readonly string[] VideoExtensions =
    {
        ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".3gp",
    };
    public static readonly string[] DocumentExtensions =
    {
        ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".pdf", ".txt", ".rtf", ".csv",
    };
    // Public Render backend used by installed PCs. LAN and localhost stay as fallbacks.
    public const string DefaultApiBaseUrl = "https://scholaxia1.onrender.com";
    public const string LanApiBaseUrl = "http://192.168.96.202:8000";
    public const string LocalApiBaseUrl = "http://127.0.0.1:8000";

    // Derived from the backend SECRET_KEY with HKDF (see app/core/sl_signing.py).
    // Rebuild with safe-learners/scripts/embed-public-key.py after rotating
    // SECRET_KEY or setting SL_SIGNING_KEY_SEED.
    public const string EmbeddedPublicKeyB64 = "RrwrCKKFWb/hvAvshazosSnxkHyLHcOnvQvEdFq5TOQ=";
    public const string EmbeddedKeyId = "644f651ad49ea805";

    public const int HeartbeatMs = 2000;
    public const int EnforcementTickMs = 50;
    public const int WatchdogMs = 250;
    public const int PolicyReassertMs = 30000;
    public const int BootLockReassertMs = 300000;

    public static readonly string[] PaymentDomains =
    {
        "checkout.paystack.com",
        "standard.paystack.co",
        "checkout.flutterwave.com",
    };

    /// <summary>
    /// Explicitly blocked processes (without .exe) while a device is ACTIVE.
    /// The process policy is default-deny, so this list is also a fast-path
    /// block list for consoles, utilities, browsers, social apps and games.
    /// </summary>
    public static readonly string[] BlockedProcesses =
    {
        // Consoles, shells and system tools
        "cmd", "powershell", "pwsh", "powershell_ise", "wt", "WindowsTerminal", "conhost",
        "taskmgr", "Taskmgr", "regedit", "reg", "mmc", "gpedit", "secpol", "compmgmt",
        "devmgmt", "msconfig", "control", "SystemSettings", "wscript", "cscript", "mshta",
        "rundll32", "wmic", "ProcessHacker", "procexp",
        // Other browsers and network tools
        "msedge", "firefox", "brave", "opera", "opera_gx", "vivaldi", "tor",
        "AnyDesk", "TeamViewer", "NordVPN", "ExpressVPN", "ProtonVPN", "openvpn",
        "wireguard", "tailscale", "ZeroTier",
        // Social, chat, games, stores and media
        "tiktok", "whatsapp", "discord", "telegram", "steam", "steamwebhelper",
        "WinStore.App", "Microsoft.StorePurchaseApp", "ApplicationFrameHost",
        "Cortana", "SearchApp", "GameBar", "Skype", "Teams", "ms-teams", "Zoom",
        "VLC", "vlc", "obs64", "obs32", "Bandicam", "Camtasia", "ShareX",
        // Video players and media apps blocked while ACTIVE
        "wmplayer", "mpv", "mpc-hc", "mpc-be", "PotPlayerMini", "PotPlayerMini64",
        "KMPlayer", "GOM", "RealPlayer", "QuickTimePlayer", "Video.UI",
        "Microsoft.Photos", "Photos", "Clipchamp", "Movies", "Films",
    };

    /// <summary>Keyboard behaviour blocked while ACTIVE (Ctrl+Shift+Alt+U stays open).</summary>
    public static readonly string[] PoliciesLockedNames = { "DisableTaskMgr", "DisableRegistryTools" };
}
