using System.Drawing;
using SafeLearners.Core;

namespace SafeLearners.ControlApp;

/// <summary>Admin Offline Unlock dialog (same guard-verified flow as the session agent).</summary>
public sealed class UnlockDialog : Form
{
    private readonly TextBox _ticketBox;
    private readonly TextBox _pinBox;
    private readonly Label _status;
    private readonly Button _unlockButton;

    private static readonly Color Forest = Color.FromArgb(11, 61, 46);
    private static readonly Color Mint = Color.FromArgb(143, 227, 176);

    public UnlockDialog()
    {
        Text = "Safe Learners - Admin Offline Unlock";
        StartPosition = FormStartPosition.CenterParent;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        MinimizeBox = false;
        TopMost = true;
        ClientSize = new Size(600, 520);
        BackColor = Forest;
        ForeColor = Color.White;
        Font = new Font("Segoe UI", 10f);

        Controls.Add(new Label
        {
            Text = "Admin Offline Unlock",
            Font = new Font("Segoe UI", 20f, FontStyle.Bold),
            ForeColor = Color.White,
            AutoSize = true,
            Location = new Point(32, 24),
        });
        Controls.Add(new Label
        {
            Text = "Paste a valid Offline Unlock Ticket OR enter the local Master Recovery PIN.\n" +
                   "Unlocking removes Chrome policies, restores explorer.exe, Task Manager and\n" +
                   "keyboard shortcuts, and sets this computer to DEACTIVATED.",
            Font = new Font("Segoe UI", 9.5f),
            ForeColor = Color.FromArgb(205, 233, 218),
            AutoSize = true,
            Location = new Point(34, 70),
        });
        Controls.Add(new Label
        {
            Text = "Offline Unlock Ticket (signed by your school admin)",
            AutoSize = true,
            Location = new Point(34, 138),
            ForeColor = Mint,
        });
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
        Controls.Add(new Label { Text = "Master Recovery PIN", AutoSize = true, Location = new Point(34, 300), ForeColor = Mint });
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
            ForeColor = Color.White,
            FlatStyle = FlatStyle.Flat,
        };
        cancel.FlatAppearance.BorderColor = Mint;
        cancel.Click += (_, _) => { DialogResult = DialogResult.Cancel; Close(); };
        Controls.Add(cancel);
    }

    private void AttemptUnlock()
    {
        var ticket = _ticketBox.Text.Trim();
        var pin = _pinBox.Text.Trim();
        _status.Text = "";
        _unlockButton.Enabled = false;
        PipeResponse response;
        if (!string.IsNullOrEmpty(ticket))
            response = GuardPipeClient.Send(new PipeRequest { Cmd = PipeCommands.UnlockTicket, Token = ticket });
        else if (!string.IsNullOrEmpty(pin))
            response = GuardPipeClient.Send(new PipeRequest { Cmd = PipeCommands.UnlockPin, Pin = pin });
        else
        {
            _status.Text = "Enter an Offline Unlock Ticket or the Master Recovery PIN.";
            _unlockButton.Enabled = true;
            return;
        }
        _unlockButton.Enabled = true;
        if (response.Ok)
        {
            DialogResult = DialogResult.OK;
            Close();
        }
        else
        {
            _status.Text = response.Error ?? "Unlock failed";
            if (!string.IsNullOrEmpty(pin)) _pinBox.Clear();
        }
    }
}

public sealed class PinDialog : Form
{
    private readonly TextBox _oldBox;
    private readonly TextBox _newBox;
    private readonly TextBox _confirmBox;
    private readonly Label _status;

    public PinDialog(bool hasExistingPin)
    {
        Text = "Safe Learners - Master Recovery PIN";
        StartPosition = FormStartPosition.CenterParent;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        MinimizeBox = false;
        ClientSize = new Size(460, 330);
        BackColor = Color.FromArgb(11, 61, 46);
        ForeColor = Color.White;
        Font = new Font("Segoe UI", 10f);

        Controls.Add(new Label
        {
            Text = hasExistingPin ? "Change Master Recovery PIN" : "Set Master Recovery PIN",
            Font = new Font("Segoe UI", 14f, FontStyle.Bold),
            AutoSize = true,
            Location = new Point(24, 20),
        });
        Controls.Add(new Label
        {
            Text = "This PIN unlocks this computer offline if you lose contact with your admin.\nUse 6 or more digits. Keep it secret.",
            Font = new Font("Segoe UI", 9f),
            ForeColor = Color.FromArgb(205, 233, 218),
            AutoSize = true,
            Location = new Point(24, 58),
        });

        var y = 110;
        _oldBox = new TextBox { Location = new Point(24, y), Width = 400, UseSystemPasswordChar = true };
        if (hasExistingPin)
        {
            Controls.Add(new Label { Text = "Current PIN", AutoSize = true, Location = new Point(24, y - 22) });
            Controls.Add(_oldBox);
            y += 58;
        }
        else
        {
            _oldBox.Visible = false;
        }
        Controls.Add(new Label { Text = "New PIN (6-64 digits)", AutoSize = true, Location = new Point(24, y - 22) });
        _newBox = new TextBox { Location = new Point(24, y), Width = 400, UseSystemPasswordChar = true };
        Controls.Add(_newBox);
        y += 58;
        Controls.Add(new Label { Text = "Confirm new PIN", AutoSize = true, Location = new Point(24, y - 22) });
        _confirmBox = new TextBox { Location = new Point(24, y), Width = 400, UseSystemPasswordChar = true };
        Controls.Add(_confirmBox);
        _status = new Label { AutoSize = false, Location = new Point(24, y + 42), Size = new Size(400, 26), ForeColor = Color.FromArgb(255, 196, 170) };
        Controls.Add(_status);
        var save = new Button
        {
            Text = "Save PIN",
            Location = new Point(24, y + 78),
            Size = new Size(150, 38),
            BackColor = Color.FromArgb(143, 227, 176),
            ForeColor = Color.FromArgb(6, 38, 28),
            FlatStyle = FlatStyle.Flat,
            Font = new Font("Segoe UI", 10f, FontStyle.Bold),
        };
        save.Click += (_, _) =>
        {
            var pin = _newBox.Text.Trim();
            if (!string.Equals(pin, _confirmBox.Text.Trim(), StringComparison.Ordinal))
            {
                _status.Text = "PINs do not match.";
                return;
            }
            if (!RecoveryPin.IsValidFormat(pin))
            {
                _status.Text = "PIN must be 6 to 64 digits.";
                return;
            }
            var response = GuardPipeClient.Send(new PipeRequest
            {
                Cmd = PipeCommands.SetPin,
                OldPin = hasExistingPin ? _oldBox.Text.Trim() : null,
                Pin = pin,
            });
            if (response.Ok)
            {
                MessageBox.Show(this, "Master Recovery PIN saved.", "Safe Learners", MessageBoxButtons.OK, MessageBoxIcon.Information);
                DialogResult = DialogResult.OK;
                Close();
            }
            else
            {
                _status.Text = response.Error ?? "Could not save PIN.";
            }
        };
        Controls.Add(save);
        var cancel = new Button
        {
            Text = "Cancel",
            Location = new Point(188, y + 78),
            Size = new Size(110, 38),
            BackColor = Color.FromArgb(20, 83, 65),
            ForeColor = Color.White,
            FlatStyle = FlatStyle.Flat,
        };
        cancel.Click += (_, _) => { DialogResult = DialogResult.Cancel; Close(); };
        Controls.Add(cancel);
    }
}
