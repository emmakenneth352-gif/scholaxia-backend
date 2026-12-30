using System.Text.Json;
using System.Text.Json.Serialization;

namespace SafeLearners.Core;

public sealed class Envelope
{
    [JsonPropertyName("token")] public string Token { get; set; } = "";
    [JsonPropertyName("alg")] public string Alg { get; set; } = "";
    [JsonPropertyName("kid")] public string Kid { get; set; } = "";
    [JsonPropertyName("public_key_b64")] public string? PublicKeyB64 { get; set; }
}

public sealed class UserInfo
{
    [JsonPropertyName("id")] public string Id { get; set; } = "";
    [JsonPropertyName("full_name")] public string FullName { get; set; } = "";
    [JsonPropertyName("email")] public string Email { get; set; } = "";
    [JsonPropertyName("role")] public string Role { get; set; } = "";
    [JsonPropertyName("email_verified")] public bool EmailVerified { get; set; }
    [JsonPropertyName("consent_monitored")] public bool ConsentMonitored { get; set; }
}

public sealed class RegisterResponse
{
    [JsonPropertyName("message")] public string Message { get; set; } = "";
    [JsonPropertyName("email")] public string Email { get; set; } = "";
    [JsonPropertyName("expires_in")] public int ExpiresIn { get; set; }
    [JsonPropertyName("max_attempts")] public int MaxAttempts { get; set; }
    [JsonPropertyName("dev_otp")] public string? DevOtp { get; set; }
}

public sealed class AuthResponse
{
    [JsonPropertyName("access_token")] public string AccessToken { get; set; } = "";
    [JsonPropertyName("token_type")] public string TokenType { get; set; } = "bearer";
    [JsonPropertyName("expires_in")] public int ExpiresIn { get; set; }
    [JsonPropertyName("refresh_token")] public string RefreshToken { get; set; } = "";
    [JsonPropertyName("user")] public UserInfo User { get; set; } = new();
}

public sealed class DeviceUser
{
    [JsonPropertyName("id")] public string Id { get; set; } = "";
    [JsonPropertyName("full_name")] public string FullName { get; set; } = "";
    [JsonPropertyName("email")] public string Email { get; set; } = "";
    [JsonPropertyName("role")] public string Role { get; set; } = "";
}

public sealed class DeviceInfo
{
    [JsonPropertyName("id")] public string Id { get; set; } = "";
    [JsonPropertyName("device_uid")] public string DeviceUid { get; set; } = "";
    [JsonPropertyName("hostname")] public string Hostname { get; set; } = "";
    [JsonPropertyName("windows_edition")] public string WindowsEdition { get; set; } = "";
    [JsonPropertyName("os_version")] public string OsVersion { get; set; } = "";
    [JsonPropertyName("chrome_installed")] public bool ChromeInstalled { get; set; }
    [JsonPropertyName("chrome_version")] public string ChromeVersion { get; set; } = "";
    [JsonPropertyName("status")] public string Status { get; set; } = "PENDING_ACTIVATION";
    [JsonPropertyName("is_activated")] public bool IsActivated { get; set; }
    [JsonPropertyName("is_monitored")] public bool IsMonitored { get; set; }
    [JsonPropertyName("policy_version")] public int PolicyVersion { get; set; }
    [JsonPropertyName("subscription_status")] public string SubscriptionStatus { get; set; } = "TRIAL";
    [JsonPropertyName("subscription_expires_at")] public string? SubscriptionExpiresAt { get; set; }
    [JsonPropertyName("trial_ends_at")] public string? TrialEndsAt { get; set; }
    [JsonPropertyName("last_seen_at")] public string? LastSeenAt { get; set; }
    [JsonPropertyName("user")] public DeviceUser? User { get; set; }
    [JsonPropertyName("online")] public bool Online { get; set; }
}

