using System.Diagnostics;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using SafeLearners.Core;

namespace SafeLearners.Guard;

/// <summary>
/// Per-user interactive agent started by the guard service ONLY while ACTIVE.
/// Installs the low-level keyboard hook, shows the slim Safe Learners Study
/// Bar, keeps Ctrl+Shift+Alt+U working for the Admin Offline Unlock modal,
/// and exits as soon as the device is deactivated.
/// </summary>
public static class SessionAgent
{
    private static Mutex? _mutex;

    public static int Run()
    {
        bool created;
        _mutex = new Mutex(true, @"Local\SafeLearnersSessionAgent", out created);
        if (!created) return 0;
        Application.SetHighDpiMode(HighDpiMode.SystemAware);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new SessionContext());
        return 0;
    }

    public static int RunUnlockOnly()
    {
        var response = GuardPipeClient.TrySend(new PipeRequest { Cmd = PipeCommands.GetState });
        UnlockForm.ShowDialog(response?.State?.DeviceId ?? "", false);
        return 0;
    }
}

internal sealed class SessionContext : ApplicationContext
{
    [DllImport("user32.dll", SetLastError = true)]
    private static extern IntPtr SetWindowsHookEx(int idHook, LowLevelKeyboardProc lpfn, IntPtr hMod, uint dwThreadId);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool UnhookWindowsHookEx(IntPtr hhk);

    [DllImport("user32.dll")]
    private static extern IntPtr CallNextHookEx(IntPtr hhk, int nCode, IntPtr wParam, IntPtr lParam);

    [DllImport("user32.dll")]
    private static extern short GetAsyncKeyState(int vKey);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    private static extern IntPtr GetModuleHandle(string? lpModuleName);

    [DllImport("user32.dll")]
    private static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    private static extern bool SetForegroundWindow(IntPtr hWnd);

    private delegate IntPtr LowLevelKeyboardProc(int nCode, IntPtr wParam, IntPtr lParam);

    [StructLayout(LayoutKind.Sequential)]
    private struct KbdLlHookStruct
    {
        public uint vkCode;
        public uint scanCode;
        public uint flags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    private const int WhKeyboardLl = 13;
    private const int WmKeyDown = 0x0100;
    private const int WmSysKeyDown = 0x0104;

    private readonly Form _hidden;
    private readonly System.Windows.Forms.Timer _stateTimer;
    private readonly System.Windows.Forms.Timer _uiTimer;
    private readonly LowLevelKeyboardProc _hookProc;
    private IntPtr _hook = IntPtr.Zero;
    private GuardState? _state;
    private bool _locked;
    private int _pipeFailures;
    private bool _unlockOpen;
    private StudyBarForm? _bar;

    public SessionContext()
    {
        _hidden = new Form
        {
            ShowInTaskbar = false,
            FormBorderStyle = FormBorderStyle.None,
            StartPosition = FormStartPosition.Manual,
            Location = new Point(-32000, -32000),
            Size = new Size(1, 1),
            Opacity = 0,
            Text = "Safe Learners Session Agent",
        };
        _hidden.Show();

        _hookProc = HookCallback;
        _hook = SetWindowsHookEx(WhKeyboardLl, _hookProc, GetModuleHandle(null), 0);
        if (_hook == IntPtr.Zero)
            SlLog.Write(SlConstants.GuardLogPath, "Keyboard hook install failed: " + Marshal.GetLastWin32Error());

        _stateTimer = new System.Windows.Forms.Timer { Interval = 1000 };
        _stateTimer.Tick += async (_, _) => await PollStateAsync();
        _stateTimer.Start();

        _uiTimer = new System.Windows.Forms.Timer { Interval = 1500 };
        _uiTimer.Tick += (_, _) => RefreshUi();
        _uiTimer.Start();

        _ = PollStateAsync();
    }

