using System.Diagnostics;
using System.Runtime.InteropServices;
using SafeLearners.Core;

namespace SafeLearners.Guard;

/// <summary>Launches processes in the active interactive desktop session from LocalSystem.</summary>
public static class SessionLauncher
{
    [DllImport("kernel32.dll")]
    private static extern uint WTSGetActiveConsoleSessionId();

    [DllImport("wtsapi32.dll", SetLastError = true)]
    private static extern bool WTSQueryUserToken(uint sessionId, out IntPtr tokenHandle);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool DuplicateTokenEx(IntPtr existingToken, uint desiredAccess, IntPtr tokenAttributes,
        int impersonationLevel, int tokenType, out IntPtr newToken);

    [DllImport("userenv.dll", SetLastError = true)]
    private static extern bool CreateEnvironmentBlock(out IntPtr environment, IntPtr token, bool inherit);

    [DllImport("userenv.dll", SetLastError = true)]
    private static extern bool DestroyEnvironmentBlock(IntPtr environment);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool CreateProcessAsUser(
        IntPtr token, string? applicationName, string? commandLine,
        IntPtr processAttributes, IntPtr threadAttributes, bool inheritHandles,
        uint creationFlags, IntPtr environment, string? currentDirectory,
        ref STARTUPINFO startupInfo, out PROCESS_INFORMATION processInformation);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr handle);

    [DllImport("user32.dll")]
    private static extern bool EnumDesktopWindows(IntPtr desktop, EnumWindowsProc callback, IntPtr lParam);

    private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct STARTUPINFO
    {
        public int cb;
        public string? lpReserved;
        public string? lpDesktop;
        public string? lpTitle;
        public int dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute, dwFlags;
        public short wShowWindow, cbReserved2;
        public IntPtr lpReserved2, hStdInput, hStdOutput, hStdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct PROCESS_INFORMATION
    {
        public IntPtr hProcess, hThread;
        public int dwProcessId, dwThreadId;
    }

    private const uint TokenAllAccess = 0xF01FF;
    private const int SecurityImpersonation = 2;
    private const int TokenPrimary = 1;
    private const uint CreateUnicodeEnvironment = 0x00000400;
    private const uint CreateNoWindow = 0x08000000;
    private const uint CreateNewProcessGroup = 0x00000200;

    public static bool IsServiceProcess()
    {
        try { return Process.GetCurrentProcess().SessionId == 0; } catch { return false; }
    }

    public static bool Launch(string exePath, string arguments = "")
    {
        if (!File.Exists(exePath))
        {
            SlLog.Write(SlConstants.GuardLogPath, "SessionLauncher: file not found: " + exePath);
            return false;
        }
        if (!IsServiceProcess())
        {
            // Already inside a user session (session agent / control app).
            try
            {
                Process.Start(new ProcessStartInfo(exePath, arguments) { UseShellExecute = false });
                return true;
            }
            catch (Exception ex)
            {
                SlLog.Write(SlConstants.GuardLogPath, "Launch direct failed: " + ex.Message);
                return false;
            }
        }

        var sessionId = WTSGetActiveConsoleSessionId();
        if (sessionId == 0xFFFFFFFF) return false;
        if (!WTSQueryUserToken(sessionId, out var userToken)) return false;
        IntPtr primaryToken = IntPtr.Zero;
        IntPtr env = IntPtr.Zero;
        try
        {
            if (!DuplicateTokenEx(userToken, TokenAllAccess, IntPtr.Zero, SecurityImpersonation, TokenPrimary, out primaryToken))
                return false;
            CreateEnvironmentBlock(out env, primaryToken, false);
            var si = new STARTUPINFO { cb = Marshal.SizeOf<STARTUPINFO>(), lpDesktop = @"winsta0\default" };
            var cmd = $"\"{exePath}\" {arguments}".Trim();
            var ok = CreateProcessAsUser(primaryToken, exePath, cmd, IntPtr.Zero, IntPtr.Zero, false,
                CreateNoWindow | CreateNewProcessGroup | CreateUnicodeEnvironment, env, null, ref si, out var pi);
            if (ok)
            {
                CloseHandle(pi.hProcess);
                CloseHandle(pi.hThread);
                SlLog.Write(SlConstants.GuardLogPath, $"Launched in session {sessionId}: {Path.GetFileName(exePath)}");
                return true;
            }
            SlLog.Write(SlConstants.GuardLogPath, "CreateProcessAsUser failed: " + Marshal.GetLastWin32Error());
            return false;
        }
        catch (Exception ex)
        {
            SlLog.Write(SlConstants.GuardLogPath, "SessionLauncher error: " + ex.Message);
            return false;
        }
        finally
        {
            if (env != IntPtr.Zero) DestroyEnvironmentBlock(env);
            if (primaryToken != IntPtr.Zero) CloseHandle(primaryToken);
            CloseHandle(userToken);
        }
    }

    public static bool IsInteractiveProcessRunning(string processNameWithoutExe)
    {
        try
        {
            foreach (var p in Process.GetProcessesByName(processNameWithoutExe))
            {
                try
                {
                    if (p.SessionId != 0) return true;
                }
                catch { if (p.Id != Environment.ProcessId) return true; }
            }
        }
        catch { }
        return false;
    }
}
