using System.Text;
using System.Text.Json;
using Org.BouncyCastle.Crypto.Parameters;
using Org.BouncyCastle.Crypto.Signers;

namespace SafeLearners.Core;

/// <summary>Ed25519 verification of backend-signed envelopes.</summary>
public static class SlSigning
{
    public static byte[] DecodeBase64Url(string value)
    {
        var s = value.Replace('-', '+').Replace('_', '/');
        s += new string('=', (4 - s.Length % 4) % 4);
        return Convert.FromBase64String(s);
    }

    public static byte[] PublicKeyBytes()
    {
        var fromEnv = Environment.GetEnvironmentVariable("SL_PUBLIC_KEY_B64");
        var b64 = string.IsNullOrWhiteSpace(fromEnv) ? SlConstants.EmbeddedPublicKeyB64 : fromEnv!;
        return Convert.FromBase64String(b64);
    }

    /// <summary>Verifies token = b64url(payload_json) . b64url(ed25519_sig).</summary>
    public static bool TryVerifyToken(string? token, out string payloadJson, out string error)
    {
        payloadJson = "";
        error = "";
        if (string.IsNullOrWhiteSpace(token))
        {
            error = "Missing signed token";
            return false;
        }
        var parts = token.Split('.');
        if (parts.Length != 2 || parts[0].Length == 0 || parts[1].Length == 0)
        {
            error = "Malformed signed token";
            return false;
        }
        try
        {
            var payloadBytes = DecodeBase64Url(parts[0]);
            var signature = DecodeBase64Url(parts[1]);
            if (signature.Length != 64)
            {
                error = "Invalid signature length";
                return false;
            }
            var publicKey = new Ed25519PublicKeyParameters(PublicKeyBytes(), 0);
            var verifier = new Ed25519Signer();
            verifier.Init(false, publicKey);
            var signedBytes = Encoding.ASCII.GetBytes(parts[0]);
            verifier.BlockUpdate(signedBytes, 0, signedBytes.Length);
            if (!verifier.VerifySignature(signature))
            {
                error = "Signature verification failed";
                return false;
            }
            payloadJson = Encoding.UTF8.GetString(payloadBytes);
            return true;
        }
        catch (Exception ex)
        {
            error = "Token verification error: " + ex.Message;
            return false;
        }
    }

    public static bool TryReadSnapshot(Envelope? envelope, out StateSnapshot? snapshot, out string error)
    {
        snapshot = null;
        if (envelope == null)
        {
            error = "No snapshot in response";
            return false;
        }
        if (!TryVerifyToken(envelope.Token, out var json, out error))
            return false;
        try
        {
            var doc = JsonSerializer.Deserialize<StateSnapshot>(json);
            if (doc == null || !string.Equals(doc.Purpose, "STATE_SNAPSHOT", StringComparison.Ordinal))
            {
                error = "Unexpected document purpose";
                return false;
            }
            snapshot = doc;
            return true;
        }
        catch (Exception ex)
        {
            error = "Snapshot JSON error: " + ex.Message;
            return false;
        }
    }

    public static bool TryReadOfflineUnlock(string? token, string expectedDeviceId, out OfflineUnlockTicket? ticket, out string error)
    {
        ticket = null;
        if (!TryVerifyToken(token, out var json, out error))
            return false;
        try
        {
            var doc = JsonSerializer.Deserialize<OfflineUnlockTicket>(json);
            if (doc == null || !string.Equals(doc.Purpose, "OFFLINE_UNLOCK", StringComparison.Ordinal))
            {
                error = "This is not an Offline Unlock Ticket";
                return false;
            }
            if (!string.IsNullOrEmpty(expectedDeviceId) && !string.Equals(doc.DeviceId, expectedDeviceId, StringComparison.Ordinal))
            {
                error = "This ticket belongs to a different computer";
                return false;
            }
            if (!DateTimeOffset.TryParse(doc.ExpiresAt, out var expires) || expires <= DateTimeOffset.UtcNow)
            {
                error = "This Offline Unlock Ticket has expired";
                return false;
            }
            if (DateTimeOffset.TryParse(doc.IssuedAt, out var issued) && issued > DateTimeOffset.UtcNow.AddMinutes(10))
            {
                error = "This ticket is not valid yet (check the clock)";
                return false;
            }
            ticket = doc;
            return true;
        }
        catch (Exception ex)
        {
            error = "Ticket JSON error: " + ex.Message;
            return false;
        }
    }
}
