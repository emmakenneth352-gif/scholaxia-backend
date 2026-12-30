using SafeLearners.Core;

namespace SafeLearners.Guard;

/// <summary>
/// Guard-owned state. Encrypted with DPAPI LocalMachine and stored in the
/// SYSTEM-only vault file C:\ProgramData\SafeLearners\vault.dat, so the
/// student cannot forge ACTIVE or UNLOCK.
/// </summary>
public sealed class GuardStateStore
{
    public GuardState State { get; private set; } = new();

    public GuardStateStore()
    {
        Load();
    }

    public void Load()
    {
        if (LocalVault.TryLoadEncrypted<GuardState>(SlConstants.VaultPath, out var loaded) && loaded != null)
        {
            State = loaded;
            return;
        }
        // Upgrade path from the older system\state.vault location.
        if (LocalVault.TryLoadEncrypted<GuardState>(SlConstants.LegacyVaultPath, out var legacy) && legacy != null)
        {
            State = legacy;
            Save();
            return;
        }
        State = new GuardState
        {
            Status = "DEACTIVATED",
            IsActivated = false,
            DeviceUid = Hardware.GetProfile().DeviceUid,
            UpdatedAt = DateTimeOffset.UtcNow.ToString("O"),
        };
    }

    public void Save(bool updateAcl = true)
    {
        State.UpdatedAt = DateTimeOffset.UtcNow.ToString("O");
        try
        {
            LocalVault.SaveEncrypted(SlConstants.VaultPath, State);
            if (!updateAcl) return;
            // The vault contains is_activated, is_monitored, timer progress,
            // blocked apps/domains and allowed sites. Keep it SYSTEM + Administrators only.
            WindowsPolicies.RunHidden("icacls.exe",
                $"\"{SlConstants.VaultPath}\" /inheritance:r /grant:r *S-1-5-18:F *S-1-5-32-544:F", 10000);
        }
        catch (Exception ex)
        {
            SlLog.Write(SlConstants.GuardLogPath, "Vault save failed: " + ex.Message);
        }
    }
}