    private async Task PollStateAsync()
    {
        var response = await Task.Run(() => GuardPipeClient.TrySend(new PipeRequest { Cmd = PipeCommands.GetState }, 800));
        if (response == null || !response.Ok)
        {
            _pipeFailures++;
            if (_pipeFailures >= 8)
            {
                // Guard service is gone (deactivated/uninstalled): release controls.
                Shutdown();
            }
            return;
        }
        _pipeFailures = 0;
        _state = response.State;
        _locked = _state != null && _state.IsLocked;
        if (!_locked)
        {
            Shutdown();
            return;
        }
        EnsureBar();
        RefreshUi();
    }

    private void EnsureBar()
    {
        if (_state == null) return;
        if (_bar == null || _bar.IsDisposed)
        {
            _bar = new StudyBarForm(_state, OnSiteClicked, OnBuyPlanClicked, OpenControlApp, OnBrowserClicked);
            _bar.Show();
        }
    }

    private void RefreshUi()
    {
        if (_state == null || _bar == null || _bar.IsDisposed) return;
        _bar.UpdateState(_state);
    }

    private void OnBrowserClicked()
    {
        var allowed = _state?.AllowedSites ?? new List<string>();
        OnSiteClicked(allowed.Count > 0 ? allowed[0] : SlConstants.StudyHomeUrl);
    }

    private void OnSiteClicked(string domain)
    {
        var profile = Hardware.GetProfile();
        if (string.IsNullOrEmpty(profile.ChromePath)) return;
        var url = domain.StartsWith("http", StringComparison.OrdinalIgnoreCase) ||
                  domain.StartsWith("file:", StringComparison.OrdinalIgnoreCase)
            ? domain
            : "https://" + domain;
        try
        {
            var args = WindowsPolicies.ManagedChromeArguments(url);
            Process.Start(new ProcessStartInfo(profile.ChromePath, args) { UseShellExecute = false });
        }
        catch (Exception ex)
        {
            SlLog.Write(SlConstants.GuardLogPath, "Study bar open site failed: " + ex.Message);
        }
    }

    private void OnBuyPlanClicked()
    {
        try
        {
            if (File.Exists(SlConstants.ControlAppPath))
                Process.Start(new ProcessStartInfo(SlConstants.ControlAppPath, "--buy") { UseShellExecute = false });
        }
        catch { }
    }

    private void OpenControlApp()
    {
        try
        {
            foreach (var proc in Process.GetProcessesByName("SafeLearners"))
            {
                try
                {
                    if (proc.MainWindowHandle != IntPtr.Zero)
                    {
                        ShowWindowAsync(proc.MainWindowHandle, 9); // SW_RESTORE
                        SetForegroundWindow(proc.MainWindowHandle);
                        return;
                    }
                }
                finally { proc.Dispose(); }
            }
        }
        catch { }
        try
        {
            if (File.Exists(SlConstants.ControlAppPath))
                Process.Start(new ProcessStartInfo(SlConstants.ControlAppPath) { UseShellExecute = false });
        }
        catch { }
    }

    private void OpenUnlockDialog()
    {
        if (_unlockOpen) return;
        _unlockOpen = true;
        try
        {
            var deviceId = _state?.DeviceId ?? "";
            var ok = UnlockForm.ShowDialog(deviceId, fromSessionAgent: false);
            if (ok)
            {
                _ = PollStateAsync();
            }
        }
        finally
        {
            _unlockOpen = false;
        }
    }

    private static bool IsDown(int vk) => (GetAsyncKeyState(vk) & 0x8000) != 0;

