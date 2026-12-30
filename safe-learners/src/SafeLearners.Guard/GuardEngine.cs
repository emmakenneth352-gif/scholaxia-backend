using System.Diagnostics;
using System.Text.Json;
using System.Text.RegularExpressions;
using SafeLearners.Core;

namespace SafeLearners.Guard;

/// <summary>
/// LocalSystem enforcement brain. It locks ONLY for a verified Ed25519 ACTIVE
/// snapshot, applies Chrome Enterprise Policies + full OS lockdown, keeps the
/// control app, managed Chrome and approved apps alive, and rolls everything
/// back on deactivation or offline unlock.
/// </summary>
public sealed class GuardEngine : IDisposable
{
    private readonly object _gate = new();
    private readonly GuardStateStore _store = new();
    private readonly HardwareProfile _hw = Hardware.GetProfile();
    private readonly CancellationTokenSource _cts = new();

    private bool _lockdownApplied;
    private string _appliedFingerprint = "";
    private string _appliedApprovedSignature = "";
    private string _appliedBlockedSignature = "";
    private DateTimeOffset _paymentUntil = DateTimeOffset.MinValue;
    private List<string> _paymentDomains = new();
    private string _lastOpenedUrlId = "";
    private string _lastPowerCommandId = "";
    private DateTimeOffset _lastReassert = DateTimeOffset.MinValue;
    private DateTimeOffset _lastBootReassert = DateTimeOffset.MinValue;
    private DateTimeOffset _lastFullWatchdog = DateTimeOffset.MinValue;
    private DateTimeOffset _lastWatchdogLog = DateTimeOffset.MinValue;
    private DateTimeOffset _lastChromeLaunchAt = DateTimeOffset.MinValue;
    private DateTimeOffset _lastAppLaunchAt = DateTimeOffset.MinValue;
    private DateTimeOffset _lastTimerPersist = DateTimeOffset.MinValue;
    private string _lastLaunchUrl = "";
    private bool _chromeMissingLogged;
    private int _pinFailures;
    private DateTimeOffset _pinLockedUntil = DateTimeOffset.MinValue;
    private ProcessInterceptor? _interceptor;
    private Thread? _loop;

    public void Run(CancellationToken token)
    {
        _cts.Token.Register(() => { });
        using var linked = CancellationTokenSource.CreateLinkedTokenSource(token, _cts.Token);
        var pipe = Task.Run(() => new PipeServer(this, linked.Token).RunAsync(), linked.Token);
        _interceptor = new ProcessInterceptor(OnProcessStarted);
        _interceptor.Start();
        SlLog.Write(SlConstants.GuardLogPath,
            $"Engine start. device={_hw.DeviceUid} edition={_hw.WindowsEdition} chrome={(string.IsNullOrEmpty(_hw.ChromePath) ? "MISSING" : _hw.ChromePath)}");
        try
        {
            while (!linked.Token.IsCancellationRequested)
            {
                try { Tick(); }
                catch (Exception ex) { SlLog.Write(SlConstants.GuardLogPath, "Tick error: " + ex.Message); }
                Thread.Sleep(SlConstants.EnforcementTickMs);
            }
        }
        finally
        {
            try { _interceptor?.Dispose(); } catch { }
            try { linked.Cancel(); } catch { }
            try { pipe.Wait(1000); } catch { }
        }
    }

    public void RequestStop()
    {
        try { _cts.Cancel(); } catch { }
    }

    public void Dispose()
    {
        try { _interceptor?.Dispose(); } catch { }
        try { _cts.Dispose(); } catch { }
    }

    private void OnProcessStarted()
    {
        lock (_gate)
        {
            if (!_store.State.IsLocked) return;
            // Immediate kill for any newly started denylisted process
            // (social, video, gaming, bypass tools, admin-blocked apps).
            WindowsPolicies.KillBlockedProcessesFast(_store.State.ApprovedApps, _store.State.BlockedApps);
        }
    }

    // ------------------------------------------------------------ pipe API

