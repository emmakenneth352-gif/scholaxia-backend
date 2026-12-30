using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Windows.Forms;
using SafeLearners.Core;

namespace SafeLearners.ControlApp;

/// <summary>
/// SafeLearners.exe — desktop control app. It is an ordinary resizable,
/// closable window until the guard accepts a signed ACTIVE snapshot. While
/// ACTIVE it hides/disables Sign Out and refuses to close.
/// </summary>
public sealed partial class MainForm : Form
{
    private const int HotkeyId = 0x534C;
    private const int WmHotkey = 0x0312;
    private const uint ModAlt = 0x1, ModCtrl = 0x2, ModShift = 0x4, ModNoRepeat = 0x4000;

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool RegisterHotKey(IntPtr hWnd, int id, uint fsModifiers, uint vk);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool UnregisterHotKey(IntPtr hWnd, int id);

    private readonly SlApiClient _api;
    private readonly HardwareProfile _hw;
    private readonly bool _openBuyOnLogin;
    private string _sessionPath = "";

    // State
    private bool _loggedIn;
    private bool _locked;
    private bool _hasPreLock;
    private FormBorderStyle _preLockBorder = FormBorderStyle.Sizable;
    private FormWindowState _preLockState = FormWindowState.Normal;
    private Rectangle _preLockBounds;
    private bool _previewMode;
    private bool _allowClose;
    private bool _hotkeyRegistered;
    private bool _deviceExists;
    private bool _heartbeatBusy;
    private bool _buyOpen;
    private bool _initialising;
    private GuardState? _guardState;
    private StateSnapshot? _snapshot;
    private DeviceInfo? _device;
    private string _pendingAckOpenUrlId = "";
    private string _pendingAckPowerCommandId = "";
    private string _reportedLocalUnlock = "";
    private string? _pendingPaymentReference;
    private bool _verifyBusy;
    private int _verifyTicks;
    private Process? _paymentBrowser;

    private readonly System.Windows.Forms.Timer _heartbeatTimer = new() { Interval = SlConstants.HeartbeatMs };
    private readonly System.Windows.Forms.Timer _guardWatchTimer = new() { Interval = 1500 };
    private readonly System.Windows.Forms.Timer _monitorTimer = new() { Interval = 2000 };
    private readonly System.Windows.Forms.Timer _paymentTimer = new() { Interval = 5000 };
    private int _monitorBusy;
    private NotifyIcon? _tray;
    private long _blockedMediaOffset;
    private bool _trayHintShown;

