using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace SafeLearners.Core;

/// <summary>Local Master Recovery PIN, stored as PBKDF2-SHA256 (100k iterations).</summary>
public static class RecoveryPin
{
    private sealed class PinRecord
    {
        public string Algorithm { get; set; } = "pbkdf2-sha256";
        public int Iterations { get; set; } = 100_000;
        public string Salt { get; set; } = "";
        public string Hash { get; set; } = "";
    }

    public static bool HasPin(string path = SlConstants.PinPath)
    {
        try { return File.Exists(path) && !string.IsNullOrWhiteSpace(File.ReadAllText(path)); }
        catch { return false; }
    }

    public static bool IsValidFormat(string pin) =>
        pin.Length >= 6 && pin.Length <= 64 && pin.All(char.IsDigit);

    public static void SetPin(string pin, string path = SlConstants.PinPath)
    {
        if (!IsValidFormat(pin)) throw new ArgumentException("PIN must be 6 to 64 digits");
        var salt = RandomNumberGenerator.GetBytes(16);
        var hash = Rfc2898DeriveBytes.Pbkdf2(Encoding.UTF8.GetBytes(pin), salt, 100_000, HashAlgorithmName.SHA256, 32);
        var record = new PinRecord
        {
            Salt = Convert.ToBase64String(salt),
            Hash = Convert.ToBase64String(hash),
        };
        var dir = Path.GetDirectoryName(path);
        if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
        File.WriteAllText(path, JsonSerializer.Serialize(record));
        try
        {
            WindowsPolicies.RunHidden("icacls.exe",
                $"\"{path}\" /inheritance:r /grant:r *S-1-5-18:F *S-1-5-32-544:F", 10000);
        }
        catch { }
    }

    public static bool Verify(string pin, string path = SlConstants.PinPath)
    {
        try
        {
            if (string.IsNullOrEmpty(pin) || !File.Exists(path)) return false;
            var record = JsonSerializer.Deserialize<PinRecord>(File.ReadAllText(path));
            if (record == null || string.IsNullOrWhiteSpace(record.Salt) || string.IsNullOrWhiteSpace(record.Hash)) return false;
            var salt = Convert.FromBase64String(record.Salt);
            var expected = Convert.FromBase64String(record.Hash);
            var actual = Rfc2898DeriveBytes.Pbkdf2(Encoding.UTF8.GetBytes(pin), salt,
                Math.Max(10_000, record.Iterations), HashAlgorithmName.SHA256, expected.Length);
            return CryptographicOperations.FixedTimeEquals(expected, actual);
        }
        catch
        {
            return false;
        }
    }
}
