using System.Runtime.InteropServices;
using SafeLearners.Core;

namespace SafeLearners.Guard;

/// <summary>Dependency-free Windows service host (advapi32 service control manager).</summary>
public static class NativeServiceHost
{
    private const int ServiceWin32OwnProcess = 0x10;
    private const int ServiceStartPending = 2;
    private const int ServiceStopPending = 3;
    private const int ServiceRunning = 4;
    private const int ServiceStopped = 1;
    private const int ServiceAcceptStop = 0x1;
    private const int ServiceAcceptShutdown = 0x4;
    private const int ServiceControlStop = 1;
    private const int ServiceControlShutdown = 5;
    private const int ServiceControlInterrogate = 4;
    private const int NoError = 0;

    [StructLayout(LayoutKind.Sequential)]
    private struct ServiceStatus
    {
        public int dwServiceType;
        public int dwCurrentState;
        public int dwControlsAccepted;
        public int dwWin32ExitCode;
        public int dwServiceSpecificExitCode;
        public int dwCheckPoint;
        public int dwWaitHint;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct ServiceTableEntry
    {
        public string? lpServiceName;
        public IntPtr lpServiceProc;
    }

    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    private delegate void ServiceMainDelegate(int argc, IntPtr argv);

    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    private delegate int HandlerExDelegate(int control, int eventType, IntPtr eventData, IntPtr context);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool StartServiceCtrlDispatcher(IntPtr lpServiceTable);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr RegisterServiceCtrlHandlerEx(string lpServiceName, HandlerExDelegate handlerProc, IntPtr context);

    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool SetServiceStatus(IntPtr serviceStatusHandle, ref ServiceStatus status);

    private static ServiceMainDelegate? _serviceMain;
    private static HandlerExDelegate? _handler;
    private static IntPtr _statusHandle = IntPtr.Zero;
    private static GuardEngine? _engine;
    private static CancellationTokenSource? _stopCts;

    public static void RunService()
    {
        _serviceMain = ServiceMain;
        _handler = HandlerEx;
        var namePtr = Marshal.StringToHGlobalUni(SlConstants.GuardServiceName);
        var entryPtr = Marshal.StringToHGlobalAnsi(""); // unused ANSI field padding
        var table = Marshal.AllocHGlobal(Marshal.SizeOf<ServiceTableEntry>() * 2);
        try
        {
            // SERVICE_TABLE_ENTRY is { LPWSTR, LPSERVICE_MAIN_FUNCTIONW } and
            // the struct is 2 pointers followed by a null terminator entry.
            Marshal.WriteIntPtr(table, 0, namePtr);
            Marshal.WriteIntPtr(table, IntPtr.Size, Marshal.GetFunctionPointerForDelegate(_serviceMain));
            Marshal.WriteIntPtr(table, IntPtr.Size * 2, IntPtr.Zero);
            Marshal.WriteIntPtr(table, IntPtr.Size * 3, IntPtr.Zero);
            if (!StartServiceCtrlDispatcher(table))
            {
                SlLog.Write(SlConstants.GuardLogPath,
                    "StartServiceCtrlDispatcher failed: " + Marshal.GetLastWin32Error());
            }
        }
        finally
        {
            Marshal.FreeHGlobal(namePtr);
            Marshal.FreeHGlobal(entryPtr);
            Marshal.FreeHGlobal(table);
            GC.KeepAlive(_serviceMain);
            GC.KeepAlive(_handler);
        }
    }

    private static void SetState(int state, int accepted = 0)
    {
        if (_statusHandle == IntPtr.Zero) return;
        var status = new ServiceStatus
        {
            dwServiceType = ServiceWin32OwnProcess,
            dwCurrentState = state,
            dwControlsAccepted = accepted,
            dwWin32ExitCode = 0,
            dwWaitHint = 3000,
        };
        SetServiceStatus(_statusHandle, ref status);
    }

    private static void ServiceMain(int argc, IntPtr argv)
    {
        _statusHandle = RegisterServiceCtrlHandlerEx(SlConstants.GuardServiceName, _handler!, IntPtr.Zero);
        if (_statusHandle == IntPtr.Zero)
        {
            SlLog.Write(SlConstants.GuardLogPath, "RegisterServiceCtrlHandlerEx failed");
            return;
        }
        try
        {
            SetState(ServiceStartPending);
            _stopCts = new CancellationTokenSource();
            _engine = new GuardEngine();
            SetState(ServiceRunning, ServiceAcceptStop | ServiceAcceptShutdown);
            SlLog.Write(SlConstants.GuardLogPath, "Guard service started");
            _engine.Run(_stopCts.Token); // blocks until LocalSystem stop
        }
        catch (Exception ex)
        {
            SlLog.Write(SlConstants.GuardLogPath, "Service crash: " + ex);
        }
        finally
        {
            try { _engine?.Dispose(); } catch { }
            SetState(ServiceStopped);
            SlLog.Write(SlConstants.GuardLogPath, "Guard service stopped");
        }
    }

    private static int HandlerEx(int control, int eventType, IntPtr eventData, IntPtr context)
    {
        switch (control)
        {
            case ServiceControlStop:
            case ServiceControlShutdown:
                SetState(ServiceStopPending);
                try { _engine?.RequestStop(); } catch { }
                try { _stopCts?.Cancel(); } catch { }
                return NoError;
            case ServiceControlInterrogate:
                SetState(ServiceRunning, ServiceAcceptStop | ServiceAcceptShutdown);
                return NoError;
            default:
                return NoError;
        }
    }
}