public sealed class PlanInfo
{
    [JsonPropertyName("id")] public string Id { get; set; } = "";
    [JsonPropertyName("name")] public string Name { get; set; } = "";
    [JsonPropertyName("description")] public string Description { get; set; } = "";
    [JsonPropertyName("duration_days")] public int DurationDays { get; set; }
    [JsonPropertyName("price_ngn")] public decimal PriceNgn { get; set; }
    [JsonPropertyName("price_display")] public string PriceDisplay { get; set; } = "";
    [JsonPropertyName("trial_days")] public int TrialDays { get; set; }
    [JsonPropertyName("grace_days")] public int GraceDays { get; set; }
    [JsonPropertyName("is_active")] public bool IsActive { get; set; }
}

public sealed class PlanListResponse
{
    [JsonPropertyName("plans")] public List<PlanInfo> Plans { get; set; } = new();
    [JsonPropertyName("currency")] public string Currency { get; set; } = "NGN";
}

public sealed class SubscriptionInfo
{
    [JsonPropertyName("status")] public string Status { get; set; } = "TRIAL";
    [JsonPropertyName("expires_at")] public string? ExpiresAt { get; set; }
    [JsonPropertyName("trial_ends_at")] public string? TrialEndsAt { get; set; }
    [JsonPropertyName("grace_until")] public string? GraceUntil { get; set; }
    [JsonPropertyName("in_grace")] public bool InGrace { get; set; }
    [JsonPropertyName("plan")] public PlanInfo? Plan { get; set; }
}

public sealed class StateSnapshot
{
    [JsonPropertyName("purpose")] public string Purpose { get; set; } = "";
    [JsonPropertyName("device_id")] public string DeviceId { get; set; } = "";
    [JsonPropertyName("device_uid")] public string DeviceUid { get; set; } = "";
    [JsonPropertyName("status")] public string Status { get; set; } = "";
    [JsonPropertyName("is_activated")] public bool IsActivated { get; set; }
    [JsonPropertyName("is_monitored")] public bool IsMonitored { get; set; }
    // Safe UI preview only: shows the monitoring badge + records frames on a
    // non-ACTIVE demo device. Never triggers OS lockdown.
    [JsonPropertyName("preview_mode")] public bool PreviewMode { get; set; }
    [JsonPropertyName("allowed_sites")] public List<string> AllowedSites { get; set; } = new();
    [JsonPropertyName("approved_apps")] public List<string> ApprovedApps { get; set; } = new();
    [JsonPropertyName("blocked_apps")] public List<string> BlockedApps { get; set; } = new();
    [JsonPropertyName("blocked_domains")] public List<string> BlockedDomains { get; set; } = new();
    // Study timer owned by the guard: none | countdown | elapsed.
    [JsonPropertyName("timer_mode")] public string TimerMode { get; set; } = "none";
    [JsonPropertyName("timer_minutes")] public int TimerMinutes { get; set; }
    [JsonPropertyName("study_home_url")] public string StudyHomeUrl { get; set; } = SlConstants.StudyHomeUrl;
    [JsonPropertyName("policy_version")] public int PolicyVersion { get; set; }
    [JsonPropertyName("subscription")] public SubscriptionInfo? Subscription { get; set; }
    [JsonPropertyName("open_url")] public string OpenUrl { get; set; } = "";
    [JsonPropertyName("open_url_id")] public string OpenUrlId { get; set; } = "";
    [JsonPropertyName("power_command")] public string PowerCommand { get; set; } = "";
    [JsonPropertyName("power_command_id")] public string PowerCommandId { get; set; } = "";
    [JsonPropertyName("issued_at")] public string IssuedAt { get; set; } = "";
    [JsonPropertyName("expires_at")] public string ExpiresAt { get; set; } = "";
    [JsonPropertyName("nonce")] public string Nonce { get; set; } = "";
}