    public PipeResponse HandlePipeRequest(PipeRequest request)
    {
        switch ((request.Cmd ?? "").ToUpperInvariant())
        {
            case PipeCommands.Ping:
                return new PipeResponse { Ok = true, Status = _store.State.Status };
            case PipeCommands.GetState:
                lock (_gate) return new PipeResponse { Ok = true, Status = _store.State.Status, State = CloneState() };
            case PipeCommands.HasPin:
                return new PipeResponse { Ok = true, HasPin = RecoveryPin.HasPin() };
            case PipeCommands.Submit:
                return HandleSubmit(request.Token);
            case PipeCommands.UnlockTicket:
                return HandleUnlockTicket(request.Token);
            case PipeCommands.UnlockPin:
                return HandleUnlockPin(request.Pin);
            case PipeCommands.SetPin:
                return HandleSetPin(request.OldPin, request.Pin);
            case PipeCommands.PaymentSession:
                return HandlePaymentSession(request.Domains, request.ExpiresEpoch);
            case PipeCommands.ClearPaymentSession:
                lock (_gate)
                {
                    _paymentDomains.Clear();
                    _paymentUntil = DateTimeOffset.MinValue;
                    Tick();
                }
                return new PipeResponse { Ok = true };
            case PipeCommands.Power:
                return HandlePower(request.Action);
            default:
                return new PipeResponse { Ok = false, Error = "Unknown command" };
        }
    }

    private PipeResponse HandlePower(string? action)
    {
        if (!_store.State.IsLocked)
            return new PipeResponse { Ok = false, Error = "Use the normal Windows power menu when Study Mode is not active" };
        var result = WindowsPolicies.ExecutePowerAction(action);
        return new PipeResponse { Ok = result.Ok, Error = result.Ok ? null : result.Message, Message = result.Message };
    }

    private GuardState CloneState()
    {
        var s = _store.State;
        return new GuardState
        {
            Status = s.Status, IsActivated = s.IsActivated, IsMonitored = s.IsMonitored,
            DeviceId = s.DeviceId, DeviceUid = s.DeviceUid,
            AllowedSites = new List<string>(s.AllowedSites),
            ApprovedApps = new List<string>(s.ApprovedApps),
            BlockedApps = new List<string>(s.BlockedApps),
            BlockedDomains = new List<string>(s.BlockedDomains),
            TimerMode = s.TimerMode,
            TimerTargetSeconds = s.TimerTargetSeconds,
            TimerElapsedSeconds = s.TimerElapsedSeconds,
            TimerRemainingSeconds = s.TimerRemainingSeconds,
            TimerStartedUtc = s.TimerStartedUtc,
            TimerLastTickUtc = s.TimerLastTickUtc,
            TimerPhase = s.TimerPhase,
            PolicyVersion = s.PolicyVersion, SubscriptionStatus = s.SubscriptionStatus,
            SubscriptionPlan = s.SubscriptionPlan, SubscriptionExpiresAt = s.SubscriptionExpiresAt,
            StudyHomeUrl = s.StudyHomeUrl, SnapshotToken = s.SnapshotToken, IssuedAt = s.IssuedAt,
            OpenUrl = s.OpenUrl, OpenUrlId = s.OpenUrlId,
            PowerCommand = s.PowerCommand, PowerCommandId = s.PowerCommandId,
            LocalUnlockAt = s.LocalUnlockAt,
            UpdatedAt = s.UpdatedAt,
        };
    }