    private IntPtr HookCallback(int nCode, IntPtr wParam, IntPtr lParam)
    {
        if (nCode < 0 || !_locked) return CallNextHookEx(_hook, nCode, wParam, lParam);
        var msg = wParam.ToInt32();
        if (msg != WmKeyDown && msg != WmSysKeyDown) return CallNextHookEx(_hook, nCode, wParam, lParam);

        var info = Marshal.PtrToStructure<KbdLlHookStruct>(lParam);
        var vk = (int)info.vkCode;
        var ctrl = IsDown(0x11) || IsDown(0xA2) || IsDown(0xA3);
        var shift = IsDown(0x10) || IsDown(0xA0) || IsDown(0xA1);
        var alt = IsDown(0x12) || IsDown(0xA4) || IsDown(0xA5);

        // Mandatory admin unlock hotkey must NEVER be blocked. The guard's
        // session agent opens the modal itself and swallows the key so the
        // control app does not open a second dialog.
        if (ctrl && shift && alt && vk == 0x55) // Ctrl+Shift+Alt+U
        {
            try { _hidden.BeginInvoke(new Action(OpenUnlockDialog)); }
            catch { }
            return (IntPtr)1;
        }

        // Background engine: Windows key, Start menu, Alt+Tab, Win+E
        // (File Explorer), Ctrl+Esc, Win+X, Win+L and normal navigation stay available.
        // Only bypass tools (Task Manager, Run dialog, Chrome DevTools) are blocked.
        var block = false;
        if (ctrl && shift && vk == 0x1B) block = true; // Ctrl+Shift+Esc (Task Manager)
        if (ctrl && shift && vk == 0x49) block = true; // Ctrl+Shift+I (DevTools)
        var winDown = IsDown(0x5B) || IsDown(0x5C);
        if (winDown && vk is 0x52 or 0x4C) block = true; // Win+R, Win+L

        if (block)
        {
            return (IntPtr)1; // swallow the key
        }
        return CallNextHookEx(_hook, nCode, wParam, lParam);
    }

    private void Shutdown()
    {
        try { _stateTimer.Stop(); } catch { }
        try { _uiTimer.Stop(); } catch { }
        if (_hook != IntPtr.Zero)
        {
            try { UnhookWindowsHookEx(_hook); } catch { }
            _hook = IntPtr.Zero;
        }
        try { _bar?.Close(); } catch { }
        try { _hidden.Close(); } catch { }
        try { ExitThread(); } catch { }
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing && _hook != IntPtr.Zero)
        {
            try { UnhookWindowsHookEx(_hook); } catch { }
            _hook = IntPtr.Zero;
        }
        base.Dispose(disposing);
    }
}

/// <summary>Slim top Safe Learners Study Bar: site switcher, monitoring badge, Buy Plan.</summary>
internal sealed class StudyBarForm : Form
{
    private readonly FlowLayoutPanel _sitePanel;
    private readonly Label _badge;
    private readonly Label _title;
    private readonly Button _buy;
    private readonly Button _openApp;
    private readonly Button _browser;
    private readonly Button _shutdown;
    private readonly Button _restart;
    private GuardState _state;
    private string _siteSignature = "";

    private static readonly Color Forest = Color.FromArgb(11, 61, 46);
    private static readonly Color Mint = Color.FromArgb(143, 227, 176);
    private static readonly Color White = Color.White;

