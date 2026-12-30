using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace SafeLearners.Core;

/// <summary>HTTP client for the Safe Learners MVP API.</summary>
public sealed class SlApiClient
{
    private readonly HttpClient _http;
    private static readonly JsonSerializerOptions JsonOpts = new()
    {
        PropertyNameCaseInsensitive = true,
    };

    public string ApiBaseUrl { get; set; }
    public string DeviceUid { get; set; }
    public string AccessToken { get; private set; } = "";
    public string RefreshToken { get; private set; } = "";
    public UserInfo? User { get; private set; }

    public SlApiClient(string apiBaseUrl, string deviceUid)
    {
        ApiBaseUrl = apiBaseUrl.TrimEnd('/');
        DeviceUid = deviceUid;
        // 90 s covers the Render free-tier wake-up time.
        _http = new HttpClient { Timeout = TimeSpan.FromSeconds(90) };
    }

    /// <summary>
    /// Pick the first reachable backend. SL_API_URL wins when set. Otherwise try
    /// the public Render backend, then the LAN backend, then localhost.
    /// </summary>
    public static string ResolveApiBaseUrl(string? configured = null)
    {
        var explicitUrl = configured ?? Environment.GetEnvironmentVariable("SL_API_URL");
        if (!string.IsNullOrWhiteSpace(explicitUrl)) return explicitUrl.Trim().TrimEnd('/');

        foreach (var candidate in new[] { SlConstants.DefaultApiBaseUrl, SlConstants.LanApiBaseUrl, SlConstants.LocalApiBaseUrl })
        {
            try
            {
                // Render can take several seconds to wake from idle.
                var isCloud = candidate.StartsWith("https://", StringComparison.OrdinalIgnoreCase);
                using var probe = new HttpClient { Timeout = TimeSpan.FromMilliseconds(isCloud ? 20000 : 900) };
                using var resp = probe.GetAsync(candidate.TrimEnd('/') + "/api/sl/keys").GetAwaiter().GetResult();
                if (resp.IsSuccessStatusCode) return candidate;
            }
            catch { }
        }
        return SlConstants.DefaultApiBaseUrl;
    }

    public void SetTokens(string accessToken, string refreshToken, UserInfo? user = null)
    {
        AccessToken = accessToken ?? "";
        RefreshToken = refreshToken ?? "";
        if (user != null) User = user;
    }

    public void ClearSession()
    {
        AccessToken = "";
        RefreshToken = "";
        User = null;
    }

    private HttpRequestMessage Build(HttpMethod method, string path, object? body = null, bool auth = true)
    {
        var req = new HttpRequestMessage(method, ApiBaseUrl + path);
        if (auth && !string.IsNullOrEmpty(AccessToken))
            req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", AccessToken);
        if (!string.IsNullOrEmpty(DeviceUid))
            req.Headers.TryAddWithoutValidation("X-Device-ID", DeviceUid);
        if (body != null)
        {
            if (body is string raw)
                req.Content = new StringContent(raw, Encoding.UTF8, "application/json");
            else
                req.Content = JsonContent.Create(body, options: new JsonSerializerOptions
                {
                    DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
                });
        }
        return req;
    }

    private static async Task<string> ReadErrorAsync(HttpResponseMessage resp)
    {
        try
        {
            var text = await resp.Content.ReadAsStringAsync();
            using var doc = JsonDocument.Parse(text);
            if (doc.RootElement.TryGetProperty("detail", out var detail))
            {
                if (detail.ValueKind == JsonValueKind.String) return detail.GetString() ?? "Request failed";
                return detail.ToString();
            }
            return text.Length > 300 ? text[..300] : text;
        }
        catch
        {
            return $"Request failed ({(int)resp.StatusCode})";
        }
    }

    private async Task<T> SendAsync<T>(HttpMethod method, string path, object? body = null, bool auth = true, bool retryOn401 = true)
    {
        var resp = await _http.SendAsync(Build(method, path, body, auth));
        if (resp.StatusCode == System.Net.HttpStatusCode.Unauthorized && auth && retryOn401 && !string.IsNullOrEmpty(RefreshToken))
        {
            if (await TryRefreshAsync())
            {
                return await SendAsync<T>(method, path, body, auth, retryOn401: false);
            }
        }
        if (!resp.IsSuccessStatusCode)
            throw new ApiException(await ReadErrorAsync(resp), (int)resp.StatusCode);
        var text = await resp.Content.ReadAsStringAsync();
        if (typeof(T) == typeof(string)) return (T)(object)text;
        var result = JsonSerializer.Deserialize<T>(text, JsonOpts);
        if (result == null) throw new ApiException("Empty response from server");
        return result;
    }