    private PipeResponse HandleSubmit(string? token)
    {
        lock (_gate)
        {
            var envelope = new Envelope { Token = token ?? "" };
            if (!SlSigning.TryReadSnapshot(envelope, out var snap, out var error) || snap == null)
                return new PipeResponse { Ok = false, Error = error };

            if (!string.IsNullOrEmpty(snap.DeviceUid) && !string.Equals(snap.DeviceUid, _hw.DeviceUid, StringComparison.OrdinalIgnoreCase))
                return new PipeResponse { Ok = false, Error = "Snapshot is for another computer" };

            var now = DateTimeOffset.UtcNow;
            if (!DateTimeOffset.TryParse(snap.IssuedAt, out var issued))
                return new PipeResponse { Ok = false, Error = "Snapshot has no valid issued_at" };
            if (DateTimeOffset.TryParse(snap.ExpiresAt, out var expires) && expires < now)
                return new PipeResponse { Ok = false, Error = "Snapshot has expired" };

            var state = _store.State;
            // Replay protection: after a local unlock, ignore ACTIVE snapshots
            // issued before that unlock (only a new admin approval re-locks).
            if (string.Equals(snap.Status, "ACTIVE", StringComparison.OrdinalIgnoreCase)
                && !string.IsNullOrEmpty(state.LocalUnlockAt)
                && DateTimeOffset.TryParse(state.LocalUnlockAt, out var unlockedAt)
                && issued <= unlockedAt)
            {
                return new PipeResponse { Ok = false, Error = "Snapshot predates local unlock; waiting for a new admin approval" };
            }
            if (string.Equals(snap.Status, "ACTIVE", StringComparison.OrdinalIgnoreCase) && !snap.IsActivated)
                return new PipeResponse { Ok = false, Error = "Inconsistent ACTIVE snapshot" };

            var wasActive = state.IsLocked;
            state.Status = (snap.Status ?? "DEACTIVATED").ToUpperInvariant();
            state.IsActivated = snap.IsActivated && state.Status == "ACTIVE";
            state.IsMonitored = snap.IsMonitored && state.Status == "ACTIVE";
            state.DeviceId = snap.DeviceId;
            state.DeviceUid = snap.DeviceUid;
            state.AllowedSites = snap.AllowedSites ?? new List<string>();
            state.ApprovedApps = snap.ApprovedApps ?? new List<string>();
            state.BlockedApps = snap.BlockedApps ?? new List<string>();
            state.BlockedDomains = snap.BlockedDomains ?? new List<string>();
            state.PolicyVersion = snap.PolicyVersion;
            ApplyTimerConfig(state, snap.TimerMode, snap.TimerMinutes, wasActive, now);
            state.SubscriptionStatus = snap.Subscription?.Status ?? "TRIAL";
            state.SubscriptionPlan = snap.Subscription?.Plan?.Name;
            state.SubscriptionExpiresAt = snap.Subscription?.ExpiresAt;
            state.StudyHomeUrl = string.IsNullOrWhiteSpace(snap.StudyHomeUrl) ? SlConstants.StudyHomeUrl : snap.StudyHomeUrl;
            state.SnapshotToken = token ?? "";
            state.IssuedAt = snap.IssuedAt;
            state.OpenUrl = snap.OpenUrl ?? "";
            state.OpenUrlId = snap.OpenUrlId ?? "";
            state.PowerCommand = snap.PowerCommand ?? "";
            state.PowerCommandId = snap.PowerCommandId ?? "";
            _store.Save();
            Tick();
            SlLog.Write(SlConstants.GuardLogPath,
                $"Signed snapshot accepted: status={state.Status} sites={state.AllowedSites.Count} apps={state.ApprovedApps.Count} monitored={state.IsMonitored} policy=v{state.PolicyVersion}");
            return new PipeResponse { Ok = true, Status = state.Status, State = CloneState() };
        }
    }

    private PipeResponse HandleUnlockTicket(string? token)
    {
        lock (_gate)
        {
            var state = _store.State;
            if (!SlSigning.TryReadOfflineUnlock(token, state.DeviceId, out var ticket, out var error) || ticket == null)
                return new PipeResponse { Ok = false, Error = error };
            if (state.UsedTicketIds.Contains(ticket.TicketId))
                return new PipeResponse { Ok = false, Error = "This Offline Unlock Ticket was already used" };
            state.UsedTicketIds.Add(ticket.TicketId);
            PerformLocalUnlock("offline_unlock_ticket", ticket.IssuedBy);
            return new PipeResponse { Ok = true, Status = state.Status, Message = "Unlocked with Offline Unlock Ticket" };
        }
    }

    private PipeResponse HandleUnlockPin(string? pin)
    {
        lock (_gate)
        {
            var now = DateTimeOffset.UtcNow;
            if (now < _pinLockedUntil)
            {
                var wait = (int)Math.Ceiling((_pinLockedUntil - now).TotalSeconds);
                return new PipeResponse { Ok = false, Error = $"Too many incorrect PIN attempts. Try again in {wait} seconds." };
            }
            if (!RecoveryPin.HasPin())
                return new PipeResponse { Ok = false, Error = "No Master Recovery PIN is set on this computer" };
            if (!RecoveryPin.Verify(pin ?? ""))
            {
                _pinFailures++;
                if (_pinFailures >= 5)
                {
                    _pinFailures = 0;
                    _pinLockedUntil = now.AddSeconds(30);
                    SlLog.Write(SlConstants.GuardLogPath, "Master Recovery PIN locked for 30s after 5 failed attempts");
                    return new PipeResponse { Ok = false, Error = "Too many incorrect PIN attempts. Try again in 30 seconds." };
                }
                return new PipeResponse { Ok = false, Error = "Incorrect Master Recovery PIN" };
            }
            _pinFailures = 0;
            _pinLockedUntil = DateTimeOffset.MinValue;
            PerformLocalUnlock("master_recovery_pin", "local");
            return new PipeResponse { Ok = true, Status = _store.State.Status, Message = "Unlocked with Master Recovery PIN" };
        }
    }

