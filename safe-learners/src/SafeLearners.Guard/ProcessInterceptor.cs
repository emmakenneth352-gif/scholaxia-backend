using System.Management;
using SafeLearners.Core;

namespace SafeLearners.Guard;

/// <summary>
/// Real-time WMI process-start interceptor. Win32_ProcessStartTrace fires as
/// soon as a process is created, so blocked consoles/apps are terminated
/// within milliseconds instead of waiting for the next poll.
/// </summary>
public sealed class ProcessInterceptor : IDisposable
{
    private readonly Action _onProcessStarted;
    private ManagementEventWatcher? _watcher;

    public ProcessInterceptor(Action onProcessStarted)
    {
        _onProcessStarted = onProcessStarted;
    }

    public bool Start()
    {
        try
        {
            var query = new WqlEventQuery("SELECT * FROM Win32_ProcessStartTrace");
            _watcher = new ManagementEventWatcher(query);
            _watcher.EventArrived += (_, _) =>
            {
                try { _onProcessStarted(); } catch { }
            };
            _watcher.Start();
            SlLog.Write(SlConstants.GuardLogPath, "WMI process-start interceptor active");
            return true;
        }
        catch (Exception ex)
        {
            SlLog.Write(SlConstants.GuardLogPath, "WMI process-start interceptor unavailable: " + ex.Message);
            return false;
        }
    }

    public void Dispose()
    {
        try { _watcher?.Stop(); } catch { }
        try { _watcher?.Dispose(); } catch { }
        _watcher = null;
    }
}