    public StudyBarForm(GuardState state, Action<string> onSite, Action onBuy, Action onOpenApp, Action onBrowser)
    {
        _state = state;
        FormBorderStyle = FormBorderStyle.None;
        TopMost = true;
        ShowInTaskbar = false;
        StartPosition = FormStartPosition.Manual;
        Height = 40;
        BackColor = Forest;
        ForeColor = White;
        Font = new Font("Segoe UI", 9f, FontStyle.Regular);

        var screen = Screen.PrimaryScreen?.WorkingArea ?? new Rectangle(0, 0, 1920, 1080);
        Location = new Point(screen.Left, screen.Top);
        Width = screen.Width;

        _openApp = new Button
        {
            Text = "Safe Learners",
            Width = 108,
            Height = 28,
            Top = 6,
            Left = 8,
            BackColor = Mint,
            ForeColor = Color.FromArgb(6, 38, 28),
            FlatStyle = FlatStyle.Flat,
            Font = new Font("Segoe UI", 9f, FontStyle.Bold),
        };
        _openApp.FlatAppearance.BorderSize = 0;
        _openApp.Click += (_, _) => onOpenApp();
        Controls.Add(_openApp);

        _browser = new Button
        {
            Text = "Browser",
            Width = 84,
            Height = 28,
            Top = 6,
            Left = 122,
            BackColor = Color.FromArgb(20, 83, 65),
            ForeColor = White,
            FlatStyle = FlatStyle.Flat,
            Font = new Font("Segoe UI", 9f, FontStyle.Bold),
        };
        _browser.FlatAppearance.BorderColor = Color.FromArgb(50, 120, 95);
        _browser.Click += (_, _) => onBrowser();
        Controls.Add(_browser);

        _title = new Label
        {
            Text = "Study Mode",
            AutoSize = false,
            Width = 96,
            Height = 40,
            TextAlign = ContentAlignment.MiddleLeft,
            Padding = new Padding(4, 0, 0, 0),
            ForeColor = Mint,
            Font = new Font("Segoe UI", 9.5f, FontStyle.Bold),
            Location = new Point(212, 0),
        };
        Controls.Add(_title);

        _sitePanel = new FlowLayoutPanel
        {
            Location = new Point(310, 4),
            Height = 32,
            Width = Math.Max(120, Width - 310 - 606),
            WrapContents = false,
            AutoScroll = true,
            BackColor = Forest,
        };
        Controls.Add(_sitePanel);

        _badge = new Label
        {
            AutoSize = false,
            Width = 300,
            Height = 40,
            TextAlign = ContentAlignment.MiddleRight,
            ForeColor = Color.FromArgb(255, 210, 150),
            Font = new Font("Segoe UI", 8.5f, FontStyle.Bold),
            Text = "",
            AutoEllipsis = true,
            Anchor = AnchorStyles.Top | AnchorStyles.Right,
        };
        _badge.Location = new Point(Width - 300 - 302, 0);
        Controls.Add(_badge);

        _shutdown = new Button
        {
            Text = "Shut Down",
            Width = 80,
            Height = 28,
            Top = 6,
            Left = Width - 300 - 94,
            Anchor = AnchorStyles.Top | AnchorStyles.Right,
            BackColor = Color.FromArgb(20, 83, 65),
            ForeColor = White,
            FlatStyle = FlatStyle.Flat,
            Font = new Font("Segoe UI", 8.5f, FontStyle.Bold),
        };
        _shutdown.FlatAppearance.BorderColor = Color.FromArgb(50, 120, 95);
        _shutdown.Click += (_, _) => RequestPower("shutdown");
        Controls.Add(_shutdown);

        _restart = new Button
        {
            Text = "Restart",
            Width = 70,
            Height = 28,
            Top = 6,
            Left = Width - 300 - 16,
            Anchor = AnchorStyles.Top | AnchorStyles.Right,
            BackColor = Color.FromArgb(20, 83, 65),
            ForeColor = White,
            FlatStyle = FlatStyle.Flat,
            Font = new Font("Segoe UI", 8.5f, FontStyle.Bold),
        };
        _restart.FlatAppearance.BorderColor = Color.FromArgb(50, 120, 95);
        _restart.Click += (_, _) => RequestPower("restart");
        Controls.Add(_restart);

        _buy = new Button
        {
            Text = "Buy Plan",
            Width = 122,
            Height = 28,
            Top = 6,
            Left = Width - 130,
            Anchor = AnchorStyles.Top | AnchorStyles.Right,
            BackColor = Mint,
            ForeColor = Color.FromArgb(6, 38, 28),
            FlatStyle = FlatStyle.Flat,
            Font = new Font("Segoe UI", 9f, FontStyle.Bold),
        };
        _buy.FlatAppearance.BorderSize = 0;
        _buy.Click += (_, _) => onBuy();
        Controls.Add(_buy);

        SiteSelected += onSite;
        BuyRequested += onBuy;
        UpdateState(state);
    }