    private PipeResponse HandleSetPin(string? oldPin, string? newPin)
    {
        lock (_gate)
        {
            var pin = (newPin ?? "").Trim();
            if (!RecoveryPin.IsValidFormat(pin))
                return new PipeResponse { Ok = false, Error = "PIN must be 6 to 64 digits" };
            if (RecoveryPin.HasPin())
            {
                if (!RecoveryPin.Verify((oldPin ?? "").Trim()))
                    return new PipeResponse { Ok = false, Error = "Current PIN is incorrect" };
            }
            else if (_store.State.IsLocked)
            {
                return new PipeResponse { Ok = false, Error = "Set the Master Recovery PIN before the device becomes ACTIVE" };
            }
            try
            {
                RecoveryPin.SetPin(pin);
                SlLog.Write(SlConstants.GuardLogPath, "Master Recovery PIN set");
                return new PipeResponse { Ok = true, Message = "Master Recovery PIN saved" };
            }
            catch (Exception ex)
            {
                return new PipeResponse { Ok = false, Error = ex.Message };
            }
        }
    }

    private PipeResponse HandlePaymentSession(List<string>? domains, long expiresEpoch)
    {
        var now = DateTimeOffset.UtcNow;
        var until = DateTimeOffset.FromUnixTimeSeconds(Math.Max(0, expiresEpoch));
        if (until <= now || until > now.AddMinutes(60))
            return new PipeResponse { Ok = false, Error = "Payment session expiry must be within 60 minutes" };
        var allowed = new List<string>();
        foreach (var raw in domains ?? new List<string>())
        {
            var domain = (raw ?? "").Trim().ToLowerInvariant();
            if (domain.Length > 253 || !Regex.IsMatch(domain, @"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$"))
                return new PipeResponse { Ok = false, Error = "Invalid payment domain: " + domain };
            if (!domain.EndsWith("paystack.com") && !domain.EndsWith("paystack.co") && !domain.EndsWith("flutterwave.com"))
                return new PipeResponse { Ok = false, Error = "Domain is not a supported payment domain: " + domain };
            allowed.Add(domain);
        }
        lock (_gate)
        {
            _paymentDomains = allowed;
            _paymentUntil = until;
            Tick();
        }
        SlLog.Write(SlConstants.GuardLogPath, $"Payment session allowlist: {string.Join(",", allowed)} until {until:O}");
        return new PipeResponse { Ok = true, Message = "Payment whitelist active" };
    }

    private void PerformLocalUnlock(string reason, string actor)
    {
        var state = _store.State;
        state.Status = "DEACTIVATED";
        state.IsActivated = false;
        state.IsMonitored = false;
        state.LocalUnlockAt = DateTimeOffset.UtcNow.ToString("O");
        state.UpdatedAt = DateTimeOffset.UtcNow.ToString("O");
        StopTimer(state);
        _store.Save();
        SlLog.Write(SlConstants.GuardLogPath, $"LOCAL UNLOCK ({reason}) by {actor}; transitioned to DEACTIVATED");
        Tick(); // immediately remove policies + restore normal Windows defaults
    }

    // ------------------------------------------------------------ study timer

    private static string NormalizeTimerMode(string? mode)
    {
        var m = (mode ?? "none").Trim().ToLowerInvariant();
        return m is "countdown" or "elapsed" ? m : "none";
    }

    private static void StopTimer(GuardState state)
    {
        state.TimerMode = "none";
        state.TimerTargetSeconds = 0;
        state.TimerElapsedSeconds = 0;
        state.TimerRemainingSeconds = 0;
        state.TimerStartedUtc = "";
        state.TimerLastTickUtc = "";
        state.TimerPhase = "idle";
    }

