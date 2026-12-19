using System.Diagnostics;
using System.Management;
using System.Security.Cryptography;
using System.Text;
using Microsoft.Win32;

namespace SafeLearners.Core;

public sealed class HardwareProfile
{
    public string DeviceUid { get; set; } = "";
    public string MotherboardUuid { get; set; } = "";
    public string CpuUuid { get; set; } = "";
    public string Hostname { get; set; } = "";
    public string WindowsEdition { get; set; } = "";
    public string OsVersion { get; set; } = "";
    public string ChromeVersion { get; set; } = "";
    public bool ChromeInstalled { get; set; }
    public bool IsHomeEdition { get; set; }
    public string? ChromePath { get; set; }
}

/// <summary>Hardware fingerprint, Windows edition and Chrome detection.</summary>
public static class Hardware
{
    public static string? FindChromePath()
    {
        var candidates = new List<string>
        {
            @"C:\Program Files\Google\Chrome\Application\chrome.exe",
            @"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                @"Google\Chrome\Application\chrome.exe"),
        };
        try
        {
            using var key = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe");
            var reg = key?.GetValue(null) as string;
            if (!string.IsNullOrWhiteSpace(reg)) candidates.Insert(0, reg!);
        }
        catch { }
        return candidates.FirstOrDefault(File.Exists);
    }

    public static string GetChromeVersion(string? path)
    {
        if (string.IsNullOrEmpty(path) || !File.Exists(path)) return "";
        try
        {
            var info = FileVersionInfo.GetVersionInfo(path);
            return info.FileVersion ?? info.ProductVersion ?? "";
        }
        catch { return ""; }
    }

    private static string WmiQuery(string wql, string property)
    {
        try
        {
            using var searcher = new ManagementObjectSearcher(wql);
            foreach (var obj in searcher.Get())
            {
                var value = obj[property]?.ToString();
                if (!string.IsNullOrWhiteSpace(value)) return value!.Trim();
            }
        }
        catch { }
        return "";
    }

    private static string MachineGuid()
    {
        try
        {
            using var key = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Cryptography");
            return key?.GetValue("MachineGuid")?.ToString() ?? "";
        }
        catch { return ""; }
    }

    public static string WindowsEditionRaw()
    {
        try
        {
            using var key = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows NT\CurrentVersion");
            var edition = key?.GetValue("EditionID")?.ToString() ?? "";
            var product = key?.GetValue("ProductName")?.ToString() ?? "";
            return string.IsNullOrWhiteSpace(edition) ? product : edition!;
        }
        catch { return ""; }
    }

    public static bool IsWindowsHome()
    {
        var edition = WindowsEditionRaw().ToLowerInvariant();
        return edition.Contains("core") || edition.Contains("home");
    }

    public static string WindowsEditionFriendly()
    {
        var raw = WindowsEditionRaw();
        var lower = raw.ToLowerInvariant();
        if (lower.StartsWith("core")) return "Home (" + raw + ")";
        if (lower.StartsWith("professional")) return "Pro";
        if (lower.StartsWith("education")) return "Education";
        if (lower.StartsWith("enterprise")) return "Enterprise";
        return string.IsNullOrWhiteSpace(raw) ? "Windows" : raw;
    }

    public static HardwareProfile GetProfile()
    {
        var machineGuid = MachineGuid();
        var biosSerial = WmiQuery("SELECT SerialNumber FROM Win32_BIOS", "SerialNumber");
        if (string.IsNullOrWhiteSpace(biosSerial)) biosSerial = WmiQuery("SELECT UUID FROM Win32_ComputerSystemProduct", "UUID");
        var board = WmiQuery("SELECT SerialNumber FROM Win32_BaseBoard", "SerialNumber");
        if (string.IsNullOrWhiteSpace(board)) board = WmiQuery("SELECT Product FROM Win32_BaseBoard", "Product");
        var cpu = WmiQuery("SELECT ProcessorId FROM Win32_Processor", "ProcessorId");
        var rawUuid = WmiQuery("SELECT UUID FROM Win32_ComputerSystemProduct", "UUID");

        var composite = $"{machineGuid}|{biosSerial}|{board}|{cpu}";
        var hash = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(composite))).ToLowerInvariant();
        var chromePath = FindChromePath();

        return new HardwareProfile
        {
            DeviceUid = hash[..32],
            MotherboardUuid = string.IsNullOrWhiteSpace(board) ? rawUuid : board,
            CpuUuid = cpu,
            Hostname = Environment.MachineName,
            WindowsEdition = WindowsEditionFriendly(),
            OsVersion = Environment.OSVersion.VersionString + " " + (Registry.GetValue(
                @"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows NT\CurrentVersion", "DisplayVersion", "") as string ?? ""),
            ChromeInstalled = chromePath != null,
            ChromePath = chromePath,
            ChromeVersion = GetChromeVersion(chromePath),
            IsHomeEdition = IsWindowsHome(),
        };
    }
}
