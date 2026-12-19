using System.Drawing;
using SafeLearners.Core;

namespace SafeLearners.Guard;

/// <summary>
/// Admin Offline Unlock modal. Accepts an Ed25519-signed Offline Unlock Ticket
/// or the local Master Recovery PIN. Always reachable with Ctrl+Shift+Alt+U,
/// even while ACTIVE and offline.
/// </summary>
public sealed class UnlockForm : Form
{
    private readonly TextBox _ticketBox;
    private readonly TextBox _pinBox;
    private readonly Label _status;
    private readonly Button _unlockButton;

    private static readonly Color Forest = Color.FromArgb(11, 61, 46);
    private static readonly Color White = Color.White;
    private static readonly Color Mint = Color.FromArgb(143, 227, 176);

    public UnlockForm(string deviceId)
    {
        Text = "Safe Learners - Admin Offline Unlock";
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        MinimizeBox = false;
        TopMost = true;
        ClientSize = new Size(600, 520);
        BackColor = Forest;
        ForeColor = White;
        Font = new Font("Segoe UI", 10f);

        var title = new Label
        {
            Text = "Admin Offline Unlock",
            Font = new Font("Segoe UI", 20f, FontStyle.Bold),
            ForeColor = White,
            AutoSize = true,
            Location = new Point(32, 24),
        };
        Controls.Add(title);

        var sub = new Label
        {
            Text = "Paste a valid Offline Unlock Ticket OR enter the local Master Recovery PIN.\n" +
                   "Unlocking removes Chrome policies, restores explorer.exe, Task Manager and\n" +
                   "keyboard shortcuts, and sets this computer to DEACTIVATED.",
            Font = new Font("Segoe UI", 9.5f),
            ForeColor = Color.FromArgb(205, 233, 218),
            AutoSize = true,
            Location = new Point(34, 70),
        };
        Controls.Add(sub);

        var ticketLabel = new Label
        {
            Text = "Offline Unlock Ticket (signed by your school admin)",
            AutoSize = true,
            Location = new Point(34, 138),
            ForeColor = Mint,
        };
        Controls.Add(ticketLabel);

        _ticketBox = new TextBox
        {
            Multiline = true,
            ScrollBars = ScrollBars.Vertical,
            Location = new Point(34, 164),
            Size = new Size(532, 120),
            BackColor = Color.White,
            ForeColor = Color.FromArgb(15, 44, 28),
            WordWrap = true,
        };
        Controls.Add(_ticketBox);

        var pinLabel = new Label
        {
            Text = "Master Recovery PIN",
            AutoSize = true,
            Location = new Point(34, 300),
            ForeColor = Mint,
        };
        Controls.Add(pinLabel);

        _pinBox = new TextBox
        {
            Location = new Point(34, 326),
            Size = new Size(250, 30),
            UseSystemPasswordChar = true,
            BackColor = Color.White,
            ForeColor = Color.FromArgb(15, 44, 28),
        };
        Controls.Add(_pinBox);

        _status = new Label
        {
            AutoSize = false,
            Location = new Point(34, 370),
            Size = new Size(532, 46),
            ForeColor = Color.FromArgb(255, 196, 170),
            Font = new Font("Segoe UI", 9.5f),
        };
        Controls.Add(_status);

        _unlockButton = new Button
        {
            Text = "Unlock Computer",
            Location = new Point(34, 430),
            Size = new Size(190, 44),
            BackColor = Mint,
            ForeColor = Color.FromArgb(6, 38, 28),
            FlatStyle = FlatStyle.Flat,
            Font = new Font("Segoe UI", 10.5f, FontStyle.Bold),
        };
        _unlockButton.FlatAppearance.BorderSize = 0;
        _unlockButton.Click += (_, _) => AttemptUnlock();
        Controls.Add(_unlockButton);

        var cancel = new Button
        {
            Text = "Cancel",
            Location = new Point(242, 430),
            Size = new Size(120, 44),
            BackColor = Color.FromArgb(20, 83, 65),
            ForeColor = White,
            FlatStyle = FlatStyle.Flat,
        };
        cancel.FlatAppearance.BorderColor = Color.FromArgb(143, 227, 176);
        cancel.Click += (_, _) => { DialogResult = DialogResult.Cancel; Close(); };
        Controls.Add(cancel);

        var device = new Label
        {
            Text = "Device ID: " + (string.IsNullOrEmpty(deviceId) ? "not activated" : deviceId),
            AutoSize = true,
            Location = new Point(390, 444),
            ForeColor = Color.FromArgb(156, 201, 178),
            Font = new Font("Segoe UI", 8.5f),
        };
        Controls.Add(device);
    }

    private void AttemptUnlock()
    {
        var ticket = _ticketBox.Text.Trim();
        var pin = _pinBox.Text.Trim();
        _status.Text = "";
        _unlockButton.Enabled = false;

        PipeResponse response;
        if (!string.IsNullOrEmpty(ticket))
        {
            response = GuardPipeClient.Send(new PipeRequest { Cmd = PipeCommands.UnlockTicket, Token = ticket });
        }
        else if (!string.IsNullOrEmpty(pin))
        {
            response = GuardPipeClient.Send(new PipeRequest { Cmd = PipeCommands.UnlockPin, Pin = pin });
        }
        else
        {
            _status.Text = "Enter an Offline Unlock Ticket or the Master Recovery PIN.";
            _unlockButton.Enabled = true;
            return;
        }

        _unlockButton.Enabled = true;
        if (response.Ok)
        {
            MessageBox.Show(this, response.Message ?? "Computer unlocked. Safe Learners is now DEACTIVATED.",
                "Admin Offline Unlock", MessageBoxButtons.OK, MessageBoxIcon.Information);
            DialogResult = DialogResult.OK;
            Close();
        }
        else
        {
            _status.Text = response.Error ?? "Unlock failed";
            if (!string.IsNullOrEmpty(pin)) _pinBox.Clear();
        }
    }

    public static bool ShowDialog(string deviceId, bool fromSessionAgent)
    {
        try
        {
            if (!fromSessionAgent)
            {
                using var form = new UnlockForm(deviceId);
                return form.ShowDialog() == DialogResult.OK;
            }
        }
        catch (Exception ex)
        {
            SlLog.Write(SlConstants.GuardLogPath, "Unlock dialog error: " + ex.Message);
        }
        return false;
    }
}