    public MainForm(bool openBuyOnLogin)
    {
        _openBuyOnLogin = openBuyOnLogin;
        var apiUrl = SlApiClient.ResolveApiBaseUrl();
        _hw = Hardware.GetProfile();
        _api = new SlApiClient(apiUrl, _hw.DeviceUid);

        Text = "Safe Learners";
        StartPosition = FormStartPosition.CenterScreen;
        MinimumSize = new Size(1060, 720);
        ClientSize = new Size(1260, 800);
        BackColor = Color.White;
        ForeColor = UiTheme.Ink;
        Font = UiTheme.F(9.5f);
        FormBorderStyle = FormBorderStyle.Sizable;
        MaximizeBox = true;
        MinimizeBox = true;
        ControlBox = true;
        DoubleBuffered = true;

        try
        {
            Directory.CreateDirectory(Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "SafeLearners"));
        }
        catch { }
        _sessionPath = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "SafeLearners", "session.vault");

        BuildAuthView();
        BuildMainShell();
        BuildTrayIcon();

        _heartbeatTimer.Tick += async (_, _) => await HeartbeatTickAsync();
        _guardWatchTimer.Tick += async (_, _) => await PollGuardStateAsync();
        _monitorTimer.Tick += async (_, _) => await MonitorTickAsync();
        _paymentTimer.Tick += async (_, _) => await PaymentTickAsync();

        _heartbeatTimer.Start();
        _guardWatchTimer.Start();

        Load += async (_, _) => await InitAsync();
        Resize += (_, _) =>
        {
            LayoutAuth();
            LayoutMainShell();
            LayoutToast();
        };
        FormClosing += OnFormClosing;
    }

    // ------------------------------------------------------------- tray icon

    private void BuildTrayIcon()
    {
        try
        {
            _tray = new NotifyIcon
            {
                Icon = SystemIcons.Shield,
                Visible = true,
                Text = "Safe Learners",
            };
            var menu = new ContextMenuStrip();
            menu.Items.Add("Open Safe Learners", null, (_, _) => RestoreFromTray());
            menu.Items.Add("Buy Plan", null, (_, _) => { RestoreFromTray(); ShowView("subscription"); });
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("Hide to tray", null, (_, _) => HideToTray());
            _tray.ContextMenuStrip = menu;
            _tray.DoubleClick += (_, _) => RestoreFromTray();
        }
        catch { }
    }

    private void HideToTray()
    {
        try
        {
            Hide();
            ShowInTaskbar = false;
            if (_tray != null) _tray.Visible = true;
        }
        catch { }
    }

    private void RestoreFromTray()
    {
        try
        {
            ShowInTaskbar = true;
            Show();
            if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
            Activate();
        }
        catch { }
    }

    private void UpdateTrayState()
    {
        if (_tray == null) return;
        try
        {
            var locked = _guardState?.IsLocked == true;
            var timer = locked ? TimerText(_guardState) : "";
            var text = locked
                ? "Safe Learners - Protected, Restrictions Active" + (timer.Length > 0 ? " | " + timer : "")
                : "Safe Learners";
            _tray.Text = text.Length > 63 ? text[..63] : text;
            if (locked) _tray.ShowBalloonTip(1500, "Safe Learners", "Protected • Restrictions Active", ToolTipIcon.Info);
        }
        catch { }
    }

    private static string FormatClock(long seconds)
    {
        if (seconds < 0) seconds = 0;
        var ts = TimeSpan.FromSeconds(seconds);
        return ts.TotalHours >= 1 ? $"{(int)ts.TotalHours:00}:{ts.Minutes:00}:{ts.Seconds:00}" : $"{ts.Minutes:00}:{ts.Seconds:00}";
    }

    private static string TimerText(GuardState? s)
    {
        if (s == null) return "";
        var mode = (s.TimerMode ?? "none").ToLowerInvariant();
        if (mode == "countdown") return "Time left " + FormatClock(s.TimerRemainingSeconds);
        if (mode == "elapsed") return "Study time " + FormatClock(s.TimerElapsedSeconds);
        return "";
    }

    // ------------------------------------------------------------- startup

    private async Task InitAsync()
    {
        _initialising = true;
        try
        {
            await PollGuardStateAsync();
            UpdateLockUi();
            _authPanel.Visible = true;
            _mainPanel.Visible = false;
            RebuildAuth();

            // Restore saved session (if the guard relaunched the app while locked).
            if (LocalVault.TryLoadEncrypted<SessionRecord>(_sessionPath, out var saved) && saved != null
                && !string.IsNullOrEmpty(saved.AccessToken))
            {
                _api.SetTokens(saved.AccessToken, saved.RefreshToken ?? "",
                    new UserInfo { Id = saved.UserId ?? "", FullName = saved.FullName ?? "", Email = saved.Email ?? "", Role = saved.Role ?? "" });
                try
                {
                    await EnterMainAsync(retryStatus: true);
                    return;
                }
                catch
                {
                    _api.ClearSession();
                    LocalVault.TryDelete(_sessionPath);
                }
            }
        }
        catch (Exception ex)
        {
            SlLog.Write(SlConstants.ControlLogPath, "Init error: " + ex.Message);
        }
        finally
        {
            _initialising = false;
        }
    }

    private sealed class SessionRecord
    {
        public string? AccessToken { get; set; }
        public string? RefreshToken { get; set; }
        public string? UserId { get; set; }
        public string? FullName { get; set; }
        public string? Email { get; set; }
        public string? Role { get; set; }
    }

    private void SaveSession()
    {
        try
        {
            LocalVault.SaveEncrypted(_sessionPath, new SessionRecord
            {
                AccessToken = _api.AccessToken,
                RefreshToken = _api.RefreshToken,
                UserId = _api.User?.Id,
                FullName = _api.User?.FullName,
                Email = _api.User?.Email,
                Role = _api.User?.Role,
            });
        }
        catch { }
    }

    private void ClearSession()
    {
        _api.ClearSession();
        try { if (File.Exists(_sessionPath)) File.Delete(_sessionPath); } catch { }
    }

    private static string RememberPath => Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "SafeLearners", "remember.txt");

    private void SaveRememberedEmail()
    {
        try
        {
            if (_rememberChk != null && _rememberChk.Checked && _loginEmail != null && _loginEmail.Text.Contains('@'))
                File.WriteAllText(RememberPath, _loginEmail.Text.Trim());
            else if (File.Exists(RememberPath))
                File.Delete(RememberPath);
        }
        catch { }
    }

    // --------------------------------------------------------------- auth ops

    private static string FriendlyError(Exception ex) =>
        ex is ApiException ? ex.Message : "Network error: " + ex.Message;

    private async Task RegisterAsync()
    {
        if (_authMessage == null) return;
        var name = _regName.Text.Trim();
        var email = _regEmail.Text.Trim();
        var password = _regPassword.Text;
        var role = (_regRole.SelectedItem?.ToString() ?? "Student").ToLowerInvariant();
        var consent = _regConsent.Checked;
        if (name.Length < 2 || !email.Contains('@') || password.Length < 8)
        {
            _authMessage.ForeColor = UiTheme.Coral;
            _authMessage.Text = "Enter your full name, a valid email, and a password of at least 8 characters.";
            return;
        }
        if (!consent)
        {
            _authMessage.ForeColor = UiTheme.Coral;
            _authMessage.Text = "Consent to monitored study sessions is required.";
            return;
        }
        try
        {
            _authMessage.ForeColor = UiTheme.Amber;
            _authMessage.Text = "Creating account and sending your verification code...";
            var resp = await _api.RegisterAsync(name, email, password, role, consent);
            _registerMode = false;
            _showOtp = true;
            RebuildAuth();
            if (_loginEmail != null) _loginEmail.Text = email;
            if (_otpBox != null) { _otpBox.Focus(); }
            _authMessage.ForeColor = UiTheme.Forest;
            _authMessage.Text = "Verification code sent to " + email + ". It expires in 10 minutes." +
                                (string.IsNullOrEmpty(resp.DevOtp) ? "" : "  [Dev code: " + resp.DevOtp + "]");
        }
        catch (Exception ex)
        {
            if (_authMessage != null)
            {
                _authMessage.ForeColor = UiTheme.Coral;
                _authMessage.Text = FriendlyError(ex);
            }
        }
    }

    private async Task VerifyOtpAsync()
    {
        if (_authMessage == null) return;
        var email = _loginEmail?.Text.Trim() ?? "";
        var otp = _otpBox?.Text.Trim() ?? "";
        if (!email.Contains('@') || otp.Length != 6)
        {
            _authMessage.ForeColor = UiTheme.Coral;
            _authMessage.Text = "Enter your email and the 6-digit verification code.";
            return;
        }
        try
        {
            await _api.VerifyOtpAsync(email, otp);
            _authMessage.ForeColor = UiTheme.Forest;
            _authMessage.Text = "Email verified. Enter your password and click Login.";
            if (_loginPassword != null) _loginPassword.Focus();
        }
        catch (Exception ex)
        {
            _authMessage.ForeColor = UiTheme.Coral;
            _authMessage.Text = FriendlyError(ex);
        }
    }

    private async Task ResendOtpAsync()
    {
        if (_authMessage == null) return;
        var email = _loginEmail?.Text.Trim() ?? "";
        if (!email.Contains('@'))
        {
            _authMessage.ForeColor = UiTheme.Coral;
            _authMessage.Text = "Enter your email first.";
            return;
        }
        try
        {
            var resp = await _api.ResendOtpAsync(email);
            _authMessage.ForeColor = UiTheme.Forest;
            _authMessage.Text = "A new code was sent to " + email + "." +
                                (string.IsNullOrEmpty(resp.DevOtp) ? "" : "  [Dev code: " + resp.DevOtp + "]");
        }
        catch (Exception ex)
        {
            _authMessage.ForeColor = UiTheme.Coral;
            _authMessage.Text = FriendlyError(ex);
        }
    }

    private async Task LoginAsync()
    {
        if (_authMessage == null) return;
        var email = _loginEmail?.Text.Trim() ?? "";
        var password = _loginPassword?.Text ?? "";
        if (!email.Contains('@') || password.Length == 0)
        {
            _authMessage.ForeColor = UiTheme.Coral;
            _authMessage.Text = "Enter your email and password.";
            return;
        }
        try
        {
            _authMessage.ForeColor = UiTheme.Amber;
            _authMessage.Text = "Signing in...";
            await _api.LoginAsync(email, password);
            SaveRememberedEmail();
            SaveSession();
            await EnterMainAsync(retryStatus: false);
        }
        catch (Exception ex)
        {
            if (_authMessage != null)
            {
                _authMessage.ForeColor = UiTheme.Coral;
                _authMessage.Text = FriendlyError(ex);
            }
        }
    }

    private async Task EnterMainAsync(bool retryStatus)
    {
        _loggedIn = true;
        _showOtp = false;
        _authPanel.Visible = false;
        _mainPanel.Visible = true;
        _mainPanel.BringToFront();
        LayoutMainShell();
        LayoutToast();
        AcceptButton = null;
        ShowView(_openBuyOnLogin ? "subscription" : "dashboard");
        RefreshAllUi();
        await RefreshPlansAsync();
        await PollGuardStateAsync();
        await CheckStatusAsync(allowNoDevice: true);
        RefreshAllUi();
    }

    private async Task CheckStatusAsync(bool allowNoDevice = true)
    {
        try
        {
            var resp = await _api.GetStatusAsync();
            await ApplyDeviceResponseAsync(resp, fromHeartbeat: false);
        }
        catch (ApiException ex) when (ex.StatusCode == 404 && allowNoDevice)
        {
            _deviceExists = false;
            _device = null;
            _snapshot = null;
            UpdateDeviceUi();
            UpdateLockUi();
        }
        catch (ApiException ex) when (ex.StatusCode == 401 || ex.StatusCode == 403)
        {
            HandleSessionExpired();
        }
        catch (Exception ex)
        {
            SlLog.Write(SlConstants.ControlLogPath, "Status error: " + ex.Message);
            SetBottomStatus("Could not reach the Safe Learners server. Retrying...", UiTheme.Amber);
        }
    }

    private void HandleSessionExpired()
    {
        _loggedIn = false;
        ClearSession();
        _showOtp = false;
        _registerMode = false;
        _authPanel.Visible = true;
        _mainPanel.Visible = false;
        RebuildAuth();
        if (_authMessage != null)
        {
            _authMessage.ForeColor = UiTheme.Amber;
            _authMessage.Text = "Your session expired. Sign in again.";
        }
    }

    private async Task LogoutAsync()
    {
        if (_locked)
        {
            SetBottomStatus("Sign out is locked while this computer is ACTIVE.", UiTheme.Coral);
            return;
        }
        try { await _api.LogoutAsync(); }
        catch (ApiException ex) when (ex.StatusCode == 409)
        {
            SetBottomStatus(ex.Message, UiTheme.Coral);
            await PollGuardStateAsync();
            UpdateLockUi();
            return;
        }
        catch
        {
            // Even if the server is offline, local sign-out is allowed when not ACTIVE.
        }
        _loggedIn = false;
        ClearSession();
        _deviceExists = false;
        _snapshot = null;
        _device = null;
        _monitorTimer.Stop();
        _authPanel.Visible = true;
        _mainPanel.Visible = false;
        _registerMode = false;
        _showOtp = false;
        ShowView("dashboard");
        RebuildAuth();
        SetBottomStatus("Signed out.", UiTheme.Mint);
    }

    // ---------------------------------------------------------- status apply

    private async Task ApplyDeviceResponseAsync(DeviceResponse resp, bool fromHeartbeat)
    {
        if (!SlSigning.TryReadSnapshot(resp.Snapshot, out var snap, out var error) || snap == null)
        {
            SlLog.Write(SlConstants.ControlLogPath, "Snapshot rejected: " + error);
            SetBottomStatus("Security check failed: " + error, UiTheme.Coral);
            return;
        }
        _snapshot = snap;
        _device = resp.Device;
        _deviceExists = true;
        _previewMode = snap.PreviewMode;
        _lastSync = DateTime.Now;
        _hasSynced = true;
        if (!string.IsNullOrEmpty(snap.OpenUrlId)) _pendingAckOpenUrlId = snap.OpenUrlId;
        if (!string.IsNullOrEmpty(snap.PowerCommandId)) _pendingAckPowerCommandId = snap.PowerCommandId;

        // Submit the signed snapshot to the guard service (authoritative verifier).
        var pipe = await Task.Run(() => GuardPipeClient.TrySend(new PipeRequest
        {
            Cmd = PipeCommands.Submit,
            Token = resp.Snapshot.Token,
        }, 1500));

        if (pipe != null && pipe.Ok && pipe.State != null)
        {
            _guardState = pipe.State;
        }
        else if (pipe == null)
        {
            // Service not reachable (dev/testing without the service installed).
            _guardState = new GuardState
            {
                Status = snap.Status,
                IsActivated = snap.IsActivated,
                IsMonitored = snap.IsMonitored,
                DeviceId = snap.DeviceId,
                DeviceUid = snap.DeviceUid,
                AllowedSites = snap.AllowedSites,
                PolicyVersion = snap.PolicyVersion,
                SubscriptionStatus = snap.Subscription?.Status ?? "TRIAL",
                SubscriptionPlan = snap.Subscription?.Plan?.Name,
                SubscriptionExpiresAt = snap.Subscription?.ExpiresAt,
                StudyHomeUrl = snap.StudyHomeUrl,
                SnapshotToken = resp.Snapshot.Token,
                IssuedAt = snap.IssuedAt,
                OpenUrl = snap.OpenUrl,
                OpenUrlId = snap.OpenUrlId,
            };
        }
        else if (!pipe.Ok)
        {
            // Keep the guard's authoritative state (e.g. replay after local unlock).
            SlLog.Write(SlConstants.ControlLogPath, "Guard rejected snapshot: " + pipe.Error);
            await PollGuardStateAsync();
        }

        UpdateDeviceUi();
        UpdateLockUi();
    }

    private void UpdateDeviceUi()
    {
        RefreshAllUi();
    }

    private static string PrettyDate(string? iso)
    {
        if (string.IsNullOrEmpty(iso)) return "—";
        return DateTimeOffset.TryParse(iso, out var dt) ? dt.LocalDateTime.ToString("dd MMM yyyy, HH:mm") : iso;
    }

    private void UpdateLockUi()
    {
        var locked = _guardState?.IsLocked == true;
        var wasLocked = _locked;
        _locked = locked;
        SetHotkey(locked);

        if (_signOutBtn != null)
        {
            _signOutBtn.Visible = !locked;
            _signOutBtn.Enabled = !locked;
        }
        if (_openBrowserBtn != null) _openBrowserBtn.Visible = locked;
        if (_minimizeBtn != null) _minimizeBtn.Visible = locked;
        if (_shutdownBtn != null) _shutdownBtn.Visible = locked;
        if (_restartBtn != null) _restartBtn.Visible = locked;

        if (locked && !wasLocked)
        {
            // ACTIVE (Flexible Managed Desktop): keep Safe Learners as a normal
            // resizable app. The desktop, documents and approved apps stay usable.
            if (!_hasPreLock)
            {
                _preLockBorder = FormBorderStyle;
                _preLockState = WindowState;
                _preLockBounds = Bounds;
                _hasPreLock = true;
            }
            try
            {
                TopMost = false;
                FormBorderStyle = FormBorderStyle.Sizable;
                ControlBox = true;
                MinimizeBox = true;
                MaximizeBox = true;
                if (WindowState == FormWindowState.Minimized)
                    WindowState = FormWindowState.Normal;
            }
            catch { }
        }
        else if (!locked && wasLocked)
        {
            // DEACTIVATED / offline unlock: restore the normal resizable window
            // with X, Minimize, Maximize and Sign Out.
            try
            {
                TopMost = false;
                WindowState = FormWindowState.Normal;
                FormBorderStyle = FormBorderStyle.Sizable;
                ControlBox = true;
                MinimizeBox = true;
                MaximizeBox = true;
                if (_hasPreLock)
                {
                    Bounds = _preLockBounds;
                    WindowState = _preLockState;
                    _hasPreLock = false;
                }
            }
            catch { }
        }
        else if (!locked)
        {
            try
            {
                FormBorderStyle = FormBorderStyle.Sizable;
                ControlBox = true;
                MinimizeBox = true;
                MaximizeBox = true;
            }
            catch { }
        }

        var previewMonitored = _previewMode && _snapshot?.IsMonitored == true;
        var monitored = previewMonitored || (_guardState?.IsMonitored == true && _locked);
        if (_monitorBadge != null) _monitorBadge.Visible = monitored;
        if (monitored && !_monitorTimer.Enabled) _monitorTimer.Start();
        if (!monitored && _monitorTimer.Enabled) _monitorTimer.Stop();

        if (locked && !wasLocked)
            SetBottomStatus("Protected • Restrictions Active. Runs in the background; work normally. Press Ctrl+Shift+Alt+U for Admin Offline Unlock.", Color.FromArgb(255, 196, 170));
        if (!locked && wasLocked)
            SetBottomStatus("Computer unlocked. Chrome policies, hosts block and app blocks removed; normal Windows restored.", UiTheme.Mint);

        RefreshAllUi();
    }

    // ------------------------------------------------------------- heartbeat

    private async Task PollGuardStateAsync()
    {
        var response = await Task.Run(() => GuardPipeClient.TrySend(new PipeRequest { Cmd = PipeCommands.GetState }, 800));
        if (response != null && response.Ok && response.State != null)
        {
            _guardState = response.State;
            UpdateTrayState();
            if (_loggedIn) UpdateLockUi();
        }
    }

    /// <summary>Collects new video-lock attempts so the admin dashboard sees them.</summary>
    private List<object> CollectBlockedMediaEvents()
    {
        var events = new List<object>();
        try
        {
            var path = SlConstants.BlockedMediaLogPath;
            if (!File.Exists(path)) return events;
            using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            if (fs.Length < _blockedMediaOffset) _blockedMediaOffset = 0;
            if (fs.Length == _blockedMediaOffset) return events;
            fs.Seek(_blockedMediaOffset, SeekOrigin.Begin);
            using var reader = new StreamReader(fs);
            string? line;
            while ((line = reader.ReadLine()) != null)
            {
                if (line.Trim().Length == 0) continue;
                events.Add(new { kind = "video_locked", detail = line.Trim() });
                if (events.Count >= 20) break;
            }
            _blockedMediaOffset = fs.Position;
        }
        catch { }
        return events;
    }

    private async Task HeartbeatTickAsync()
    {
        if (_heartbeatBusy || _initialising) return;
        if (!_loggedIn) return;
        _heartbeatBusy = true;
        try
        {
            await PollGuardStateAsync();
            if (!_deviceExists)
            {
                await CheckStatusAsync(allowNoDevice: true);
                return;
            }
            string? localUnlock = null;
            var guardUnlock = _guardState?.LocalUnlockAt;
            if (!string.IsNullOrEmpty(guardUnlock) && guardUnlock != _reportedLocalUnlock)
            {
                localUnlock = guardUnlock;
                _reportedLocalUnlock = guardUnlock!;
            }
            var ackId = string.IsNullOrEmpty(_pendingAckOpenUrlId) ? null : _pendingAckOpenUrlId;
            var powerAckId = string.IsNullOrEmpty(_pendingAckPowerCommandId) ? null : _pendingAckPowerCommandId;
            var tamperEvents = CollectBlockedMediaEvents();
            var gs = _guardState;
            var timerMode = gs?.IsLocked == true ? gs.TimerMode : null;
            var resp = await _api.HeartbeatAsync(_hw, ackId, localUnlock,
                tamperEvents.Count > 0 ? tamperEvents : null, powerAckId,
                timerMode,
                gs?.IsLocked == true ? gs.TimerElapsedSeconds : null,
                gs?.IsLocked == true ? gs.TimerRemainingSeconds : null,
                gs?.IsLocked == true ? gs.TimerPhase : null);
            _pendingAckOpenUrlId = "";
            _pendingAckPowerCommandId = "";
            await ApplyDeviceResponseAsync(resp, fromHeartbeat: true);
            if (_locked)
            {
                var timer = TimerText(_guardState);
                SetBottomStatus(
                    $"Protected • Restrictions Active" + (timer.Length > 0 ? $"  |  {timer}" : "") +
                    $"  |  Subscription: {_guardState?.SubscriptionStatus}  |  Synced {DateTime.Now:HH:mm:ss}",
                    Color.FromArgb(205, 233, 218));
            }
        }
        catch (ApiException ex) when (ex.StatusCode == 401 || ex.StatusCode == 403)
        {
            HandleSessionExpired();
        }
        catch (ApiException ex) when (ex.StatusCode == 404)
        {
            _deviceExists = false;
            UpdateDeviceUi();
        }
        catch (Exception ex)
        {
            SetBottomStatus("Offline — using cached policy. " + ex.Message, UiTheme.Amber);
        }
        finally
        {
            _heartbeatBusy = false;
        }
    }

    // ------------------------------------------------------------- activation

    private async Task ActivateAsync()
    {
        var code = new string(_codeBox.Text.Where(char.IsDigit).ToArray());
        if (code.Length != 6)
        {
            _activationHint.ForeColor = UiTheme.Coral;
            _activationHint.Text = "Enter all 6 digits of the Activation Code.";
            return;
        }
        _activateBtn.Enabled = false;
        try
        {
            _activationHint.ForeColor = UiTheme.Muted;
            _activationHint.Text = "Checking activation code...";
            var resp = await _api.ActivateAsync(code, _hw);
            _codeBox.Text = "";
            await ApplyDeviceResponseAsync(resp, fromHeartbeat: false);
            _activationHint.ForeColor = UiTheme.Forest;
            SetBottomStatus("Activation code accepted.", UiTheme.Mint);
        }
        catch (Exception ex)
        {
            _activationHint.ForeColor = UiTheme.Coral;
            _activationHint.Text = FriendlyError(ex);
        }
        finally
        {
            _activateBtn.Enabled = !IsActiveNow();
        }
    }

    // ---------------------------------------------------------- subscription

    private async Task RefreshPlansAsync()
    {
        try
        {
            var resp = await _api.GetPlansAsync();
            _plansBox.Items.Clear();
            foreach (var plan in resp.Plans)
                _plansBox.Items.Add(new PlanItem(plan));
            if (_plansBox.Items.Count > 0) _plansBox.SelectedIndex = 0;
            else
                _paymentLabel.Text = "No subscription plans are available yet. Ask the admin to add a plan.";
        }
        catch (Exception ex)
        {
            _paymentLabel.Text = "Could not load plans: " + FriendlyError(ex);
        }
    }

    private sealed class PlanItem
    {
        public PlanInfo Plan { get; }
        public PlanItem(PlanInfo plan) { Plan = plan; }
        public override string ToString() =>
            $"{Plan.Name} — {Plan.PriceDisplay} / {Plan.DurationDays} days" +
            (Plan.TrialDays > 0 ? $"  ({Plan.TrialDays}d trial)" : "");
    }

    private async Task StartPurchaseAsync()
    {
        if (_buyOpen) return;
        if (_plansBox.SelectedItem is not PlanItem item)
        {
            _paymentLabel.ForeColor = UiTheme.Amber;
            _paymentLabel.Text = "Select a plan first.";
            return;
        }
        var provider = (_providerBox.SelectedItem?.ToString() ?? "Paystack").ToLowerInvariant();
        _buyOpen = true;
        _buyBtn.Enabled = false;
        try
        {
            _paymentLabel.ForeColor = UiTheme.Amber;
            _paymentLabel.Text = "Creating secure checkout...";
            var resp = await _api.InitializePaymentAsync(item.Plan.Id, provider);
            _pendingPaymentReference = resp.Reference;
            _verifyTicks = 0;

            // Temporarily whitelist payment domains in Chrome through the guard.
            var domains = resp.PaymentDomains.Concat(SlConstants.PaymentDomains).Distinct().ToList();
            try
            {
                await Task.Run(() => GuardPipeClient.TrySend(new PipeRequest
                {
                    Cmd = PipeCommands.PaymentSession,
                    Domains = domains,
                    ExpiresEpoch = DateTimeOffset.UtcNow.AddMinutes(15).ToUnixTimeSeconds(),
                }, 1200));
            }
            catch { }

            _paymentLabel.ForeColor = UiTheme.Forest;
            _paymentLabel.Text = $"Opening {provider} checkout for {item.Plan.Name} ({item.Plan.PriceDisplay})... Complete the payment, then this window verifies it automatically.";
            OpenPaymentWindow(resp.CheckoutUrl);
            _paymentTimer.Start();
        }
        catch (Exception ex)
        {
            _paymentLabel.ForeColor = UiTheme.Coral;
            _paymentLabel.Text = FriendlyError(ex);
        }
        finally
        {
            _buyOpen = false;
            _buyBtn.Enabled = true;
        }
    }

    private void OpenPaymentWindow(string checkoutUrl)
    {
        try
        {
            var chrome = _hw.ChromePath;
            if (!string.IsNullOrEmpty(chrome) && File.Exists(chrome))
            {
                string profileDir;
                string extra;
                if (_locked)
                {
                    // While ACTIVE, only the managed profile is allowed to run.
                    profileDir = SlConstants.ChromeDataDir;
                    extra = "--new-window";
                }
                else
                {
                    profileDir = Path.Combine(
                        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                        "SafeLearners", "PayChrome");
                    Directory.CreateDirectory(profileDir);
                    extra = "--no-first-run --no-default-browser-check --new-window";
                }
                var psi = new ProcessStartInfo(chrome,
                    $"--user-data-dir=\"{profileDir}\" {extra} \"{checkoutUrl}\"")
                {
                    UseShellExecute = false,
                };
                _paymentBrowser = Process.Start(psi);
                // While ACTIVE, Chrome is already running with the managed
                // profile. The new chrome.exe hands the URL to that process
                // and exits at once, so its exit does NOT mean checkout closed.
                if (_paymentBrowser != null && !_locked)
                {
                    _paymentBrowser.EnableRaisingEvents = true;
                    _paymentBrowser.Exited += (_, _) => BeginInvoke(new Action(async () =>
                    {
                        await PaymentWindowClosedAsync();
                    }));
                }
            }
            else
            {
                Process.Start(new ProcessStartInfo(checkoutUrl) { UseShellExecute = true });
                _paymentLabel.Text = "Checkout opened in your browser. Complete payment, then click 'I've Paid — Verify Payment'.";
            }
        }
        catch (Exception ex)
        {
            _paymentLabel.ForeColor = UiTheme.Coral;
            _paymentLabel.Text = "Could not open the payment window: " + ex.Message;
        }
    }

    private async Task PaymentWindowClosedAsync()
    {
        if (_locked) return;
        // Give the provider a few seconds to settle, then verify once and
        // immediately revoke the temporary payment-domain whitelist.
        await Task.Delay(2500);
        if (!string.IsNullOrEmpty(_pendingPaymentReference))
            await VerifyPaymentAsync(userInitiated: false);
        _paymentTimer.Stop();
        await Task.Run(() => GuardPipeClient.TrySend(new PipeRequest { Cmd = PipeCommands.ClearPaymentSession }, 1200));
    }

    private async Task PaymentTickAsync()
    {
        _verifyTicks++;
        if (_verifyTicks > 180) // 15 minutes
        {
            _paymentTimer.Stop();
            return;
        }
        if (_verifyBusy || string.IsNullOrEmpty(_pendingPaymentReference)) return;
        await VerifyPaymentAsync(userInitiated: false);
    }

    private async Task VerifyPaymentAsync(bool userInitiated)
    {
        if (_verifyBusy) return;
        if (string.IsNullOrEmpty(_pendingPaymentReference))
        {
            if (userInitiated)
            {
                _paymentLabel.ForeColor = UiTheme.Amber;
                _paymentLabel.Text = "No payment is pending. Click Activate or renew first.";
            }
            return;
        }
        _verifyBusy = true;
        try
        {
            var resp = await _api.VerifyPaymentAsync(_pendingPaymentReference!);
            if (resp.Status == "SUCCESS" && resp.Verified)
            {
                _paymentTimer.Stop();
                _pendingPaymentReference = null;
                var receipt = resp.Receipt != null && SlSigning.TryVerifyToken(resp.Receipt.Token, out _, out _) ? " Receipt signed." : "";
                _paymentLabel.ForeColor = UiTheme.Forest;
                _paymentLabel.Text = $"Payment successful ({resp.Payment.AmountNgn.ToString("N0")} NGN). Subscription extended.{receipt}";
                await Task.Run(() => GuardPipeClient.TrySend(new PipeRequest { Cmd = PipeCommands.ClearPaymentSession }, 1200));
                await CheckStatusAsync();
                RefreshAllUi();
            }
            else if (resp.Status == "FAILED")
            {
                _paymentTimer.Stop();
                _paymentLabel.ForeColor = UiTheme.Coral;
                _paymentLabel.Text = "Payment failed or was cancelled. You can try again or choose another provider.";
                _pendingPaymentReference = null;
            }
            else if (userInitiated)
            {
                _paymentLabel.ForeColor = UiTheme.Amber;
                _paymentLabel.Text = "Payment is still pending. Complete checkout in the payment window, then verify again.";
            }
        }
        catch (Exception ex)
        {
            if (userInitiated)
            {
                _paymentLabel.ForeColor = UiTheme.Coral;
                _paymentLabel.Text = FriendlyError(ex);
            }
        }
        finally
        {
            _verifyBusy = false;
        }
    }

    // ------------------------------------------------------------ monitoring

    private async Task MonitorTickAsync()
    {
        var previewMonitored = _previewMode && _snapshot?.IsMonitored == true;
        var lockedMonitored = _guardState?.IsLocked == true && _guardState.IsMonitored == true;
        if (!previewMonitored && !lockedMonitored) return;
        if (Interlocked.CompareExchange(ref _monitorBusy, 1, 0) != 0) return;
        try
        {
            var frame = await Task.Run(CaptureScreenBase64);
            if (!string.IsNullOrEmpty(frame))
                await _api.UploadMonitoringFrameAsync(frame, "primary_screen", DateTimeOffset.UtcNow.ToString("O"));
        }
        catch (Exception ex)
        {
            SlLog.Write(SlConstants.ControlLogPath, "Monitoring frame failed: " + ex.Message);
        }
        finally
        {
            Interlocked.Exchange(ref _monitorBusy, 0);
        }
    }

    private static string CaptureScreenBase64()
    {
        var bounds = Screen.PrimaryScreen?.Bounds ?? new Rectangle(0, 0, 1280, 720);
        using var bitmap = new Bitmap(bounds.Width, bounds.Height, PixelFormat.Format24bppRgb);
        using (var g = Graphics.FromImage(bitmap))
        {
            g.CopyFromScreen(bounds.Location, Point.Empty, bounds.Size, CopyPixelOperation.SourceCopy);
        }
        const int targetWidth = 1280;
        var ratio = Math.Min(1.0, (double)targetWidth / bitmap.Width);
        var w = Math.Max(1, (int)(bitmap.Width * ratio));
        var h = Math.Max(1, (int)(bitmap.Height * ratio));
        using var scaled = new Bitmap(w, h);
        using (var g = Graphics.FromImage(scaled))
        {
            g.InterpolationMode = System.Drawing.Drawing2D.InterpolationMode.HighQualityBilinear;
            g.DrawImage(bitmap, 0, 0, w, h);
        }
        var codec = ImageCodecInfo.GetImageEncoders().FirstOrDefault(c => c.MimeType == "image/jpeg");
        var encParams = new EncoderParameters(1);
        encParams.Param[0] = new EncoderParameter(System.Drawing.Imaging.Encoder.Quality, 55L);
        using var ms = new MemoryStream();
        scaled.Save(ms, codec, encParams);
        return Convert.ToBase64String(ms.ToArray());
    }

    // --------------------------------------------------------------- PIN/unlock

    private void OpenPinDialog()
    {
        var resp = GuardPipeClient.TrySend(new PipeRequest { Cmd = PipeCommands.HasPin }, 1000);
        if (resp == null)
        {
            MessageBox.Show(this, "The Safe Learners Guard service is not reachable. Install and start the service to manage the recovery PIN.",
                "Safe Learners", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return;
        }
        using var dlg = new PinDialog(resp.HasPin);
        dlg.ShowDialog(this);
    }

    private void OpenUnlockDialog()
    {
        using var dlg = new UnlockDialog();
        var result = dlg.ShowDialog(this);
        if (result == DialogResult.OK)
        {
            SetBottomStatus("Computer unlocked. Admin Offline Unlock succeeded.", UiTheme.Mint);
            _ = RefreshAfterUnlockAsync();
        }
    }

    private async Task RefreshAfterUnlockAsync()
    {
        await PollGuardStateAsync();
        UpdateLockUi();
        UpdateDeviceUi();
        if (_loggedIn && _guardState != null && _guardState.Status == "DEACTIVATED")
        {
            // Report the local unlock on the next heartbeat immediately.
            _reportedLocalUnlock = "";
            await HeartbeatTickAsync();
        }
    }

    // -------------------------------------------------------------- form events

    private void RequestPower(string action)
    {
        var label = action == "restart" ? "restart" : "shut down";
        var answer = MessageBox.Show(this,
            "Do you want to " + label + " this computer now?\n\nSave your work first. Windows will close safely.",
            "Safe Learners", MessageBoxButtons.YesNo, MessageBoxIcon.Question);
        if (answer != DialogResult.Yes) return;
        var resp = GuardPipeClient.Send(new PipeRequest { Cmd = PipeCommands.Power, Action = action }, 1500);
        if (!resp.Ok) SetBottomStatus(resp.Error ?? "Could not start power action.", UiTheme.Coral);
    }

    private void OpenManagedBrowser()
    {
        try
        {
            var chrome = _hw.ChromePath;
            if (string.IsNullOrEmpty(chrome) || !File.Exists(chrome))
            {
                SetBottomStatus("Google Chrome is not installed. Reinstall Safe Learners.", UiTheme.Coral);
                return;
            }
            var allowed = _guardState?.AllowedSites ?? new List<string>();
            var url = allowed.Count > 0 ? "https://" + allowed[0] : SlConstants.StudyHomeUrl;
            Process.Start(new ProcessStartInfo(chrome, WindowsPolicies.ManagedChromeArguments(url))
            {
                UseShellExecute = false,
            });
        }
        catch (Exception ex)
        {
            SetBottomStatus("Could not open study browser: " + ex.Message, UiTheme.Coral);
        }
    }

    private void SetHotkey(bool enabled)
    {
        if (enabled == _hotkeyRegistered) return;
        try
        {
            if (enabled)
            {
                _hotkeyRegistered = RegisterHotKey(Handle, HotkeyId, ModAlt | ModCtrl | ModShift | ModNoRepeat, 0x55);
            }
            else
            {
                UnregisterHotKey(Handle, HotkeyId);
                _hotkeyRegistered = false;
            }
        }
        catch { _hotkeyRegistered = false; }
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == WmHotkey && m.WParam.ToInt32() == HotkeyId)
        {
            OpenUnlockDialog();
            return;
        }
        base.WndProc(ref m);
    }

    private void OnFormClosing(object? sender, FormClosingEventArgs e)
    {
        // VPN-style companion: closing the window while ACTIVE keeps Safe Learners
        // running quietly in the notification area (tray). The guard still protects PC.
        if (_locked && !_allowClose && e.CloseReason == CloseReason.UserClosing)
        {
            e.Cancel = true;
            HideToTray();
            if (!_trayHintShown && _tray != null && e.CloseReason == CloseReason.UserClosing)
            {
                _trayHintShown = true;
                try { _tray.ShowBalloonTip(2000, "Safe Learners", "Still running in the background. Double-click the tray icon to open.", ToolTipIcon.Info); } catch { }
            }
            return;
        }
        SetHotkey(false);
        try { _heartbeatTimer.Stop(); _guardWatchTimer.Stop(); _monitorTimer.Stop(); _paymentTimer.Stop(); } catch { }
        try { if (_tray != null) { _tray.Visible = false; _tray.Dispose(); _tray = null; } } catch { }
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            try { if (IsHandleCreated) SetHotkey(false); } catch { }
            _heartbeatTimer.Dispose();
            _guardWatchTimer.Dispose();
            _monitorTimer.Dispose();
            _paymentTimer.Dispose();
        }
        base.Dispose(disposing);
    }
}