    /// <summary>
    /// Admin snapshot timer settings. A new activation or a changed timer
    /// configuration starts a fresh session; otherwise the guard keeps the
    /// accumulated monotonic progress stored in the DPAPI vault (so a reboot
    /// or a clock change never resets or pauses the timer).
    /// </summary>
    private static void ApplyTimerConfig(GuardState state, string? mode, int minutes, bool wasActive, DateTimeOffset now)
    {
        var newMode = NormalizeTimerMode(mode);
        var newTarget = newMode == "none" ? 0 : Math.Max(0, minutes) * 60L;
        if (newMode == "countdown" && newTarget <= 0) newMode = "none";
        var configChanged = state.TimerMode != newMode || state.TimerTargetSeconds != newTarget;
        if (!wasActive || configChanged)
        {
            state.TimerMode = newMode;
            state.TimerTargetSeconds = newTarget;
            state.TimerElapsedSeconds = 0;
            state.TimerRemainingSeconds = newMode == "countdown" ? newTarget : 0;
            state.TimerStartedUtc = newMode == "none" ? "" : now.ToString("O");
            state.TimerLastTickUtc = newMode == "none" ? "" : now.ToString("O");
            state.TimerPhase = newMode == "none" ? "idle" : "running";
        }
        else
        {
            state.TimerMode = newMode;
            state.TimerTargetSeconds = newTarget;
        }
    }

    /// <summary>Advances the guard-owned timer. Returns true when a countdown finished.</summary>
    private static bool AdvanceTimer(GuardState state, DateTimeOffset now)
    {
        if (state.TimerPhase != "running" || state.TimerMode == "none") return false;
        if (!DateTimeOffset.TryParse(state.TimerLastTickUtc, out var last)) last = now;
        var delta = (now - last).TotalSeconds;
        if (delta < 0) delta = 0; // Windows clock moved backwards: never subtract time
        if (delta > SlConstants.TimerMaxStepSeconds) delta = SlConstants.TimerMaxStepSeconds;
        state.TimerElapsedSeconds += (long)Math.Floor(delta);
        if (state.TimerMode == "countdown")
            state.TimerRemainingSeconds = Math.Max(0, state.TimerTargetSeconds - state.TimerElapsedSeconds);
        else
            state.TimerRemainingSeconds = 0;
        state.TimerLastTickUtc = now.ToString("O");
        if (state.TimerMode == "countdown" && state.TimerElapsedSeconds >= state.TimerTargetSeconds)
        {
            state.TimerRemainingSeconds = 0;
            state.TimerPhase = "completed";
            return true;
        }
        return false;
    }

    // -------------------------------------------------------- enforcement loop

    private static string Signature(IEnumerable<string>? values) =>
        string.Join("|", (values ?? Array.Empty<string>())
            .Select(v => (v ?? "").Trim().ToLowerInvariant())
            .Where(v => v.Length > 0)
            .Distinct()
            .OrderBy(v => v, StringComparer.Ordinal));