public sealed class DeviceResponse
{
    [JsonPropertyName("device")] public DeviceInfo Device { get; set; } = new();
    [JsonPropertyName("snapshot")] public Envelope Snapshot { get; set; } = new();
    [JsonPropertyName("study_home_url")] public string StudyHomeUrl { get; set; } = SlConstants.StudyHomeUrl;
    [JsonPropertyName("payment_domains")] public List<string> PaymentDomains { get; set; } = new();
}

public sealed class PaymentInfo
{
    [JsonPropertyName("id")] public string Id { get; set; } = "";
    [JsonPropertyName("reference")] public string Reference { get; set; } = "";
    [JsonPropertyName("provider")] public string Provider { get; set; } = "";
    [JsonPropertyName("amount_ngn")] public decimal AmountNgn { get; set; }
    [JsonPropertyName("currency")] public string Currency { get; set; } = "NGN";
    [JsonPropertyName("status")] public string Status { get; set; } = "PENDING";
    [JsonPropertyName("checkout_url")] public string? CheckoutUrl { get; set; }
}

public sealed class PaymentInitResponse
{
    [JsonPropertyName("reference")] public string Reference { get; set; } = "";
    [JsonPropertyName("checkout_url")] public string CheckoutUrl { get; set; } = "";
    [JsonPropertyName("provider")] public string Provider { get; set; } = "";
    [JsonPropertyName("amount_ngn")] public decimal AmountNgn { get; set; }
    [JsonPropertyName("currency")] public string Currency { get; set; } = "NGN";
    [JsonPropertyName("plan")] public PlanInfo Plan { get; set; } = new();
    [JsonPropertyName("payment")] public PaymentInfo Payment { get; set; } = new();
    [JsonPropertyName("payment_domains")] public List<string> PaymentDomains { get; set; } = new();
}

public sealed class PaymentVerifyResponse
{
    [JsonPropertyName("status")] public string Status { get; set; } = "PENDING";
    [JsonPropertyName("verified")] public bool Verified { get; set; }
    [JsonPropertyName("payment")] public PaymentInfo Payment { get; set; } = new();
    [JsonPropertyName("receipt")] public Envelope? Receipt { get; set; }
}

public sealed class OfflineUnlockTicket
{
    [JsonPropertyName("purpose")] public string Purpose { get; set; } = "";
    [JsonPropertyName("device_id")] public string DeviceId { get; set; } = "";
    [JsonPropertyName("ticket_id")] public string TicketId { get; set; } = "";
    [JsonPropertyName("issued_by")] public string IssuedBy { get; set; } = "";
    [JsonPropertyName("issued_at")] public string IssuedAt { get; set; } = "";
    [JsonPropertyName("expires_at")] public string ExpiresAt { get; set; } = "";
}