    private async Task<bool> TryRefreshAsync()
    {
        try
        {
            var resp = await _http.SendAsync(Build(HttpMethod.Post, "/api/sl/auth/refresh", new { refresh_token = RefreshToken }, auth: false));
            if (!resp.IsSuccessStatusCode) return false;
            var data = JsonSerializer.Deserialize<AuthResponse>(await resp.Content.ReadAsStringAsync(), JsonOpts);
            if (data == null || string.IsNullOrEmpty(data.AccessToken)) return false;
            SetTokens(data.AccessToken, data.RefreshToken, data.User);
            return true;
        }
        catch
        {
            return false;
        }
    }

    // ---------------------------------------------------------------- auth

    public Task<RegisterResponse> RegisterAsync(string fullName, string email, string password, string role, bool consent)
        => SendAsync<RegisterResponse>(HttpMethod.Post, "/api/sl/auth/register",
            new { full_name = fullName, email, password, role, consent_monitored = consent }, auth: false);

    public Task<JsonElement> VerifyOtpAsync(string email, string otp)
        => SendAsync<JsonElement>(HttpMethod.Post, "/api/sl/auth/verify-otp", new { email, otp }, auth: false);

    public Task<RegisterResponse> ResendOtpAsync(string email)
        => SendAsync<RegisterResponse>(HttpMethod.Post, "/api/sl/auth/resend-otp", new { email }, auth: false);

    public async Task<AuthResponse> LoginAsync(string email, string password)
    {
        var data = await SendAsync<AuthResponse>(HttpMethod.Post, "/api/sl/auth/login", new { email, password }, auth: false);
        SetTokens(data.AccessToken, data.RefreshToken, data.User);
        return data;
    }

    public Task<JsonElement> LogoutAsync() => SendAsync<JsonElement>(HttpMethod.Post, "/api/sl/auth/logout", new { });

    // -------------------------------------------------------------- device

    public Task<DeviceResponse> ActivateAsync(string activationCode, HardwareProfile hw)
        => SendAsync<DeviceResponse>(HttpMethod.Post, "/api/sl/device/activate", new
        {
            activation_code = activationCode,
            device_uid = DeviceUid,
            hardware = new
            {
                device_uid = DeviceUid,
                motherboard_uuid = hw.MotherboardUuid,
                cpu_uuid = hw.CpuUuid,
                hostname = hw.Hostname,
                windows_edition = hw.WindowsEdition,
                os_version = hw.OsVersion,
                chrome_version = hw.ChromeVersion,
                chrome_installed = hw.ChromeInstalled,
            },
        });

    public Task<DeviceResponse> GetStatusAsync() => SendAsync<DeviceResponse>(HttpMethod.Get, "/api/sl/device/status");

    public Task<DeviceResponse> HeartbeatAsync(
        HardwareProfile hw,
        string? lastOpenUrlId = null,
        string? localUnlockAt = null,
        List<object>? tamperEvents = null,
        string? lastPowerCommandId = null,
        string? timerMode = null,
        long? timerElapsedSeconds = null,
        long? timerRemainingSeconds = null,
        string? timerPhase = null)
        => SendAsync<DeviceResponse>(HttpMethod.Post, "/api/sl/device/heartbeat", new
        {
            device_uid = DeviceUid,
            hostname = hw.Hostname,
            windows_edition = hw.WindowsEdition,
            os_version = hw.OsVersion,
            chrome_version = hw.ChromeVersion,
            chrome_installed = hw.ChromeInstalled,
            last_open_url_id = lastOpenUrlId,
            local_unlock_at = localUnlockAt,
            tamper_events = tamperEvents,
            last_power_command_id = lastPowerCommandId,
            timer_mode = timerMode,
            timer_elapsed_seconds = timerElapsedSeconds,
            timer_remaining_seconds = timerRemainingSeconds,
            timer_phase = timerPhase,
        });

    public Task<JsonElement> SendTamperAsync(IEnumerable<object> events)
        => SendAsync<JsonElement>(HttpMethod.Post, "/api/sl/device/tamper-logs", new { events });

    public Task<JsonElement> UploadMonitoringFrameAsync(string imageBase64, string source = "primary_screen", string? capturedAt = null)
        => SendAsync<JsonElement>(HttpMethod.Post, "/api/sl/device/monitoring/frame", new
        {
            image_base64 = imageBase64,
            source = source,
            captured_at = capturedAt,
        });

    // --------------------------------------------------------------- plans

    public Task<PlanListResponse> GetPlansAsync() => SendAsync<PlanListResponse>(HttpMethod.Get, "/api/sl/plans", auth: false);

    public Task<PaymentInitResponse> InitializePaymentAsync(string planId, string provider)
        => SendAsync<PaymentInitResponse>(HttpMethod.Post, "/api/payments/initialize", new { plan_id = planId, provider, device_uid = DeviceUid });

    public Task<PaymentVerifyResponse> VerifyPaymentAsync(string reference)
        => SendAsync<PaymentVerifyResponse>(HttpMethod.Get, $"/api/payments/verify/{Uri.EscapeDataString(reference)}");
}