    private void Tick()
    {
        lock (_gate)
        {
            var state = _store.State;
            var now = DateTimeOffset.UtcNow;
            if (state.IsLocked)
            {
                if (_paymentUntil != DateTimeOffset.MinValue && now > _paymentUntil)
                {
                    _paymentUntil = DateTimeOffset.MinValue;
                    _paymentDomains.Clear();
                    SlLog.Write(SlConstants.GuardLogPath, "Payment session expired; whitelist revoked");
                }
                var activePaymentDomains = now <= _paymentUntil ? new List<string>(_paymentDomains) : new List<string>();
                var allowed = state.AllowedSites ?? new List<string>();
                var approved = state.ApprovedApps ?? new List<string>();
                var blockedApps = state.BlockedApps ?? new List<string>();
                var blockedDomains = state.BlockedDomains ?? new List<string>();
                var approvedSignature = Signature(approved);
                var blockedSignature = Signature(blockedApps) + "#" + Signature(blockedDomains);
                var fingerprint = Signature(allowed) + "#" + Signature(activePaymentDomains) + "#" +
                                  state.PolicyVersion + "#" + approvedSignature + "#" + blockedSignature;

                // Admin remote power command (safe shutdown/restart), executed once per id.
                if (!string.IsNullOrEmpty(state.PowerCommand) && !string.IsNullOrEmpty(state.PowerCommandId)
                    && state.PowerCommandId != _lastPowerCommandId)
                {
                    _lastPowerCommandId = state.PowerCommandId;
                    SlLog.Write(SlConstants.GuardLogPath, "Admin remote power command: " + state.PowerCommand);
                    WindowsPolicies.ExecutePowerAction(state.PowerCommand);
                }

                if (!_lockdownApplied)
                {
                    ApplyChromePolicy(allowed, activePaymentDomains, blockedDomains);
                    WindowsPolicies.ApplyOsLockdown(_hw.IsHomeEdition, approved, true, blockedDomains);
                    _lockdownApplied = true;
                    _lastReassert = now;
                    _lastBootReassert = now;
                    _lastFullWatchdog = now;
                    _appliedFingerprint = fingerprint;
                    _appliedApprovedSignature = approvedSignature;
                    _appliedBlockedSignature = blockedSignature;
                    _lastOpenedUrlId = "";
                    _lastChromeLaunchAt = DateTimeOffset.MinValue;
                    WriteSyncStatus();
                    SlLog.Write(SlConstants.GuardLogPath,
                        $"BACKGROUND PROTECTION ENGAGED (edition={(_hw.IsHomeEdition ? "Home" : "Pro+")}) blocked_apps={blockedApps.Count} blocked_domains={blockedDomains.Count} timer={state.TimerMode}");
                }
                else if (fingerprint != _appliedFingerprint)
                {
                    ApplyChromePolicy(allowed, activePaymentDomains, blockedDomains);
                    if (blockedSignature != _appliedBlockedSignature)
                    {
                        // Denylist changed: refresh hosts fallback and video/app policy.
                        WindowsPolicies.ApplyOsLockdown(_hw.IsHomeEdition, approved, true, blockedDomains);
                        _appliedBlockedSignature = blockedSignature;
                        _appliedApprovedSignature = approvedSignature;
                    }
                    _appliedFingerprint = fingerprint;
                    WriteSyncStatus();
                    SlLog.Write(SlConstants.GuardLogPath,
                        $"Denylist updated live: blocked_apps={blockedApps.Count} blocked_domains={blockedDomains.Count} policy=v{state.PolicyVersion}");
                }
                else if (now - _lastReassert > TimeSpan.FromMilliseconds(SlConstants.PolicyReassertMs))
                {
                    WindowsPolicies.AssertOsRegistry(_hw.IsHomeEdition, approved);
                    ApplyChromePolicy(allowed, activePaymentDomains, blockedDomains);
                    _lastReassert = now;
                }

                // Guard-owned monotonic study timer (survives reboot and clock changes).
                if (AdvanceTimer(state, now))
                {
                    state.LocalUnlockAt = now.ToString("O");
                    state.Status = "DEACTIVATED";
                    state.IsActivated = false;
                    state.IsMonitored = false;
                    _store.Save();
                    SlLog.Write(SlConstants.GuardLogPath,
                        "STUDY TIMER COMPLETE: countdown reached 0; session ended and restrictions rolled back");
                    Rollback();
                    return;
                }
                if (state.TimerPhase == "running" && now - _lastTimerPersist > TimeSpan.FromMilliseconds(SlConstants.TimerPersistMs))
                {
                    _lastTimerPersist = now;
                    _store.Save(updateAcl: false);
                }

                if (now - _lastBootReassert > TimeSpan.FromMilliseconds(SlConstants.BootLockReassertMs))
                {
                    WindowsPolicies.ReassertBootLocks(_hw.IsHomeEdition, approved);
                    _lastBootReassert = now;
                }

                // Fast denylist process kill every 50ms (social, video, gaming, bypass tools).
                WindowsPolicies.KillBlockedProcessesFast(approved, blockedApps);

                // Full watchdog: admin-blocked apps, copied binaries, suspended apps, relaunch control app.
                if (now - _lastFullWatchdog >= TimeSpan.FromMilliseconds(SlConstants.WatchdogMs))
                {
                    _lastFullWatchdog = now;
                    EnforceProcessesFull(state, allowed, activePaymentDomains, approved, blockedApps, now);
                }
            }
            else
            {
                if (_lockdownApplied || _appliedFingerprint.Length > 0 || _paymentDomains.Count > 0)
                {
                    Rollback();
                }
            }
        }
    }