    private void RequestPower(string action)
    {
        var label = action == "restart" ? "restart" : "shut down";
        var answer = MessageBox.Show(
            "Do you want to " + label + " this computer now?\n\nSave your work first. Windows will close safely.",
            "Safe Learners", MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2);
        if (answer != DialogResult.Yes) return;
        var resp = GuardPipeClient.Send(new PipeRequest { Cmd = PipeCommands.Power, Action = action }, 1500);
        if (!resp.Ok)
            MessageBox.Show(resp.Error ?? "Could not start power action.", "Safe Learners",
                MessageBoxButtons.OK, MessageBoxIcon.Warning);
    }

    public void UpdateState(GuardState state)
    {
        _state = state;
        var screen = Screen.PrimaryScreen?.WorkingArea ?? new Rectangle(0, 0, 1920, 1080);
        if (Width != screen.Width)
        {
            Width = screen.Width;
            _sitePanel.Width = Math.Max(120, Width - 310 - 606);
            _badge.Left = Width - 300 - 302;
            _shutdown.Left = Width - 300 - 94;
            _restart.Left = Width - 300 - 16;
            _buy.Left = Width - 130;
        }
        var sites = state.AllowedSites ?? new List<string>();
        // Live protection badge + guard-owned study timer.
        var timer = "";
        var mode = (state.TimerMode ?? "none").ToLowerInvariant();
        if (mode == "countdown") timer = "  |  Time left " + FormatClock(state.TimerRemainingSeconds);
        else if (mode == "elapsed") timer = "  |  Study time " + FormatClock(state.TimerElapsedSeconds);
        _badge.Text = (state.IsMonitored ? "● Monitored  ·  " : "") + "Protected • Restrictions Active" + timer;
        _badge.ForeColor = state.IsMonitored ? Color.FromArgb(255, 196, 170) : Mint;

        var signature = string.Join("|", sites);
        if (signature == _siteSignature) return;
        _siteSignature = signature;
        _sitePanel.Controls.Clear();
        if (sites.Count == 0)
        {
            var waiting = new Label
            {
                Text = "Waiting for Admin Approved Sites",
                AutoSize = true,
                ForeColor = Color.FromArgb(205, 233, 218),
                Padding = new Padding(6, 6, 0, 0),
            };
            _sitePanel.Controls.Add(waiting);
            return;
        }
        foreach (var site in sites)
        {
            var domain = site;
            var btn = new Button
            {
                Text = domain.Length > 22 ? domain[..22] + "…" : domain,
                AutoSize = true,
                Height = 26,
                Margin = new Padding(4, 2, 4, 2),
                BackColor = Color.FromArgb(20, 83, 65),
                ForeColor = White,
                FlatStyle = FlatStyle.Flat,
                Font = new Font("Segoe UI", 8.5f),
            };
            btn.FlatAppearance.BorderColor = Color.FromArgb(50, 120, 95);
            btn.Tag = domain;
            btn.Click += (_, _) => OnSiteButtonClicked(btn);
            _sitePanel.Controls.Add(btn);
        }
    }

    private static string FormatClock(long seconds)
    {
        if (seconds < 0) seconds = 0;
        var ts = TimeSpan.FromSeconds(seconds);
        return ts.TotalHours >= 1 ? $"{(int)ts.TotalHours:00}:{ts.Minutes:00}:{ts.Seconds:00}" : $"{ts.Minutes:00}:{ts.Seconds:00}";
    }

    public event Action<string>? SiteSelected;
    public event Action? BuyRequested;

    private void OnSiteButtonClicked(Button btn)
    {
        if (btn.Tag is string domain)
        {
            SiteSelected?.Invoke(domain);
        }
    }
}