/// <summary>Guard-owned verified state persisted in the DPAPI vault.</summary>
public sealed class GuardState
{
    [JsonPropertyName("status")] public string Status { get; set; } = "DEACTIVATED";
    [JsonPropertyName("is_activated")] public bool IsActivated { get; set; }
    [JsonPropertyName("is_monitored")] public bool IsMonitored { get; set; }
    [JsonPropertyName("device_id")] public string DeviceId { get; set; } = "";
    [JsonPropertyName("device_uid")] public string DeviceUid { get; set; } = "";
    [JsonPropertyName("allowed_sites")] public List<string> AllowedSites { get; set; } = new();
    [JsonPropertyName("approved_apps")] public List<string> ApprovedApps { get; set; } = new();
    [JsonPropertyName("blocked_apps")] public List<string> BlockedApps { get; set; } = new();
    [JsonPropertyName("blocked_domains")] public List<string> BlockedDomains { get; set; } = new();
    // Guard-owned monotonic study timer, encrypted inside the DPAPI vault.
    [JsonPropertyName("timer_mode")] public string TimerMode { get; set; } = "none";
    [JsonPropertyName("timer_target_seconds")] public long TimerTargetSeconds { get; set; }
    [JsonPropertyName("timer_elapsed_seconds")] public long TimerElapsedSeconds { get; set; }
    [JsonPropertyName("timer_remaining_seconds")] public long TimerRemainingSeconds { get; set; }
    [JsonPropertyName("timer_started_utc")] public string TimerStartedUtc { get; set; } = "";
    [JsonPropertyName("timer_last_tick_utc")] public string TimerLastTickUtc { get; set; } = "";
    // idle | running | completed
    [JsonPropertyName("timer_phase")] public string TimerPhase { get; set; } = "idle";
    [JsonPropertyName("policy_version")] public int PolicyVersion { get; set; }
    [JsonPropertyName("subscription_status")] public string SubscriptionStatus { get; set; } = "TRIAL";
    [JsonPropertyName("subscription_plan")] public string? SubscriptionPlan { get; set; }
    [JsonPropertyName("subscription_expires_at")] public string? SubscriptionExpiresAt { get; set; }
    [JsonPropertyName("study_home_url")] public string StudyHomeUrl { get; set; } = SlConstants.StudyHomeUrl;
    [JsonPropertyName("snapshot_token")] public string SnapshotToken { get; set; } = "";
    [JsonPropertyName("issued_at")] public string IssuedAt { get; set; } = "";
    [JsonPropertyName("open_url")] public string OpenUrl { get; set; } = "";
    [JsonPropertyName("open_url_id")] public string OpenUrlId { get; set; } = "";
    [JsonPropertyName("power_command")] public string PowerCommand { get; set; } = "";
    [JsonPropertyName("power_command_id")] public string PowerCommandId { get; set; } = "";
    [JsonPropertyName("local_unlock_at")] public string? LocalUnlockAt { get; set; }
    [JsonPropertyName("used_ticket_ids")] public List<string> UsedTicketIds { get; set; } = new();
    [JsonPropertyName("updated_at")] public string UpdatedAt { get; set; } = "";

    [JsonIgnore] public bool IsLocked => string.Equals(Status, "ACTIVE", StringComparison.OrdinalIgnoreCase) && IsActivated;
}

public static class PipeCommands
{
    public const string Ping = "PING";
    public const string Submit = "SUBMIT";
    public const string GetState = "GET_STATE";
    public const string UnlockTicket = "UNLOCK_TICKET";
    public const string UnlockPin = "UNLOCK_PIN";
    public const string SetPin = "SET_PIN";
    public const string HasPin = "HAS_PIN";
    public const string PaymentSession = "PAYMENT_SESSION";
    public const string ClearPaymentSession = "CLEAR_PAYMENT_SESSION";
    public const string DeactivateLocal = "DEACTIVATE_LOCAL";
    public const string Power = "POWER";
}

public sealed class PipeRequest
{
    [JsonPropertyName("cmd")] public string Cmd { get; set; } = "";
    [JsonPropertyName("token")] public string? Token { get; set; }
    [JsonPropertyName("old_pin")] public string? OldPin { get; set; }
    [JsonPropertyName("pin")] public string? Pin { get; set; }
    [JsonPropertyName("domains")] public List<string>? Domains { get; set; }
    [JsonPropertyName("expires_epoch")] public long ExpiresEpoch { get; set; }
    [JsonPropertyName("action")] public string? Action { get; set; }
}

public sealed class PipeResponse
{
    [JsonPropertyName("ok")] public bool Ok { get; set; }
    [JsonPropertyName("error")] public string? Error { get; set; }
    [JsonPropertyName("status")] public string? Status { get; set; }
    [JsonPropertyName("message")] public string? Message { get; set; }
    [JsonPropertyName("state")] public GuardState? State { get; set; }
    [JsonPropertyName("has_pin")] public bool HasPin { get; set; }
}

public sealed class ApiException : Exception
{
    public int StatusCode { get; }
    public ApiException(string message, int statusCode = 0) : base(message) { StatusCode = statusCode; }
}