    private void Rollback()
    {
        try
        {
            SlLog.Write(SlConstants.GuardLogPath, "ROLLBACK: removing Chrome policies, restoring shell/explorer, hotkeys, recovery, USB and boot");
            WindowsPolicies.KillByName("chrome");
            KillInteractiveAgents();
            WindowsPolicies.RestoreAll(keepData: true);
        }
        catch (Exception ex)
        {
            SlLog.Write(SlConstants.GuardLogPath, "Rollback error: " + ex.Message);
        }
        finally
        {
            var st = _store.State;
            if (st.TimerMode != "none" || st.TimerPhase != "idle" || st.TimerElapsedSeconds != 0)
            {
                StopTimer(st);
                _store.Save(updateAcl: false);
            }
            _lockdownApplied = false;
            _appliedFingerprint = "";
            _appliedApprovedSignature = "";
            _appliedBlockedSignature = "";
            _lastTimerPersist = DateTimeOffset.MinValue;
            _paymentUntil = DateTimeOffset.MinValue;
            _paymentDomains.Clear();
            _lastOpenedUrlId = "";
            _lastPowerCommandId = "";
            _lastLaunchUrl = "";
            _lastReassert = DateTimeOffset.MinValue;
            _lastBootReassert = DateTimeOffset.MinValue;
            _lastFullWatchdog = DateTimeOffset.MinValue;
            _lastChromeLaunchAt = DateTimeOffset.MinValue;
            _lastAppLaunchAt = DateTimeOffset.MinValue;
        }
    }

    private static void KillInteractiveAgents()
    {
        try
        {
            foreach (var proc in Process.GetProcessesByName("SafeLearnersGuard"))
            {
                try
                {
                    if (proc.Id != Environment.ProcessId && proc.SessionId != 0)
                        proc.Kill(true); // session agent + study bar
                }
                catch { }
            }
        }
        catch { }
    }

    private void EnforceProcessesFull(GuardState state, List<string> allowed, List<string> paymentDomains, List<string> approved, List<string> blockedApps, DateTimeOffset now)
    {
        // Full WMI pass: kills denylisted apps (by name or full path) and any
        // process started with a locked video file. Productive apps run.
        var blockedKilled = WindowsPolicies.EnforceAllProcessesWmi(approved, blockedApps);
        if (blockedKilled > 0 && now - _lastWatchdogLog > TimeSpan.FromSeconds(5))
        {
            _lastWatchdogLog = now;
            SlLog.Write(SlConstants.GuardLogPath, $"Terminated {blockedKilled} blocked process(es)");
        }

        // Fast denylist pass (explorer.exe and normal apps stay available).
        WindowsPolicies.KillBlockedProcessesFast(approved, blockedApps);

        // Detect and replace suspended (frozen) protected processes.
        EnforceSuspended(approved);

        // Keep SafeLearners.exe, session agent and managed Chrome alive.
        EnsureAppsAndBrowser(state, allowed, paymentDomains, approved, now);
    }

    private void EnforceSuspended(List<string> approved)
    {
        try
        {
            foreach (var proc in Process.GetProcessesByName("SafeLearners"))
            {
                try
                {
                    if (proc.SessionId != 0 && WindowsPolicies.IsProcessSuspended(proc))
                    {
                        proc.Kill(true);
                        _lastAppLaunchAt = DateTimeOffset.MinValue;
                        SlLog.Write(SlConstants.GuardLogPath, "Suspended SafeLearners.exe terminated; relaunching");
                    }
                }
                catch { }
            }
        }
        catch { }

        foreach (var pid in WindowsPolicies.GetManagedChromeBrowserPids())
        {
            try
            {
                using var proc = Process.GetProcessById(pid);
                if (WindowsPolicies.IsProcessSuspended(proc))
                {
                    proc.Kill(true);
                    _lastChromeLaunchAt = DateTimeOffset.MinValue;
                    SlLog.Write(SlConstants.GuardLogPath, "Suspended managed Chrome terminated; relaunching");
                }
            }
            catch { }
        }
    }

    private void ApplyChromePolicy(List<string> allowed, List<string> activePaymentDomains, List<string> blockedDomains)
    {
        WindowsPolicies.ApplyChromePolicy(allowed, activePaymentDomains, blockedDomains);
    }

    private void EnsureAppsAndBrowser(GuardState state, List<string> allowed, List<string> paymentDomains, List<string> approved, DateTimeOffset now)
    {
        // 1. SafeLearners.exe control app (watchdog, 250ms poll, immediate relaunch).
        if (!SessionLauncher.IsInteractiveProcessRunning("SafeLearners"))
        {
            if (now - _lastAppLaunchAt > TimeSpan.FromMilliseconds(500))
            {
                _lastAppLaunchAt = now;
                SessionLauncher.Launch(SlConstants.ControlAppPath);
                SlLog.Write(SlConstants.GuardLogPath, "Watchdog relaunched SafeLearners.exe");
            }
        }

        // 2. Interactive session agent (keyboard hook + study bar + hotkey).
        if (!SessionLauncher.IsInteractiveProcessRunning("SafeLearnersGuard"))
        {
            if (now - _lastAppLaunchAt > TimeSpan.FromMilliseconds(500))
            {
                _lastAppLaunchAt = now;
                SessionLauncher.Launch(SlConstants.GuardPath, "--session");
                SlLog.Write(SlConstants.GuardLogPath, "Watchdog relaunched session agent");
            }
        }

        // 3. Flexible managed desktop: keep explorer.exe (taskbar, Start, documents) running.
        if (!SessionLauncher.IsInteractiveProcessRunning("explorer"))
        {
            if (now - _lastAppLaunchAt > TimeSpan.FromMilliseconds(500))
            {
                _lastAppLaunchAt = now;
                SessionLauncher.Launch(WindowsPolicies.ExplorerPath);
                SlLog.Write(SlConstants.GuardLogPath, "Watchdog relaunched explorer.exe");
            }
        }

        // 4. Managed study browser (normal window, opened once; student can reopen from the bar).
        var chromePath = _hw.ChromePath;
        if (string.IsNullOrEmpty(chromePath) || !File.Exists(chromePath))
        {
            // Chrome may have been installed after the guard service started.
            chromePath = Hardware.FindChromePath();
            if (!string.IsNullOrEmpty(chromePath))
            {
                _hw.ChromePath = chromePath;
                _hw.ChromeInstalled = true;
                _hw.ChromeVersion = Hardware.GetChromeVersion(chromePath);
                _chromeMissingLogged = false;
            }
        }
        if (string.IsNullOrEmpty(chromePath) || !File.Exists(chromePath))
        {
            if (!_chromeMissingLogged)
            {
                _chromeMissingLogged = true;
                SlLog.Write(SlConstants.GuardLogPath, "Google Chrome is not installed; study browser cannot start");
            }
            return;
        }

        // Background VPN-style engine: Chrome is not forced open. The user
        // browses normally and Chrome Enterprise policy blocks bad sites.
        var openUrlPending = !string.IsNullOrEmpty(state.OpenUrl) && state.OpenUrlId != _lastOpenedUrlId;
        if (openUrlPending)
        {
            var url = state.OpenUrl;
            WindowsPolicies.KillByName("chrome");
            LaunchManagedChrome(chromePath, url);
            _lastOpenedUrlId = state.OpenUrlId;
            _lastLaunchUrl = url;
            _lastChromeLaunchAt = now;
            _lastAppLaunchAt = now;
            SlLog.Write(SlConstants.GuardLogPath, "Admin command: opened URL in Chrome");
        }
    }

    private void LaunchManagedChrome(string chromePath, string url)
    {
        var args = WindowsPolicies.ManagedChromeArguments(url);
        if (!SessionLauncher.Launch(chromePath, args))
            SlLog.Write(SlConstants.GuardLogPath, "Failed to launch managed Chrome");
    }

    private void WriteSyncStatus()
    {
        try
        {
            Directory.CreateDirectory(SlConstants.UiDir);
            var state = _store.State;
            var payload = new
            {
                online = true,
                policy_version = state.PolicyVersion,
                allowed_sites = state.AllowedSites,
                approved_apps = state.ApprovedApps,
                blocked_apps = state.BlockedApps,
                blocked_domains = state.BlockedDomains,
                timer_mode = state.TimerMode,
                timer_elapsed_seconds = state.TimerElapsedSeconds,
                timer_remaining_seconds = state.TimerRemainingSeconds,
                timer_phase = state.TimerPhase,
                is_monitored = state.IsMonitored,
                synced_at = DateTimeOffset.UtcNow.ToString("O"),
            };
            File.WriteAllText(Path.Combine(SlConstants.UiDir, "sync-status.json"),
                JsonSerializer.Serialize(payload));
        }
        catch (Exception ex)
        {
            SlLog.Write(SlConstants.GuardLogPath, "sync-status write failed: " + ex.Message);
        }
    }
}
