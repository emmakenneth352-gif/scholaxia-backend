using System.Diagnostics;
using System.Drawing;
using System.Windows.Forms;

namespace SafeLearners.ControlApp;

public sealed partial class MainForm
{
    // Auth state/controls
    private bool _registerMode;
    private bool _showOtp;
    private GradientPanel _authLeft = null!;
    private Panel _authRight = null!, _authPanel = null!;
    private FlowLayoutPanel _authCard = null!, _featuresHost = null!;
    private ShieldIcon _watermark = null!;
    private InfoPill _securePill = null!;
    private TextBox _loginEmail = null!, _loginPassword = null!;
    private TextBox _regName = null!, _regEmail = null!, _regPassword = null!;
    private ComboBox _regRole = null!;
    private CheckBox _regConsent = null!, _rememberChk = null!;
    private TextBox _otpBox = null!;
    private Label _authMessage = null!;
    private Button _authPrimary = null!;

    // Shell
    private Panel _mainPanel = null!, _mainArea = null!, _contentHost = null!, _topbar = null!;
    private GradientPanel _sidebar = null!;
    private FlowLayoutPanel _topRightFlow = null!;
    private Label _pageTitle = null!, _pageSub = null!, _sideName = null!, _sideEmail = null!;
    private InfoPill _subPill = null!;
    private Label _monitorBadge = null!;
    private Label _timerLabel = null!;
    private RoundedButton _openBrowserBtn = null!, _minimizeBtn = null!, _shutdownBtn = null!, _restartBtn = null!;
    private RoundedPanel _toastPanel = null!;
    private Label _bottomStatus = null!;
    private readonly System.Windows.Forms.Timer _toastTimer = new() { Interval = 5500 };
    private readonly Dictionary<string, RoundedButton> _navButtons = new();
    private readonly Dictionary<string, Panel> _views = new();
    private string _currentView = "dashboard";
    private DateTime _lastSync = DateTime.MinValue;
    private bool _hasSynced;

    // Dashboard
    private Label _protPill = null!, _protTitle = null!, _protDesc = null!;
    private ShieldIcon _protShield = null!;
    private Label _rowWindows = null!, _rowMonitor = null!, _rowTamper = null!, _rowOffline = null!;
    private Label _connPill = null!, _connTitle = null!, _connDesc = null!, _connLast = null!, _connPolicy = null!;
    private IconCircle _connIcon = null!;
    private RoundedButton _connCheckBtn = null!;
    private ScoreRing _scoreRing = null!;
    private Label _secPill = null!, _secBrowser = null!, _secFilter = null!, _secApp = null!, _secThreat = null!;
    private Label _sysDevice = null!, _sysOrg = null!, _sysConn = null!, _sysVersion = null!, _sysSync = null!;

    // Account
    private AvatarBadge _accInitials = null!;
    private Label _accName = null!, _accEmail = null!, _accRolePill = null!, _accStatus = null!, _accSubStatus = null!;
    private RoundedButton _signOutBtn = null!, _setPinBtn = null!;

    // Subscription
    private Label _subCardPill = null!, _subHeadline = null!, _subDetail = null!;
    private ComboBox _plansBox = null!, _providerBox = null!;
    private RoundedButton _buyBtn = null!, _verifyPayBtn = null!, _refreshPlansBtn = null!;
    private Label _paymentLabel = null!;

    // This PC
    private Label _pcPill = null!, _pcActTitle = null!, _pcActDesc = null!, _pcDeviceLine = null!;
    private Label _pcTileSoftware = null!, _pcTileMode = null!, _pcTilePolicy = null!, _pcTileServer = null!, _pcTileTicket = null!, _pcTileReports = null!;
    private Label _previewHelpLabel = null!;
    private RoundedButton _previewHelpBtn = null!, _thisPcRefreshBtn = null!;

    // Activate Device
    private Label _actPill = null!, _activationHint = null!;
    private TextBox _codeBox = null!;
    private RoundedButton _activateBtn = null!;

    // ------------------------------------------------------------ helpers

    private static Label Lbl(string text, float size, FontStyle style, Color color, int x = 0, int y = 0) => new()
    {
        Text = text, AutoSize = true, Font = UiTheme.F(size, style), ForeColor = color, BackColor = Color.Transparent,
        Location = new Point(x, y), Margin = new Padding(0),
    };

    private static Label PillText(string text = "") => new()
    {
        Text = text, AutoSize = true, Font = UiTheme.F(7.8f, FontStyle.Bold), BackColor = UiTheme.SoftGreen,
        ForeColor = UiTheme.Forest, Padding = new Padding(9, 4, 9, 4), Margin = new Padding(0),
    };

    private static void StylePill(Label pill, string text, Color back, Color fore)
    {
        pill.Text = text; pill.BackColor = back; pill.ForeColor = fore;
    }

    private static TableLayoutPanel TitleRow(string title, Label pill)
    {
        var row = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 1, BackColor = Color.White, Margin = new Padding(0) };
        row.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100f));
        row.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        var t = new Label
        {
            Text = title, AutoSize = true, Font = UiTheme.F(10.5f, FontStyle.Bold), ForeColor = UiTheme.Ink,
            BackColor = Color.White, Anchor = AnchorStyles.Left, Margin = new Padding(0, 4, 0, 0),
        };
        pill.Anchor = AnchorStyles.Right;
        row.Controls.Add(t, 0, 0);
        row.Controls.Add(pill, 1, 0);
        return row;
    }

    private static Panel StatusRow(string label, out Label value)
    {
        var p = new Panel { Dock = DockStyle.Fill, BackColor = Color.White };
        var l = new Label
        {
            Text = "•  " + label, AutoSize = true, Font = UiTheme.F(8.4f), ForeColor = UiTheme.Ink,
            BackColor = Color.White, Location = new Point(0, 1),
        };
        value = new Label
        {
            Text = "—", AutoSize = false, Font = UiTheme.F(8.4f, FontStyle.Bold), ForeColor = UiTheme.Amber,
            BackColor = Color.White, TextAlign = ContentAlignment.MiddleRight, Dock = DockStyle.Right, Width = 106,
        };
        p.Controls.Add(l);
        p.Controls.Add(value);
        return p;
    }

    private static RoundedPanel StatTile(string caption, out Label value)
    {
        var p = new RoundedPanel
        {
            Dock = DockStyle.Fill, Radius = 12, BackColor = UiTheme.PaleTile, BorderColor = UiTheme.Line,
            BorderWidth = 1, Margin = new Padding(0, 0, 12, 12),
        };
        var cap = new Label
        {
            Text = caption, AutoSize = true, Font = UiTheme.F(7.6f), ForeColor = UiTheme.Muted,
            BackColor = Color.Transparent, Location = new Point(12, 8),
        };
        value = new Label
        {
            Text = "—", AutoSize = false, Font = UiTheme.F(9.2f, FontStyle.Bold), ForeColor = UiTheme.Ink,
            BackColor = Color.Transparent, Location = new Point(12, 27), Size = new Size(200, 22),
            AutoEllipsis = true, TextAlign = ContentAlignment.MiddleLeft,
        };
        p.Controls.Add(cap);
        p.Controls.Add(value);
        return p;
    }

    private static TableLayoutPanel MakeStack(params float[] absoluteRows)
    {
        var t = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = absoluteRows.Length, BackColor = Color.White, Margin = new Padding(0) };
        foreach (var h in absoluteRows)
            t.RowStyles.Add(new RowStyle(h <= 0 ? SizeType.Percent : SizeType.Absolute, h <= 0 ? 100f : h));
        return t;
    }

    private void FillColumn(TableLayoutPanel grid, int rows, int cols, params float[] colWidths)
    {
        grid.ColumnCount = cols;
        grid.RowCount = rows;
        grid.Dock = DockStyle.Fill;
        grid.BackColor = Color.White;
        grid.Margin = new Padding(0);
        foreach (var w in colWidths)
            grid.ColumnStyles.Add(new ColumnStyle(w <= 0 ? SizeType.Percent : SizeType.Absolute, w <= 0 ? 100f : w));
    }

    // ------------------------------------------------------------ auth view

    private void BuildAuthView()
    {
        _authPanel = new Panel { Dock = DockStyle.Fill, BackColor = Color.White, AutoScroll = false };
        Controls.Add(_authPanel);

        _authLeft = new GradientPanel
        {
            ColorLeft = Color.FromArgb(16, 82, 60), ColorRight = Color.FromArgb(6, 38, 28), Angle = 0f,
        };
        _authPanel.Controls.Add(_authLeft);

        var logo = new ShieldIcon { Size = new Size(42, 42), Location = new Point(36, 34), Fill = Color.White, Mark = UiTheme.BrandGreen };
        _authLeft.Controls.Add(logo);
        _authLeft.Controls.Add(Lbl("Safe Learners", 21f, FontStyle.Bold, Color.White, 92, 28));
        _authLeft.Controls.Add(Lbl("Learn Safely. Study Better.", 10f, FontStyle.Regular, UiTheme.Mint, 94, 64));
        _authLeft.Controls.Add(new Panel { BackColor = UiTheme.Mint, Location = new Point(94, 90), Size = new Size(58, 3) });
        var lede = new Label
        {
            Text = "A complete protection and monitoring solution for students.", AutoSize = false, Size = new Size(330, 46),
            Location = new Point(94, 128), Font = UiTheme.F(9.8f), ForeColor = Color.FromArgb(205, 233, 218),
            BackColor = Color.Transparent,
        };
        _authLeft.Controls.Add(lede);

        _watermark = new ShieldIcon { Size = new Size(230, 250), Fill = Color.FromArgb(22, 255, 255, 255), ShowMark = false };
        _authLeft.Controls.Add(_watermark);

        _featuresHost = new FlowLayoutPanel { FlowDirection = FlowDirection.TopDown, WrapContents = false, BackColor = Color.Transparent };
        _authLeft.Controls.Add(_featuresHost);
        var features = new (string Glyph, string Text)[]
        {
            ("\uE72E", "Block Inappropriate Content"),
            ("\uE890", "Monitor Student Activity"),
            ("\uE787", "Enforce Study Schedules"),
            ("\uE8A5", "Get Detailed Reports"),
        };
        foreach (var f in features)
        {
            var row = new Panel { Width = 380, Height = 48, BackColor = Color.Transparent, Margin = new Padding(0) };
            var ic = new IconCircle
            {
                Size = new Size(30, 30), Location = new Point(0, 6), Glyph = f.Glyph, GlyphSize = 9f,
                CircleColor = Color.FromArgb(38, 108, 82), GlyphColor = Color.White,
            };
            row.Controls.Add(ic);
            row.Controls.Add(Lbl(f.Text, 9.2f, FontStyle.Regular, Color.White, 44, 11));
            _featuresHost.Controls.Add(row);
        }

        _authRight = new Panel { BackColor = Color.White, AutoScroll = true };
        _authPanel.Controls.Add(_authRight);

        _securePill = new InfoPill
        {
            Size = new Size(200, 46), Title = "Secure & Trusted", Subtitle = "Your data is protected",
            Glyph = "\uE72E", PillBack = UiTheme.SoftGreen, TitleColor = UiTheme.Forest, SubColor = UiTheme.Muted,
        };
        _authRight.Controls.Add(_securePill);

        _authCard = new FlowLayoutPanel
        {
            FlowDirection = FlowDirection.TopDown, WrapContents = false, AutoSize = true,
            AutoSizeMode = AutoSizeMode.GrowAndShrink, BackColor = Color.White, Padding = new Padding(4),
            Margin = new Padding(0),
        };
        _authRight.Controls.Add(_authCard);
        LayoutAuth();
    }

    private void LayoutAuth()
    {
        if (_authPanel == null || _authLeft == null || _authRight == null) return;
        int w = _authPanel.ClientSize.Width, h = _authPanel.ClientSize.Height;
        if (w <= 0 || h <= 0) return;
        int leftW = Math.Max(400, Math.Min(580, (int)(w * 0.44)));
        if (w < 980) leftW = Math.Max(360, w / 2);
        _authLeft.Bounds = new Rectangle(0, 0, leftW, h);
        _authRight.Bounds = new Rectangle(leftW, 0, Math.Max(10, w - leftW), h);
        if (_watermark != null) _watermark.Location = new Point(Math.Max(16, (leftW - 230) / 2), 232);
        if (_featuresHost != null) _featuresHost.Bounds = new Rectangle(36, Math.Max(500, h - 246), Math.Max(100, leftW - 52), 230);
        if (_authCard != null) _authCard.Location = new Point(Math.Max(20, (_authRight.ClientSize.Width - _authCard.Width) / 2), 42);
        if (_securePill != null) _securePill.Location = new Point(Math.Max(10, _authRight.ClientSize.Width - _securePill.Width - 24), 24);
    }

    private static RoundedPanel AuthInput(string glyph, TextBox box, int width, bool password, out RoundedButton? eye)
    {
        var p = new RoundedPanel
        {
            Width = width, Height = 44, Radius = 9, BackColor = Color.White, BorderColor = Color.FromArgb(206, 221, 213),
            BorderWidth = 1, Margin = new Padding(0),
        };
        var icon = new Label
        {
            Text = glyph, Font = UiTheme.Icon(10.5f), ForeColor = UiTheme.Muted, BackColor = Color.White,
            AutoSize = true, Location = new Point(12, 13),
        };
        box.BorderStyle = BorderStyle.None;
        box.BackColor = Color.White;
        box.ForeColor = UiTheme.Ink;
        box.Font = UiTheme.F(10f);
        box.Location = new Point(36, 12);
        box.Size = new Size(width - 52, 22);
        p.Controls.Add(icon);
        p.Controls.Add(box);
        eye = null;
        if (password)
        {
            box.UseSystemPasswordChar = true;
            box.Width -= 28;
            var eyeBtn = new RoundedButton
            {
                Size = new Size(28, 28), Location = new Point(width - 34, 8), Radius = 14, BackColor = Color.White,
                ForeColor = UiTheme.Muted, Glyph = "\uE7B3", GlyphSize = 10f, GlyphLeft = 7, HoverColor = UiTheme.SoftGreen,
            };
            p.Controls.Add(eyeBtn);
            eye = eyeBtn;
        }
        return p;
    }

    private void RebuildAuth()
    {
        if (_authCard == null) return;
        _authCard.SuspendLayout();
        _authCard.Controls.Clear();
        _authMessage = null!;
        _authPrimary = null!;
        _loginEmail = null!;
        _loginPassword = null!;
        _otpBox = null!;
        _rememberChk = null!;

        const int W = 372;
        string savedEmail = "";
        try { if (File.Exists(RememberPath)) savedEmail = File.ReadAllText(RememberPath).Trim(); } catch { }

        if (_registerMode)
        {
            _authCard.Controls.Add(new Label
            {
                Text = "Create Account", AutoSize = true, Font = UiTheme.F(21f, FontStyle.Bold), ForeColor = UiTheme.Ink,
                BackColor = Color.White, Margin = new Padding(0, 0, 0, 4),
            });
            _authCard.Controls.Add(new Label
            {
                Text = "Set up your Safe Learners account. It takes less than a minute.", AutoSize = false, Size = new Size(W, 32),
                Font = UiTheme.F(9f), ForeColor = UiTheme.Muted, BackColor = Color.White, Margin = new Padding(0, 0, 0, 4),
            });

            _authCard.Controls.Add(FieldLabel("Full Name"));
            _regName = new TextBox { PlaceholderText = "Your full name" };
            _authCard.Controls.Add(AuthInput("\uE77B", _regName, W, false, out _));

            _authCard.Controls.Add(FieldLabel("Email Address"));
            _regEmail = new TextBox { PlaceholderText = "you@school.edu" };
            _authCard.Controls.Add(AuthInput("\uE715", _regEmail, W, false, out _));

            _authCard.Controls.Add(FieldLabel("Password"));
            _regPassword = new TextBox { PlaceholderText = "At least 8 characters" };
            _authCard.Controls.Add(AuthInput("\uE72E", _regPassword, W, true, out var regEye));
            if (regEye != null)
                regEye.Click += (_, _) =>
                {
                    _regPassword.UseSystemPasswordChar = !_regPassword.UseSystemPasswordChar;
                    regEye.ForeColor = _regPassword.UseSystemPasswordChar ? UiTheme.Muted : UiTheme.BrandGreen;
                };

            _authCard.Controls.Add(FieldLabel("Role"));
            var roleBox = new RoundedPanel
            {
                Width = W, Height = 44, Radius = 9, BackColor = Color.White, BorderColor = UiTheme.Line,
                BorderWidth = 1, Margin = new Padding(0),
            };
            _regRole = new ComboBox
            {
                DropDownStyle = ComboBoxStyle.DropDownList, FlatStyle = FlatStyle.Flat, Font = UiTheme.F(9.5f),
                BackColor = Color.White, ForeColor = UiTheme.Ink, Location = new Point(10, 9), Width = W - 22,
            };
            _regRole.Items.AddRange(new object[] { "Student", "Parent", "School" });
            _regRole.SelectedIndex = 0;
            roleBox.Controls.Add(_regRole);
            _authCard.Controls.Add(roleBox);

            _regConsent = new CheckBox
            {
                Text = "I consent to monitored study sessions on this computer.", AutoSize = true,
                ForeColor = UiTheme.Ink, BackColor = Color.White, Font = UiTheme.F(8.5f),
                Margin = new Padding(0, 12, 0, 4),
            };
            _authCard.Controls.Add(_regConsent);

            _authMessage = new Label
            {
                AutoSize = false, Width = W, Height = 40, ForeColor = UiTheme.Coral, Font = UiTheme.F(8.4f),
                BackColor = Color.White, Margin = new Padding(0, 2, 0, 4),
            };
            _authCard.Controls.Add(_authMessage);

            var createBtn = new RoundedButton
            {
                Text = "Create Account & Send Code", Width = W, Height = 44, Radius = 10, UseGradient = true,
                Font = UiTheme.F(10f, FontStyle.Bold), Margin = new Padding(0, 2, 0, 10),
            };
            createBtn.Click += async (_, _) => await RegisterAsync();
            _authPrimary = createBtn;
            _authCard.Controls.Add(createBtn);

            var back = new LinkLabel
            {
                Text = "Already have an account?  Sign In", AutoSize = false, Width = W, Height = 22,
                TextAlign = ContentAlignment.MiddleCenter, LinkColor = UiTheme.Forest, Font = UiTheme.F(8.5f),
                BackColor = Color.White, LinkBehavior = LinkBehavior.HoverUnderline, Margin = new Padding(0, 2, 0, 0),
            };
            back.LinkClicked += (_, _) => { _registerMode = false; _showOtp = false; RebuildAuth(); };
            _authCard.Controls.Add(back);
        }
        else
        {
            _authCard.Controls.Add(new Label
            {
                Text = "Welcome Back!", AutoSize = true, Font = UiTheme.F(21f, FontStyle.Bold), ForeColor = UiTheme.Ink,
                BackColor = Color.White, Margin = new Padding(0, 0, 0, 4),
            });
            _authCard.Controls.Add(new Label
            {
                Text = "Sign in to your Safe Learners account", AutoSize = true, Font = UiTheme.F(9.2f),
                ForeColor = UiTheme.Muted, BackColor = Color.White, Margin = new Padding(0, 0, 0, 10),
            });

            _authCard.Controls.Add(FieldLabel("Email Address"));
            _loginEmail = new TextBox { PlaceholderText = "you@school.edu" };
            _authCard.Controls.Add(AuthInput("\uE715", _loginEmail, W, false, out _));

            _authCard.Controls.Add(FieldLabel("Password"));
            _loginPassword = new TextBox { PlaceholderText = "Enter your password" };
            _authCard.Controls.Add(AuthInput("\uE72E", _loginPassword, W, true, out var eye));
            if (eye != null)
                eye.Click += (_, _) =>
                {
                    _loginPassword.UseSystemPasswordChar = !_loginPassword.UseSystemPasswordChar;
                    eye.ForeColor = _loginPassword.UseSystemPasswordChar ? UiTheme.Muted : UiTheme.BrandGreen;
                };

            var rememberRow = new Panel { Width = W, Height = 26, BackColor = Color.White, Margin = new Padding(0, 8, 0, 2) };
            _rememberChk = new CheckBox
            {
                Text = "Remember Me", AutoSize = true, Font = UiTheme.F(8.6f), ForeColor = UiTheme.Ink,
                BackColor = Color.White, Location = new Point(0, 2),
            };
            if (savedEmail.Length > 0)
            {
                _rememberChk.Checked = true;
                _loginEmail.Text = savedEmail;
            }
            var forgot = new LinkLabel
            {
                Text = "Forgot Password?", AutoSize = true, Font = UiTheme.F(8.4f), LinkColor = UiTheme.Forest,
                BackColor = Color.White, Location = new Point(W - 106, 4), LinkBehavior = LinkBehavior.HoverUnderline,
            };
            forgot.LinkClicked += (_, _) =>
            {
                if (_authMessage != null)
                {
                    _authMessage.ForeColor = UiTheme.Amber;
                    _authMessage.Text = "Ask your school administrator to reset your password.";
                }
            };
            rememberRow.Controls.Add(_rememberChk);
            rememberRow.Controls.Add(forgot);
            _authCard.Controls.Add(rememberRow);

            if (_showOtp)
            {
                _authCard.Controls.Add(FieldLabel("Email Verification Code (6 digits)"));
                var otpRow = new FlowLayoutPanel { Width = W, Height = 46, WrapContents = false, BackColor = Color.White, Margin = new Padding(0, 0, 0, 0) };
                var otpBoxPanel = new RoundedPanel
                {
                    Width = 214, Height = 42, Radius = 9, BackColor = Color.White, BorderColor = UiTheme.Line,
                    BorderWidth = 1, Margin = new Padding(0),
                };
                _otpBox = new TextBox
                {
                    BorderStyle = BorderStyle.None, BackColor = Color.White, ForeColor = UiTheme.Ink,
                    Font = UiTheme.F(13f, FontStyle.Bold), TextAlign = HorizontalAlignment.Center, MaxLength = 6,
                    Location = new Point(14, 9), Size = new Size(186, 24),
                };
                otpBoxPanel.Controls.Add(_otpBox);
                var verifyBtn = new RoundedButton
                {
                    Text = "Verify Email", Width = 148, Height = 42, Radius = 9, BackColor = Color.White,
                    ForeColor = UiTheme.BrandGreen, BorderColor = UiTheme.Line, BorderWidth = 1,
                    HoverColor = UiTheme.SoftGreen, Margin = new Padding(10, 0, 0, 0),
                };
                verifyBtn.Click += async (_, _) => await VerifyOtpAsync();
                otpRow.Controls.Add(otpBoxPanel);
                otpRow.Controls.Add(verifyBtn);
                _authCard.Controls.Add(otpRow);

                var resend = new LinkLabel
                {
                    Text = "Resend verification code", AutoSize = true, Font = UiTheme.F(8.3f),
                    LinkColor = UiTheme.BrandGreen, BackColor = Color.White, Margin = new Padding(0, 6, 0, 2),
                    LinkBehavior = LinkBehavior.HoverUnderline,
                };
                resend.LinkClicked += async (_, _) => await ResendOtpAsync();
                _authCard.Controls.Add(resend);
            }

            _authMessage = new Label
            {
                AutoSize = false, Width = W, Height = 40, ForeColor = UiTheme.Coral, Font = UiTheme.F(8.4f),
                BackColor = Color.White, Margin = new Padding(0, 2, 0, 4),
            };
            _authCard.Controls.Add(_authMessage);

            var loginBtn = new RoundedButton
            {
                Text = "Login", Width = W, Height = 44, Radius = 10, UseGradient = true,
                Font = UiTheme.F(10f, FontStyle.Bold), Margin = new Padding(0, 2, 0, 8),
            };
            loginBtn.Click += async (_, _) => await LoginAsync();
            _authPrimary = loginBtn;
            _authCard.Controls.Add(loginBtn);

            var orRow = new Panel { Width = W, Height = 24, BackColor = Color.White, Margin = new Padding(0, 2, 0, 6) };
            orRow.Paint += (_, pe) =>
            {
                using var pen = new Pen(UiTheme.Line, 1f);
                pe.Graphics.DrawLine(pen, 0, 12, W / 2 - 22, 12);
                pe.Graphics.DrawLine(pen, W / 2 + 22, 12, W, 12);
                TextRenderer.DrawText(pe.Graphics, "OR", UiTheme.F(7.8f, FontStyle.Bold), new Rectangle(W / 2 - 22, 0, 44, 24),
                    UiTheme.Muted, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
            };
            _authCard.Controls.Add(orRow);

            var createBtn = new RoundedButton
            {
                Text = "Create Account", Width = W, Height = 42, Radius = 10, BackColor = Color.White,
                ForeColor = UiTheme.Ink, BorderColor = UiTheme.Line, BorderWidth = 1, HoverColor = UiTheme.SoftGreen,
                Font = UiTheme.F(9.4f, FontStyle.Bold), Margin = new Padding(0, 0, 0, 10),
            };
            createBtn.Click += (_, _) => { _registerMode = true; _showOtp = false; RebuildAuth(); };
            _authCard.Controls.Add(createBtn);

            _authCard.Controls.Add(new Label
            {
                Text = "✓  Protected by Safe Learners Guard", AutoSize = false, Width = W, Height = 22,
                TextAlign = ContentAlignment.MiddleCenter, Font = UiTheme.F(8.2f), ForeColor = UiTheme.Muted,
                BackColor = Color.White, Margin = new Padding(0, 4, 0, 2),
            });

            var links = new LinkLabel
            {
                Text = "Help & Support   ·   Privacy Policy   ·   Terms of Service", AutoSize = false, Width = W,
                Height = 22, TextAlign = ContentAlignment.MiddleCenter, Font = UiTheme.F(7.8f),
                LinkColor = UiTheme.Muted, BackColor = Color.White, LinkBehavior = LinkBehavior.HoverUnderline,
            };
            links.LinkClicked += (_, _) =>
            {
                if (_authMessage != null)
                {
                    _authMessage.ForeColor = UiTheme.Forest;
                    _authMessage.Text = "Contact your school administrator for help and support.";
                }
            };
            _authCard.Controls.Add(links);
        }

        _authCard.ResumeLayout(true);
        _authCard.PerformLayout();
        LayoutAuth();
        try { AcceptButton = _authPrimary; } catch { }
    }

    private static Label FieldLabel(string text) => new()
    {
        Text = text, AutoSize = true, ForeColor = UiTheme.Ink, Font = UiTheme.F(8.7f, FontStyle.Bold),
        BackColor = Color.White, Margin = new Padding(0, 10, 0, 5),
    };

    // ------------------------------------------------------------ main shell

    private void BuildMainShell()
    {
        _mainPanel = new Panel { Dock = DockStyle.Fill, BackColor = UiTheme.Canvas, Visible = false };
        Controls.Add(_mainPanel);
        _mainPanel.Resize += (_, _) => { LayoutMainShell(); LayoutToast(); };

        _sidebar = new GradientPanel
        {
            ColorTop = UiTheme.Forest, ColorBottom = UiTheme.Forest, Angle = 90f,
        };
        _mainPanel.Controls.Add(_sidebar);

        var brandShield = new ShieldIcon { Size = new Size(30, 30), Location = new Point(18, 20), Fill = Color.White, Mark = UiTheme.BrandGreen };
        _sidebar.Controls.Add(brandShield);
        _sidebar.Controls.Add(Lbl("Safe Learners", 13f, FontStyle.Bold, Color.White, 56, 16));
        _sidebar.Controls.Add(Lbl("Learn Safely. Study Better.", 7.6f, FontStyle.Regular, Color.FromArgb(170, 214, 192), 57, 37));

        var userCard = new RoundedPanel
        {
            Location = new Point(14, 76), Size = new Size(208, 60), Radius = 12,
            BackColor = Color.FromArgb(20, 83, 65), BorderColor = Color.FromArgb(34, 104, 82), BorderWidth = 1,
        };
        _sideName = new Label
        {
            Text = "Student", AutoSize = false, Font = UiTheme.F(9.8f, FontStyle.Bold), ForeColor = Color.White,
            BackColor = Color.Transparent, Location = new Point(14, 11), Size = new Size(180, 20),
            AutoEllipsis = true,
        };
        _sideEmail = new Label
        {
            Text = "", AutoSize = false, Font = UiTheme.F(7.8f), ForeColor = Color.FromArgb(185, 221, 203),
            BackColor = Color.Transparent, Location = new Point(14, 33), Size = new Size(180, 18),
            AutoEllipsis = true,
        };
        userCard.Controls.Add(_sideName);
        userCard.Controls.Add(_sideEmail);
        _sidebar.Controls.Add(userCard);
        _sidebar.Controls.Add(Lbl("MENU", 7.2f, FontStyle.Bold, Color.FromArgb(143, 191, 169), 20, 152));

        var nav = new (string Key, string Text, string Glyph)[]
        {
            ("dashboard", "Dashboard", "\uE80F"),
            ("account", "Account", "\uE77B"),
            ("subscription", "Subscription", "\uE8C7"),
            ("thispc", "This PC", "\uE7F8"),
            ("activate", "Activate Device", "\uE192"),
        };
        int y = 174;
        foreach (var item in nav)
        {
            var key = item.Key;
            var btn = new RoundedButton
            {
                Size = new Size(208, 40), Location = new Point(14, y), Radius = 8, Text = item.Text, Glyph = item.Glyph,
                GlyphSize = 9.6f, GlyphLeft = 14, Font = UiTheme.F(9.4f), BackColor = UiTheme.Forest,
                ForeColor = Color.FromArgb(207, 231, 218), HoverColor = UiTheme.ForestMid, TabStop = false,
            };
            btn.Click += (_, _) => ShowView(key);
            _navButtons[key] = btn;
            _sidebar.Controls.Add(btn);
            y += 44;
        }

        var tip = new Label
        {
            Text = "Learning mode is controlled by your school.", Dock = DockStyle.Bottom, Height = 58,
            Padding = new Padding(18, 8, 12, 10), Font = UiTheme.F(7.9f), ForeColor = Color.FromArgb(169, 212, 190),
            BackColor = Color.Transparent, TextAlign = ContentAlignment.MiddleLeft,
        };
        _sidebar.Controls.Add(tip);

        _mainArea = new Panel { BackColor = UiTheme.Canvas };
        _mainPanel.Controls.Add(_mainArea);

        _topbar = new Panel { BackColor = UiTheme.Canvas };
        _mainArea.Controls.Add(_topbar);
        _pageTitle = new Label
        {
            Text = "Welcome Back!", AutoSize = true, Font = UiTheme.F(18.5f, FontStyle.Bold), ForeColor = UiTheme.Ink,
            BackColor = UiTheme.Canvas, Location = new Point(24, 14),
        };
        _pageSub = new Label
        {
            Text = "", AutoSize = true, Font = UiTheme.F(8.8f), ForeColor = UiTheme.Muted, BackColor = UiTheme.Canvas,
            Location = new Point(26, 52),
        };
        _topbar.Controls.Add(_pageTitle);
        _topbar.Controls.Add(_pageSub);

        _topRightFlow = new FlowLayoutPanel
        {
            AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, FlowDirection = FlowDirection.RightToLeft,
            WrapContents = false, BackColor = UiTheme.Canvas, Location = new Point(600, 20),
        };
        var gear = new RoundedButton
        {
            Size = new Size(38, 38), Radius = 19, BackColor = Color.White, ForeColor = UiTheme.Ink,
            BorderColor = UiTheme.Line, BorderWidth = 1, Glyph = "\uE713", GlyphSize = 10f, GlyphLeft = 12,
            HoverColor = UiTheme.SoftGreen, Margin = new Padding(8, 4, 0, 4),
        };
        gear.Click += (_, _) => ShowView("account");
        var bell = new RoundedButton
        {
            Size = new Size(38, 38), Radius = 19, BackColor = Color.White, ForeColor = UiTheme.Ink,
            BorderColor = UiTheme.Line, BorderWidth = 1, Glyph = "\uEA8F", GlyphSize = 10f, GlyphLeft = 12,
            HoverColor = UiTheme.SoftGreen, Margin = new Padding(8, 4, 0, 4),
        };
        bell.Click += (_, _) => SetBottomStatus("No new notifications.", UiTheme.Mint);
        _subPill = new InfoPill { Size = new Size(226, 46), Margin = new Padding(10, 0, 0, 0) };
        _subPill.Click += (_, _) => ShowView("subscription");
        _monitorBadge = new Label
        {
            Text = "●  Monitored Study Session Active", AutoSize = true, BackColor = Color.FromArgb(255, 232, 222),
            ForeColor = Color.FromArgb(178, 70, 40), Font = UiTheme.F(7.8f, FontStyle.Bold),
            Padding = new Padding(9, 7, 9, 7), Margin = new Padding(10, 6, 0, 0), Visible = false,
        };
        _timerLabel = new Label
        {
            Text = "", AutoSize = true, BackColor = UiTheme.Forest, ForeColor = Color.FromArgb(255, 220, 140),
            Font = UiTheme.F(9.2f, FontStyle.Bold), Padding = new Padding(11, 8, 11, 8),
            Margin = new Padding(10, 5, 0, 4), Visible = false,
        };
        _openBrowserBtn = new RoundedButton
        {
            Size = new Size(150, 38), Radius = 9, BackColor = Color.White, ForeColor = UiTheme.BrandGreen,
            BorderColor = UiTheme.Line, BorderWidth = 1, HoverColor = UiTheme.SoftGreen,
            Text = "Open Browser", Glyph = "\uE774", GlyphSize = 9f, GlyphLeft = 12,
            Font = UiTheme.F(8.8f, FontStyle.Bold), Margin = new Padding(8, 5, 0, 4), Visible = false,
        };
        _openBrowserBtn.Click += (_, _) => OpenManagedBrowser();
        _minimizeBtn = new RoundedButton
        {
            Size = new Size(110, 38), Radius = 9, BackColor = Color.White, ForeColor = UiTheme.Ink,
            BorderColor = UiTheme.Line, BorderWidth = 1, HoverColor = UiTheme.SoftGreen,
            Text = "Minimize", Glyph = "\uE921", GlyphSize = 9f, GlyphLeft = 12,
            Font = UiTheme.F(8.8f, FontStyle.Bold), Margin = new Padding(8, 5, 0, 4), Visible = false,
        };
        _minimizeBtn.Click += (_, _) => WindowState = FormWindowState.Minimized;
        _shutdownBtn = new RoundedButton
        {
            Size = new Size(108, 38), Radius = 9, BackColor = Color.White, ForeColor = UiTheme.Ink,
            BorderColor = UiTheme.Line, BorderWidth = 1, HoverColor = UiTheme.SoftGreen,
            Text = "Shut Down", Glyph = "\uE7E8", GlyphSize = 9f, GlyphLeft = 12,
            Font = UiTheme.F(8.8f, FontStyle.Bold), Margin = new Padding(8, 5, 0, 4), Visible = false,
        };
        _shutdownBtn.Click += (_, _) => RequestPower("shutdown");
        _restartBtn = new RoundedButton
        {
            Size = new Size(96, 38), Radius = 9, BackColor = Color.White, ForeColor = UiTheme.Ink,
            BorderColor = UiTheme.Line, BorderWidth = 1, HoverColor = UiTheme.SoftGreen,
            Text = "Restart", Glyph = "\uE72C", GlyphSize = 9f, GlyphLeft = 12,
            Font = UiTheme.F(8.8f, FontStyle.Bold), Margin = new Padding(8, 5, 0, 4), Visible = false,
        };
        _restartBtn.Click += (_, _) => RequestPower("restart");
        _topRightFlow.Controls.Add(gear);
        _topRightFlow.Controls.Add(bell);
        _topRightFlow.Controls.Add(_subPill);
        _topRightFlow.Controls.Add(_monitorBadge);
        _topRightFlow.Controls.Add(_timerLabel);
        _topRightFlow.Controls.Add(_openBrowserBtn);
        _topRightFlow.Controls.Add(_minimizeBtn);
        _topRightFlow.Controls.Add(_shutdownBtn);
        _topRightFlow.Controls.Add(_restartBtn);
        _topRightFlow.SizeChanged += (_, _) => PositionTopRight();
        _topbar.Controls.Add(_topRightFlow);

        _contentHost = new Panel { BackColor = UiTheme.Canvas, Padding = new Padding(22, 8, 22, 18) };
        _mainArea.Controls.Add(_contentHost);

        _toastPanel = new RoundedPanel
        {
            Size = new Size(560, 42), Radius = 12, BackColor = UiTheme.ForestDark, Visible = false,
        };
        _bottomStatus = new Label
        {
            Text = "", AutoSize = false, Font = UiTheme.F(8.6f, FontStyle.Bold), ForeColor = UiTheme.Mint,
            BackColor = Color.Transparent, Location = new Point(16, 11), Size = new Size(528, 20),
            AutoEllipsis = true, TextAlign = ContentAlignment.MiddleLeft,
        };
        _toastPanel.Controls.Add(_bottomStatus);
        _mainArea.Controls.Add(_toastPanel);
        _toastPanel.BringToFront();
        _toastTimer.Tick += (_, _) => { _toastTimer.Stop(); _toastPanel.Visible = false; };

        var dashboard = BuildDashboardView();
        var account = BuildAccountView();
        var subscription = BuildSubscriptionView();
        var thisPc = BuildThisPcView();
        var activate = BuildActivateView();
        _views["dashboard"] = dashboard;
        _views["account"] = account;
        _views["subscription"] = subscription;
        _views["thispc"] = thisPc;
        _views["activate"] = activate;
        foreach (var v in _views.Values)
        {
            v.Visible = false;
            _contentHost.Controls.Add(v);
        }
        _views["dashboard"].Visible = true;
        SetNavState("dashboard");
        LayoutMainShell();
        LayoutToast();
    }

    private void LayoutMainShell()
    {
        if (_mainPanel == null || _sidebar == null || _mainArea == null || _topbar == null || _contentHost == null) return;
        int w = _mainPanel.ClientSize.Width, h = _mainPanel.ClientSize.Height;
        if (w <= 0 || h <= 0) return;
        _sidebar.Bounds = new Rectangle(0, 0, 236, h);
        _mainArea.Bounds = new Rectangle(236, 0, Math.Max(100, w - 236), h);
        _topbar.Bounds = new Rectangle(0, 0, _mainArea.Width, 86);
        _contentHost.Bounds = new Rectangle(0, 86, _mainArea.Width, Math.Max(100, _mainArea.Height - 86));
        PositionTopRight();
    }

    private void PositionTopRight()
    {
        if (_topRightFlow == null || _topbar == null) return;
        _topRightFlow.Left = Math.Max(20, _topbar.Width - _topRightFlow.Width - 14);
        _topRightFlow.Top = 20;
    }

    private void LayoutToast()
    {
        if (_mainArea == null || _toastPanel == null) return;
        _toastPanel.Bounds = new Rectangle(
            Math.Max(12, _mainArea.Width - _toastPanel.Width - 24),
            Math.Max(96, _mainArea.Height - _toastPanel.Height - 16),
            _toastPanel.Width, _toastPanel.Height);
    }

    private void SetBottomStatus(string message, Color color)
    {
        if (_toastPanel == null || _bottomStatus == null) return;
        bool lightText = color.GetBrightness() > 0.55f;
        if (lightText)
        {
            _toastPanel.BackColor = UiTheme.ForestDark;
            _bottomStatus.ForeColor = color;
        }
        else
        {
            _toastPanel.BackColor = color == UiTheme.Coral ? UiTheme.CoralSoft : UiTheme.AmberBg;
            _bottomStatus.ForeColor = color;
        }
        _bottomStatus.Text = message;
        _toastPanel.Visible = true;
        _toastPanel.BringToFront();
        _toastTimer.Stop();
        _toastTimer.Start();
    }

    private void SetNavState(params string[] activeKeys)
    {
        foreach (var kv in _navButtons)
        {
            bool active = activeKeys.Contains(kv.Key);
            var b = kv.Value;
            if (active)
            {
                b.BackColor = UiTheme.BrandGreen;
                b.ForeColor = Color.White;
                b.HoverColor = UiTheme.BrandGreenDark;
                b.Font = UiTheme.F(9.5f, FontStyle.Bold);
            }
            else
            {
                b.BackColor = UiTheme.Forest;
                b.ForeColor = Color.FromArgb(207, 231, 218);
                b.HoverColor = UiTheme.ForestMid;
                b.Font = UiTheme.F(9.4f);
            }
            b.Invalidate();
        }
    }

    private void ShowView(string key)
    {
        if (!_views.ContainsKey(key)) return;
        _currentView = key;
        foreach (var kv in _views) kv.Value.Visible = kv.Key == key;
        SetNavState(key);
        RefreshAllUi();
    }

    // ------------------------------------------------------------ dashboard

    private Panel BuildDashboardView()
    {
        var view = new Panel { Dock = DockStyle.Fill, BackColor = UiTheme.Canvas };
        var table = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 12, RowCount = 3, BackColor = UiTheme.Canvas, Margin = new Padding(0) };
        for (int i = 0; i < 12; i++) table.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100f / 12f));
        table.RowStyles.Add(new RowStyle(SizeType.Absolute, 258f));
        table.RowStyles.Add(new RowStyle(SizeType.Absolute, 222f));
        table.RowStyles.Add(new RowStyle(SizeType.Percent, 100f));

        // Protection Status
        var protCard = new RoundedPanel
        {
            Radius = 16, BackColor = Color.White, BorderColor = UiTheme.Line, BorderWidth = 1,
            Margin = new Padding(0, 0, 12, 12), Padding = new Padding(18, 10, 18, 10), Dock = DockStyle.Fill,
        };
        var protStack = MakeStack(34f, 0f);
        _protPill = PillText("Not Installed");
        protStack.Controls.Add(TitleRow("Protection Status", _protPill), 0, 0);

        var protBody = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 1, BackColor = Color.White, Margin = new Padding(0) };
        protBody.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 126f));
        protBody.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100f));
        var shieldBox = new Panel { Dock = DockStyle.Fill, BackColor = Color.White };
        _protShield = new ShieldIcon
        {
            Size = new Size(110, 122), Location = new Point(0, 8),
            Fill = UiTheme.Mix(UiTheme.SoftGreen, UiTheme.Muted, 0.25f), Mark = Color.White, Warning = true,
        };
        shieldBox.Controls.Add(_protShield);
        protBody.Controls.Add(shieldBox, 0, 0);

        var protInfo = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 6, BackColor = Color.White, Margin = new Padding(0) };
        protInfo.RowStyles.Add(new RowStyle(SizeType.Absolute, 32f));
        protInfo.RowStyles.Add(new RowStyle(SizeType.Absolute, 42f));
        for (int i = 0; i < 4; i++) protInfo.RowStyles.Add(new RowStyle(SizeType.Absolute, 23f));
        _protTitle = new Label
        {
            Dock = DockStyle.Fill, Text = "This PC is not protected yet", AutoSize = false,
            Font = UiTheme.F(10.5f, FontStyle.Bold), ForeColor = UiTheme.Ink, BackColor = Color.White,
            TextAlign = ContentAlignment.MiddleLeft,
        };
        _protDesc = new Label
        {
            Dock = DockStyle.Fill, Text = "", AutoSize = false, Font = UiTheme.F(8.2f), ForeColor = UiTheme.Muted,
            BackColor = Color.White,
        };
        protInfo.Controls.Add(_protTitle, 0, 0);
        protInfo.Controls.Add(_protDesc, 0, 1);
        protInfo.Controls.Add(StatusRow("Windows Restrictions", out _rowWindows), 0, 2);
        protInfo.Controls.Add(StatusRow("Monitoring Service", out _rowMonitor), 0, 3);
        protInfo.Controls.Add(StatusRow("Tamper Protection", out _rowTamper), 0, 4);
        protInfo.Controls.Add(StatusRow("Offline Protection", out _rowOffline), 0, 5);
        protBody.Controls.Add(protInfo, 1, 0);
        protStack.Controls.Add(protBody, 0, 1);
        protCard.Controls.Add(protStack);
        table.Controls.Add(protCard, 0, 0);
        table.SetColumnSpan(protCard, 7);

        // School Connection
        var connCard = new RoundedPanel
        {
            Radius = 16, BackColor = Color.White, BorderColor = UiTheme.Line, BorderWidth = 1,
            Margin = new Padding(0, 0, 0, 12), Padding = new Padding(18, 10, 18, 10), Dock = DockStyle.Fill,
        };
        var connStack = MakeStack(34f, 18f, 0f, 42f, 26f);
        _connPill = PillText("Service Missing");
        connStack.Controls.Add(TitleRow("School Connection", _connPill), 0, 0);
        var connLbl = new Label
        {
            Text = "CONNECTION STATUS", AutoSize = true, Font = UiTheme.F(7.2f, FontStyle.Bold), ForeColor = UiTheme.Muted,
            BackColor = Color.White, Anchor = AnchorStyles.Left, Margin = new Padding(0, 2, 0, 0),
        };
        connStack.Controls.Add(connLbl, 0, 1);

        var connBody = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 1, BackColor = Color.White, Margin = new Padding(0) };
        connBody.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 82f));
        connBody.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100f));
        var connIconBox = new Panel { Dock = DockStyle.Fill, BackColor = Color.White };
        _connIcon = new IconCircle
        {
            Size = new Size(64, 64), Location = new Point(2, 8), Glyph = "\uE7BA", GlyphSize = 15f,
            CircleColor = Color.FromArgb(244, 247, 245), GlyphColor = UiTheme.Muted, RingColor = UiTheme.Line,
        };
        connIconBox.Controls.Add(_connIcon);
        connBody.Controls.Add(connIconBox, 0, 0);
        var connText = MakeStack(24f, 0f);
        _connTitle = new Label
        {
            Dock = DockStyle.Fill, Text = "Not connected", AutoSize = false, Font = UiTheme.F(9.8f, FontStyle.Bold),
            ForeColor = UiTheme.Ink, BackColor = Color.White, TextAlign = ContentAlignment.MiddleLeft,
        };
        _connDesc = new Label
        {
            Dock = DockStyle.Fill, Text = "", AutoSize = false, Font = UiTheme.F(8f), ForeColor = UiTheme.Muted,
            BackColor = Color.White,
        };
        connText.Controls.Add(_connTitle, 0, 0);
        connText.Controls.Add(_connDesc, 0, 1);
        connBody.Controls.Add(connText, 1, 0);
        connStack.Controls.Add(connBody, 0, 2);

        _connCheckBtn = new RoundedButton
        {
            Text = "Check connection", Dock = DockStyle.Fill, Radius = 9, UseGradient = true,
            Font = UiTheme.F(9.2f, FontStyle.Bold), Margin = new Padding(0, 4, 0, 4),
        };
        _connCheckBtn.Click += async (_, _) => await CheckConnectionAsync();
        connStack.Controls.Add(_connCheckBtn, 0, 3);

        var connFoot = new Panel { Dock = DockStyle.Fill, BackColor = Color.White };
        _connLast = new Label { Text = "Last checked: —", AutoSize = true, Font = UiTheme.F(7.5f), ForeColor = UiTheme.Muted, BackColor = Color.White, Dock = DockStyle.Left };
        _connPolicy = new Label { Text = "Policy —", AutoSize = true, Font = UiTheme.F(7.5f), ForeColor = UiTheme.Muted, BackColor = Color.White, Dock = DockStyle.Right };
        connFoot.Controls.Add(_connLast);
        connFoot.Controls.Add(_connPolicy);
        connStack.Controls.Add(connFoot, 0, 4);
        connCard.Controls.Add(connStack);
        table.Controls.Add(connCard, 7, 0);
        table.SetColumnSpan(connCard, 5);

        // Security Overview
        var secCard = new RoundedPanel
        {
            Radius = 16, BackColor = Color.White, BorderColor = UiTheme.Line, BorderWidth = 1,
            Margin = new Padding(0, 0, 12, 0), Padding = new Padding(16, 10, 16, 10), Dock = DockStyle.Fill,
        };
        var secStack = MakeStack(28f, 0f, 30f);
        var secTitle = new Label
        {
            Text = "Security Overview", AutoSize = true, Font = UiTheme.F(10.2f, FontStyle.Bold), ForeColor = UiTheme.Ink,
            BackColor = Color.White, Anchor = AnchorStyles.Left, Margin = new Padding(0, 2, 0, 0),
        };
        secStack.Controls.Add(secTitle, 0, 0);
        var secBody = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 1, BackColor = Color.White, Margin = new Padding(0) };
        secBody.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 104f));
        secBody.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100f));
        _scoreRing = new ScoreRing { Size = new Size(96, 96), Anchor = AnchorStyles.None };
        secBody.Controls.Add(_scoreRing, 0, 0);
        var secList = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 4, BackColor = Color.White, Margin = new Padding(0) };
        for (int i = 0; i < 4; i++) secList.RowStyles.Add(new RowStyle(SizeType.Percent, 25f));
        _secBrowser = SecItem("Browser Control");
        _secFilter = SecItem("Website Filter");
        _secApp = SecItem("Application Control");
        _secThreat = SecItem("Threat Protection");
        secList.Controls.Add(_secBrowser, 0, 0);
        secList.Controls.Add(_secFilter, 0, 1);
        secList.Controls.Add(_secApp, 0, 2);
        secList.Controls.Add(_secThreat, 0, 3);
        secBody.Controls.Add(secList, 1, 0);
        secStack.Controls.Add(secBody, 0, 1);
        _secPill = new Label
        {
            Dock = DockStyle.Fill, Text = "", TextAlign = ContentAlignment.MiddleCenter, Font = UiTheme.F(7.8f, FontStyle.Bold),
            BackColor = UiTheme.AmberBg, ForeColor = UiTheme.Amber, Margin = new Padding(0, 4, 0, 0),
        };
        secStack.Controls.Add(_secPill, 0, 2);
        secCard.Controls.Add(secStack);
        table.Controls.Add(secCard, 0, 1);
        table.SetColumnSpan(secCard, 6);

        // System Information
        var sysCard = new RoundedPanel
        {
            Radius = 16, BackColor = Color.White, BorderColor = UiTheme.Line, BorderWidth = 1,
            Margin = new Padding(0), Padding = new Padding(16, 10, 16, 12), Dock = DockStyle.Fill,
        };
        var sysStack = MakeStack(28f, 0f, 36f);
        var sysTitle = new Panel { Dock = DockStyle.Fill, BackColor = Color.White };
        sysTitle.Controls.Add(new Label
        {
            Text = "System Information", AutoSize = true, Font = UiTheme.F(10.2f, FontStyle.Bold), ForeColor = UiTheme.Ink,
            BackColor = Color.White, Location = new Point(0, 2),
        });
        sysTitle.Controls.Add(new Label
        {
            Text = "\uE946", AutoSize = true, Font = UiTheme.Icon(9.2f), ForeColor = UiTheme.Muted,
            BackColor = Color.White, Dock = DockStyle.Right, Padding = new Padding(0, 4, 2, 0),
        });
        sysStack.Controls.Add(sysTitle, 0, 0);
        var sysGrid = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 5, BackColor = Color.White, Margin = new Padding(0) };
        sysGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 52f));
        sysGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 48f));
        for (int i = 0; i < 5; i++) sysGrid.RowStyles.Add(new RowStyle(SizeType.Percent, 20f));
        AddInfoRow(sysGrid, 0, "Device ID", out _sysDevice);
        AddInfoRow(sysGrid, 1, "Organization", out _sysOrg);
        AddInfoRow(sysGrid, 2, "Connection", out _sysConn);
        AddInfoRow(sysGrid, 3, "Version", out _sysVersion);
        AddInfoRow(sysGrid, 4, "Last Sync", out _sysSync);
        sysStack.Controls.Add(sysGrid, 0, 1);
        _sysRefresh = new RoundedButton
        {
            Text = "Refresh status", Dock = DockStyle.Fill, Radius = 9, BackColor = Color.White, ForeColor = UiTheme.Ink,
            BorderColor = UiTheme.Line, BorderWidth = 1, HoverColor = UiTheme.SoftGreen, Font = UiTheme.F(8.8f, FontStyle.Bold),
            Margin = new Padding(0, 4, 0, 0),
        };
        _sysRefresh.Click += async (_, _) => await RefreshStatusAsync();
        sysStack.Controls.Add(_sysRefresh, 0, 2);
        sysCard.Controls.Add(sysStack);
        table.Controls.Add(sysCard, 6, 1);
        table.SetColumnSpan(sysCard, 6);

        view.Controls.Add(table);
        return view;
    }

    private RoundedButton _sysRefresh = null!;

    private static Label SecItem(string text) => new()
    {
        Text = "△  " + text, Dock = DockStyle.Fill, AutoSize = false, Font = UiTheme.F(8.2f), ForeColor = UiTheme.Ink,
        BackColor = Color.White, TextAlign = ContentAlignment.MiddleLeft,
    };

    private static void AddInfoRow(TableLayoutPanel grid, int row, string key, out Label value)
    {
        var k = new Label
        {
            Text = key, Dock = DockStyle.Fill, AutoSize = false, Font = UiTheme.F(8.2f), ForeColor = UiTheme.Muted,
            BackColor = Color.White, TextAlign = ContentAlignment.MiddleLeft,
        };
        value = new Label
        {
            Text = "—", Dock = DockStyle.Fill, AutoSize = false, Font = UiTheme.F(8.2f, FontStyle.Bold), ForeColor = UiTheme.Ink,
            BackColor = Color.White, TextAlign = ContentAlignment.MiddleRight, AutoEllipsis = true,
        };
        grid.Controls.Add(k, 0, row);
        grid.Controls.Add(value, 1, row);
    }

    // ------------------------------------------------------------ account view

    private Panel BuildAccountView()
    {
        var view = new Panel { Dock = DockStyle.Fill, BackColor = UiTheme.Canvas };
        var card = new RoundedPanel
        {
            Radius = 16, BackColor = Color.White, BorderColor = UiTheme.Line, BorderWidth = 1, Dock = DockStyle.Top,
            Height = 440, Padding = new Padding(26, 20, 26, 18),
        };
        var stack = MakeStack(112f, 78f, 54f, 0f);
        var header = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 1, BackColor = Color.White, Margin = new Padding(0) };
        header.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 108f));
        header.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100f));
        _accInitials = new AvatarBadge { Size = new Size(84, 84), Anchor = AnchorStyles.Left | AnchorStyles.Top, Margin = new Padding(0, 6, 0, 0) };
        header.Controls.Add(_accInitials, 0, 0);
        var headInfo = MakeStack(20f, 32f, 22f, 26f);
        headInfo.Controls.Add(new Label { Text = "Your Safe Learners account", Dock = DockStyle.Fill, Font = UiTheme.F(8.2f), ForeColor = UiTheme.Muted, BackColor = Color.White, TextAlign = ContentAlignment.MiddleLeft }, 0, 0);
        _accName = new Label { Text = "Student", Dock = DockStyle.Fill, Font = UiTheme.F(17f, FontStyle.Bold), ForeColor = UiTheme.Ink, BackColor = Color.White, TextAlign = ContentAlignment.MiddleLeft };
        headInfo.Controls.Add(_accName, 0, 1);
        _accEmail = new Label { Text = "", Dock = DockStyle.Fill, Font = UiTheme.F(9f), ForeColor = UiTheme.Muted, BackColor = Color.White, TextAlign = ContentAlignment.MiddleLeft };
        headInfo.Controls.Add(_accEmail, 0, 2);
        _accRolePill = PillText("Student");
        _accRolePill.Dock = DockStyle.Left;
        _accRolePill.TextAlign = ContentAlignment.MiddleCenter;
        _accRolePill.AutoSize = false;
        _accRolePill.Width = 100;
        _accRolePill.Height = 24;
        _accRolePill.Padding = new Padding(10, 0, 10, 0);
        headInfo.Controls.Add(_accRolePill, 0, 3);
        header.Controls.Add(headInfo, 1, 0);
        stack.Controls.Add(header, 0, 0);

        var facts = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 1, BackColor = Color.White, Margin = new Padding(0, 12, 0, 8) };
        facts.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 50f));
        facts.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 50f));
        _accStatus = MakeFact(facts, 0, "Device status", "Not activated");
        _accSubStatus = MakeFact(facts, 1, "Subscription status", "Not active");
        stack.Controls.Add(facts, 0, 1);

        var buttons = new FlowLayoutPanel { Dock = DockStyle.Fill, BackColor = Color.White, WrapContents = false, Margin = new Padding(0) };
        var manage = new RoundedButton { Text = "Manage Subscription", Width = 192, Height = 40, Radius = 9, UseGradient = true, Font = UiTheme.F(9.2f, FontStyle.Bold), Margin = new Padding(0, 4, 10, 0) };
        manage.Click += (_, _) => ShowView("subscription");
        _setPinBtn = new RoundedButton
        {
            Text = "Set Master Recovery PIN", Width = 210, Height = 40, Radius = 9, BackColor = Color.White, ForeColor = UiTheme.Ink,
            BorderColor = UiTheme.Line, BorderWidth = 1, HoverColor = UiTheme.SoftGreen, Font = UiTheme.F(8.8f, FontStyle.Bold),
            Margin = new Padding(0, 4, 10, 0),
        };
        _setPinBtn.Click += (_, _) => OpenPinDialog();
        _signOutBtn = new RoundedButton
        {
            Text = "Sign Out", Width = 124, Height = 40, Radius = 9, BackColor = Color.White, ForeColor = UiTheme.Coral,
            BorderColor = Color.FromArgb(245, 214, 208), BorderWidth = 1, HoverColor = UiTheme.CoralSoft,
            Font = UiTheme.F(8.8f, FontStyle.Bold), Margin = new Padding(0, 4, 10, 0),
        };
        _signOutBtn.Click += async (_, _) => await LogoutAsync();
        buttons.Controls.Add(manage);
        buttons.Controls.Add(_setPinBtn);
        buttons.Controls.Add(_signOutBtn);
        stack.Controls.Add(buttons, 0, 2);

        var foot = new FlowLayoutPanel { Dock = DockStyle.Fill, BackColor = Color.White, WrapContents = false, Margin = new Padding(0) };
        var unlockLink = new RoundedButton
        {
            Text = "Admin Offline Unlock  (Ctrl + Shift + Alt + U)", Width = 360, Height = 34, Radius = 8,
            BackColor = Color.White, ForeColor = UiTheme.Forest, Glyph = "\uE192", GlyphSize = 9f, GlyphLeft = 6,
            HoverColor = UiTheme.SoftGreen, Font = UiTheme.F(8.6f, FontStyle.Bold), Margin = new Padding(0, 8, 0, 0),
        };
        unlockLink.Click += (_, _) => OpenUnlockDialog();
        foot.Controls.Add(unlockLink);
        stack.Controls.Add(foot, 0, 3);

        card.Controls.Add(stack);
        view.Controls.Add(card);
        return view;
    }

    private static Label MakeFact(TableLayoutPanel grid, int col, string caption, string initial)
    {
        var p = new RoundedPanel
        {
            Dock = DockStyle.Fill, Radius = 12, BackColor = UiTheme.PaleTile, BorderColor = UiTheme.Line,
            BorderWidth = 1, Margin = new Padding(0, 0, col == 0 ? 12 : 0, 8),
        };
        p.Controls.Add(new Label { Text = caption, AutoSize = true, Font = UiTheme.F(7.8f), ForeColor = UiTheme.Muted, BackColor = Color.Transparent, Location = new Point(14, 12) });
        var value = new Label
        {
            Text = initial, AutoSize = false, Font = UiTheme.F(10.5f, FontStyle.Bold), ForeColor = UiTheme.Ink,
            BackColor = Color.Transparent, Location = new Point(14, 34), Size = new Size(320, 24), AutoEllipsis = true,
        };
        p.Controls.Add(value);
        grid.Controls.Add(p, col, 0);
        return value;
    }

    // -------------------------------------------------------- subscription view

    private Panel BuildSubscriptionView()
    {
        var view = new Panel { Dock = DockStyle.Fill, BackColor = UiTheme.Canvas };
        var card = new RoundedPanel
        {
            Radius = 16, BackColor = Color.White, BorderColor = UiTheme.Line, BorderWidth = 1, Dock = DockStyle.Top,
            Height = 420, Padding = new Padding(26, 18, 26, 18),
        };
        var stack = MakeStack(34f, 42f, 34f, 46f, 46f, 22f, 0f);
        _subCardPill = PillText("Not active");
        stack.Controls.Add(TitleRow("Scholaxia subscription", _subCardPill), 0, 0);
        _subHeadline = new Label { Dock = DockStyle.Fill, Text = "No active subscription", Font = UiTheme.F(16.5f, FontStyle.Bold), ForeColor = UiTheme.Ink, BackColor = Color.White, TextAlign = ContentAlignment.MiddleLeft };
        stack.Controls.Add(_subHeadline, 0, 1);
        _subDetail = new Label { Dock = DockStyle.Fill, Text = "", Font = UiTheme.F(9f), ForeColor = UiTheme.Muted, BackColor = Color.White, TextAlign = ContentAlignment.MiddleLeft };
        stack.Controls.Add(_subDetail, 0, 2);

        var planRow = new FlowLayoutPanel { Dock = DockStyle.Fill, BackColor = Color.White, WrapContents = false, Margin = new Padding(0) };
        _plansBox = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, FlatStyle = FlatStyle.Flat, Font = UiTheme.F(9f), Width = 280, Margin = new Padding(0, 8, 10, 0) };
        _providerBox = new ComboBox { DropDownStyle = ComboBoxStyle.DropDownList, FlatStyle = FlatStyle.Flat, Font = UiTheme.F(9f), Width = 124, Margin = new Padding(0, 8, 10, 0) };
        _providerBox.Items.AddRange(new object[] { "Paystack", "Flutterwave" });
        _providerBox.SelectedIndex = 0;
        _refreshPlansBtn = new RoundedButton
        {
            Text = "Refresh", Width = 108, Height = 36, Radius = 9, BackColor = Color.White, ForeColor = UiTheme.Ink,
            BorderColor = UiTheme.Line, BorderWidth = 1, HoverColor = UiTheme.SoftGreen, Font = UiTheme.F(8.8f, FontStyle.Bold),
            Margin = new Padding(0, 4, 0, 0),
        };
        _refreshPlansBtn.Click += async (_, _) => await RefreshPlansAsync();
        planRow.Controls.Add(_plansBox);
        planRow.Controls.Add(_providerBox);
        planRow.Controls.Add(_refreshPlansBtn);
        stack.Controls.Add(planRow, 0, 3);

        var payRow = new FlowLayoutPanel { Dock = DockStyle.Fill, BackColor = Color.White, WrapContents = false, Margin = new Padding(0) };
        _buyBtn = new RoundedButton { Text = "Activate or renew", Width = 178, Height = 40, Radius = 9, UseGradient = true, Font = UiTheme.F(9.2f, FontStyle.Bold), Margin = new Padding(0, 3, 10, 0) };
        _buyBtn.Click += async (_, _) => await StartPurchaseAsync();
        _verifyPayBtn = new RoundedButton
        {
            Text = "I've Paid — Verify Payment", Width = 216, Height = 40, Radius = 9, BackColor = Color.White, ForeColor = UiTheme.Ink,
            BorderColor = UiTheme.Line, BorderWidth = 1, HoverColor = UiTheme.SoftGreen, Font = UiTheme.F(8.8f, FontStyle.Bold),
            Margin = new Padding(0, 3, 0, 0),
        };
        _verifyPayBtn.Click += async (_, _) => await VerifyPaymentAsync(userInitiated: true);
        payRow.Controls.Add(_buyBtn);
        payRow.Controls.Add(_verifyPayBtn);
        stack.Controls.Add(payRow, 0, 4);

        stack.Controls.Add(new Label
        {
            Dock = DockStyle.Fill, Text = "Plans are priced in Nigerian Naira (₦). Payment opens in an isolated window; only payment domains are available while checkout is open.",
            Font = UiTheme.F(8.1f), ForeColor = UiTheme.Muted, BackColor = Color.White, TextAlign = ContentAlignment.MiddleLeft,
        }, 0, 5);

        _paymentLabel = new Label
        {
            Dock = DockStyle.Fill, Text = "", Font = UiTheme.F(8.8f), ForeColor = UiTheme.Amber, BackColor = Color.White,
        };
        stack.Controls.Add(_paymentLabel, 0, 6);
        card.Controls.Add(stack);
        view.Controls.Add(card);
        return view;
    }

    // ------------------------------------------------------------ this PC view

    private Panel BuildThisPcView()
    {
        var view = new Panel { Dock = DockStyle.Fill, BackColor = UiTheme.Canvas };
        var root = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 3, BackColor = UiTheme.Canvas, Margin = new Padding(0) };
        root.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100f));
        root.RowStyles.Add(new RowStyle(SizeType.Absolute, 320f));
        root.RowStyles.Add(new RowStyle(SizeType.Absolute, 150f));
        root.RowStyles.Add(new RowStyle(SizeType.Percent, 100f));

        var card = new RoundedPanel
        {
            Radius = 16, BackColor = Color.White, BorderColor = UiTheme.Line, BorderWidth = 1, Dock = DockStyle.Fill,
            Margin = new Padding(0, 0, 0, 12), Padding = new Padding(22, 12, 22, 14),
        };
        var stack = MakeStack(34f, 0f, 28f, 44f);
        _pcPill = PillText("Not activated");
        stack.Controls.Add(TitleRow("This Computer", _pcPill), 0, 0);
        var tiles = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 3, RowCount = 2, BackColor = Color.White, Margin = new Padding(0, 4, 0, 4) };
        for (int i = 0; i < 3; i++) tiles.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 33.333f));
        tiles.RowStyles.Add(new RowStyle(SizeType.Percent, 50f));
        tiles.RowStyles.Add(new RowStyle(SizeType.Percent, 50f));
        tiles.Controls.Add(StatTile("Software", out _pcTileSoftware), 0, 0);
        tiles.Controls.Add(StatTile("Learning Mode", out _pcTileMode), 1, 0);
        tiles.Controls.Add(StatTile("Policy Version", out _pcTilePolicy), 2, 0);
        tiles.Controls.Add(StatTile("School Server", out _pcTileServer), 0, 1);
        tiles.Controls.Add(StatTile("Unlock Ticket", out _pcTileTicket), 1, 1);
        tiles.Controls.Add(StatTile("Pending Reports", out _pcTileReports), 2, 1);
        stack.Controls.Add(tiles, 0, 1);

        _pcDeviceLine = new Label
        {
            Dock = DockStyle.Fill, Text = "", Font = UiTheme.F(7.9f), ForeColor = UiTheme.Muted,
            BackColor = Color.White, AutoEllipsis = true, TextAlign = ContentAlignment.MiddleLeft,
        };
        stack.Controls.Add(_pcDeviceLine, 0, 2);

        var btnRow = new FlowLayoutPanel { Dock = DockStyle.Fill, BackColor = Color.White, WrapContents = false, Margin = new Padding(0) };
        _thisPcRefreshBtn = new RoundedButton
        {
            Text = "Refresh this PC", Width = 170, Height = 36, Radius = 9, BackColor = Color.White, ForeColor = UiTheme.Ink,
            BorderColor = UiTheme.Line, BorderWidth = 1, HoverColor = UiTheme.SoftGreen, Font = UiTheme.F(8.8f, FontStyle.Bold),
            Margin = new Padding(0, 3, 10, 0),
        };
        _thisPcRefreshBtn.Click += async (_, _) => await RefreshStatusAsync();
        _previewHelpBtn = new RoundedButton
        {
            Text = "Open Study Browser Preview", Width = 232, Height = 36, Radius = 9, BackColor = Color.White,
            ForeColor = UiTheme.BrandGreen, BorderColor = UiTheme.Line, BorderWidth = 1, HoverColor = UiTheme.SoftGreen,
            Glyph = "\uE774", GlyphSize = 9f, GlyphLeft = 12, Font = UiTheme.F(8.8f, FontStyle.Bold),
            Margin = new Padding(0, 3, 0, 0), Visible = false,
        };
        _previewHelpBtn.Click += (_, _) => OpenStudyPreview();
        btnRow.Controls.Add(_thisPcRefreshBtn);
        btnRow.Controls.Add(_previewHelpBtn);
        stack.Controls.Add(btnRow, 0, 3);
        card.Controls.Add(stack);
        root.Controls.Add(card, 0, 0);

        var actCard = new RoundedPanel
        {
            Radius = 16, BackColor = Color.White, BorderColor = UiTheme.Line, BorderWidth = 1, Dock = DockStyle.Fill,
            Margin = new Padding(0, 0, 0, 12), Padding = new Padding(22, 14, 22, 14),
        };
        var actGrid = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 1, BackColor = Color.White, Margin = new Padding(0) };
        actGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100f));
        actGrid.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 178f));
        var actText = MakeStack(26f, 0f);
        _pcActTitle = new Label { Dock = DockStyle.Fill, Text = "This device is not activated", Font = UiTheme.F(10.5f, FontStyle.Bold), ForeColor = UiTheme.Ink, BackColor = Color.White, TextAlign = ContentAlignment.MiddleLeft };
        _pcActDesc = new Label { Dock = DockStyle.Fill, Text = "", Font = UiTheme.F(8.4f), ForeColor = UiTheme.Muted, BackColor = Color.White };
        actText.Controls.Add(_pcActTitle, 0, 0);
        actText.Controls.Add(_pcActDesc, 0, 1);
        actGrid.Controls.Add(actText, 0, 0);
        var goActivate = new RoundedButton
        {
            Text = "Activate Device", Width = 162, Height = 40, Radius = 9, UseGradient = true,
            Font = UiTheme.F(9.2f, FontStyle.Bold), Anchor = AnchorStyles.Right, Margin = new Padding(0),
        };
        goActivate.Click += (_, _) => ShowView("activate");
        actGrid.Controls.Add(goActivate, 1, 0);
        actCard.Controls.Add(actGrid);
        root.Controls.Add(actCard, 0, 1);

        var previewHost = new Panel { Dock = DockStyle.Fill, BackColor = UiTheme.Canvas };
        _previewHelpLabel = new Label
        {
            Text = "Safe UI Preview: OFF", AutoSize = true, Font = UiTheme.F(8.6f, FontStyle.Bold), ForeColor = UiTheme.Muted,
            BackColor = UiTheme.Canvas, Location = new Point(4, 6),
        };
        previewHost.Controls.Add(_previewHelpLabel);
        root.Controls.Add(previewHost, 0, 2);

        view.Controls.Add(root);
        return view;
    }

    // ------------------------------------------------------------- activate view

    private Panel BuildActivateView()
    {
        var view = new Panel { Dock = DockStyle.Fill, BackColor = UiTheme.Canvas };
        var card = new RoundedPanel
        {
            Radius = 16, BackColor = Color.White, BorderColor = UiTheme.Line, BorderWidth = 1, Dock = DockStyle.Top,
            Height = 360, Padding = new Padding(26, 18, 26, 18),
        };
        var stack = MakeStack(34f, 32f, 44f, 64f, 0f);
        _actPill = PillText("Not activated");
        stack.Controls.Add(TitleRow("Activate this device", _actPill), 0, 0);
        stack.Controls.Add(new Label
        {
            Dock = DockStyle.Fill, Text = "Enter the 6-digit activation code from your school to connect this PC to Safe Learners.",
            Font = UiTheme.F(9.2f), ForeColor = UiTheme.Muted, BackColor = Color.White, TextAlign = ContentAlignment.MiddleLeft,
        }, 0, 1);
        _activationHint = new Label
        {
            Dock = DockStyle.Fill, Text = "Both your code and an admin approval are required.",
            Font = UiTheme.F(8.8f), ForeColor = UiTheme.Muted, BackColor = Color.White,
            TextAlign = ContentAlignment.MiddleLeft,
        };
        stack.Controls.Add(_activationHint, 0, 2);

        var codeRow = new FlowLayoutPanel { Dock = DockStyle.Fill, BackColor = Color.White, WrapContents = false, Margin = new Padding(0) };
        var codePanel = new RoundedPanel
        {
            Size = new Size(200, 50), Radius = 10, BackColor = Color.White, BorderColor = Color.FromArgb(206, 221, 213), BorderWidth = 1,
            Margin = new Padding(0, 4, 12, 0),
        };
        _codeBox = new TextBox
        {
            BorderStyle = BorderStyle.None, BackColor = Color.White, ForeColor = UiTheme.Ink, Font = UiTheme.F(19f, FontStyle.Bold),
            TextAlign = HorizontalAlignment.Center, MaxLength = 6, Location = new Point(14, 11), Size = new Size(172, 30),
            PlaceholderText = "000000",
        };
        codePanel.Controls.Add(_codeBox);
        _activateBtn = new RoundedButton
        {
            Text = "Activate Device", Width = 186, Height = 48, Radius = 10, UseGradient = true,
            Font = UiTheme.F(9.6f, FontStyle.Bold), Margin = new Padding(0, 5, 0, 0),
        };
        _activateBtn.Click += async (_, _) => await ActivateAsync();
        codeRow.Controls.Add(codePanel);
        codeRow.Controls.Add(_activateBtn);
        stack.Controls.Add(codeRow, 0, 3);

        var help = new RoundedPanel
        {
            Dock = DockStyle.Fill, Radius = 12, BackColor = UiTheme.PaleTile, BorderColor = UiTheme.Line,
            BorderWidth = 1, Margin = new Padding(0, 6, 0, 0), Padding = new Padding(16, 12, 16, 10),
        };
        var helpGrid = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 2, BackColor = UiTheme.PaleTile, Margin = new Padding(0) };
        helpGrid.RowStyles.Add(new RowStyle(SizeType.Absolute, 24f));
        helpGrid.RowStyles.Add(new RowStyle(SizeType.Percent, 100f));
        helpGrid.Controls.Add(new Label
        {
            Text = "Where do I find my code?", Dock = DockStyle.Fill, Font = UiTheme.F(9.2f, FontStyle.Bold),
            ForeColor = UiTheme.Ink, BackColor = UiTheme.PaleTile, TextAlign = ContentAlignment.MiddleLeft,
        }, 0, 0);
        helpGrid.Controls.Add(new Label
        {
            Text = "Your school admin or teacher gives you a 6-digit code for this computer. Enter it above. If your school needs to review the request, wait for the admin to approve this device, then it starts study mode automatically.",
            Dock = DockStyle.Fill, Font = UiTheme.F(8.4f), ForeColor = UiTheme.Muted, BackColor = UiTheme.PaleTile,
        }, 0, 1);
        help.Controls.Add(helpGrid);
        stack.Controls.Add(help, 0, 4);

        card.Controls.Add(stack);
        view.Controls.Add(card);
        return view;
    }

    // ------------------------------------------------------------ status sync

    private bool IsActiveNow() => DeviceStatus == "ACTIVE";

    private string DeviceStatus =>
        _guardState?.Status ?? _snapshot?.Status ?? (_device != null ? _device.Status : "PENDING_ACTIVATION");

    private bool IsActivatedNow =>
        _guardState?.IsActivated == true || _snapshot?.IsActivated == true || _device?.IsActivated == true;

    private static string FriendlyStatus(string? status) => status switch
    {
        "ACTIVE" => "Active",
        "AWAITING_ADMIN_APPROVAL" => "Awaiting approval",
        "DEACTIVATED" => "Deactivated",
        "PENDING_ACTIVATION" => "Not activated",
        _ => string.IsNullOrWhiteSpace(status) ? "Not activated" : status!,
    };

    private static string GetInitials(string name)
    {
        var parts = name.Split(' ', StringSplitOptions.RemoveEmptyEntries);
        if (parts.Length == 0) return "SL";
        return parts.Length == 1 ? parts[0][..Math.Min(2, parts[0].Length)].ToUpperInvariant()
            : (parts[0][0].ToString() + parts[^1][0]).ToUpperInvariant();
    }

    private async Task CheckConnectionAsync()
    {
        await PollGuardStateAsync();
        await CheckStatusAsync(allowNoDevice: true);
        SetBottomStatus(_deviceExists ? "Connection checked. School service is reachable." : "Not connected to the school service yet.",
            _deviceExists ? UiTheme.Mint : UiTheme.Amber);
        RefreshAllUi();
    }

    private async Task RefreshStatusAsync()
    {
        await PollGuardStateAsync();
        await CheckStatusAsync(allowNoDevice: true);
        RefreshAllUi();
        if (_deviceExists) SetBottomStatus("Status refreshed.", UiTheme.Mint);
    }

    private void OpenStudyPreview()
    {
        try
        {
            Process.Start(new ProcessStartInfo($"{_api.ApiBaseUrl}/api/sl/preview/study-home") { UseShellExecute = true });
        }
        catch (Exception ex)
        {
            SetBottomStatus("Could not open preview: " + ex.Message, UiTheme.Coral);
        }
    }

    private void RefreshAllUi()
    {
        if (!_loggedIn || _pageTitle == null) return;

        var user = _api.User;
        string fullName = string.IsNullOrWhiteSpace(user?.FullName) ? "Student" : user!.FullName!;
        string first = fullName.Split(' ', StringSplitOptions.RemoveEmptyEntries).FirstOrDefault() ?? fullName;
        string email = user?.Email ?? "";
        string roleRaw = string.IsNullOrWhiteSpace(user?.Role) ? "student" : user!.Role!;
        string role = char.ToUpperInvariant(roleRaw[0]) + roleRaw[1..];

        _sideName.Text = first;
        _sideEmail.Text = email;
        _accInitials.Initials = GetInitials(fullName);
        _accInitials.Invalidate();
        _accName.Text = fullName;
        _accEmail.Text = email;
        _accRolePill.Text = role;

        string status = DeviceStatus;
        bool active = status == "ACTIVE";
        bool awaiting = status == "AWAITING_ADMIN_APPROVAL";
        bool deactivated = status == "DEACTIVATED";
        bool protectedNow = active && !_previewMode;
        string friendly = FriendlyStatus(status);
        int policyVersion = _device?.PolicyVersion ?? _snapshot?.PolicyVersion ?? _guardState?.PolicyVersion ?? 1;
        string policyLabel = "v" + policyVersion;

        var sub = _snapshot?.Subscription;
        string subStatus = sub?.Status ?? "INACTIVE";
        bool subActive = subStatus is "ACTIVE" or "TRIAL" or "PAID" or "SUCCESS";
        string planName = sub?.Plan?.Name ?? _guardState?.SubscriptionPlan ?? "No plan";
        string expiry = sub?.ExpiresAt ?? sub?.TrialEndsAt;
        string subSummary = subActive
            ? $"{planName} · {(subStatus == "TRIAL" ? "Trial ends" : "Expires")} {PrettyDate(expiry)}"
            : "Not active";

        // Top bar
        if (_currentView == "dashboard")
        {
            _pageTitle.Text = $"Welcome Back, {first}!";
            _pageSub.Text = protectedNow
                ? "Your device is protected and ready for study."
                : awaiting ? "Your activation code was accepted. Waiting for school approval."
                : deactivated ? "This device was deactivated. Activate it again to start study mode."
                : "Install the Safe Learners setup from your school to start protecting this PC.";
        }
        else if (_currentView == "account")
        {
            _pageTitle.Text = "Account";
            _pageSub.Text = "Manage your Safe Learners account and session.";
        }
        else if (_currentView == "subscription")
        {
            _pageTitle.Text = "Subscription";
            _pageSub.Text = "Your monthly Scholaxia membership";
        }
        else if (_currentView == "thispc")
        {
            _pageTitle.Text = "This PC";
            _pageSub.Text = "Everything your school needs to know about this computer.";
        }
        else
        {
            _pageTitle.Text = "Activate Device";
            _pageSub.Text = "Connect this computer to your school with a 6-digit activation code.";
        }

        if (subActive)
            _subPill.SetState("Subscription Active", subStatus == "TRIAL" ? "Trial · Open Subscription" : "Open Subscription", UiTheme.SoftGreen, UiTheme.Forest, UiTheme.Muted);
        else
            _subPill.SetState("Subscription Inactive", "Open Subscription to activate", UiTheme.AmberBg, UiTheme.Amber, UiTheme.Amber);

        // Protection card
        string timerText = protectedNow ? TimerText(_guardState) : "";
        if (_timerLabel != null)
        {
            _timerLabel.Visible = timerText.Length > 0;
            if (timerText.Length > 0) _timerLabel.Text = timerText;
        }
        if (protectedNow)
        {
            StylePill(_protPill, "✓  Protected • Restrictions Active", UiTheme.SoftGreen, UiTheme.BrandGreen);
            _protTitle.Text = "Protected • Restrictions Active";
            _protDesc.Text = "Safe Learners Guard runs in the background like a VPN. You can use Windows normally. Social media, video apps/sites and video files are blocked; Office, CorelDRAW and documents work.";
            _protShield.Fill = Color.FromArgb(72, 178, 112);
            _protShield.Fill2 = Color.FromArgb(26, 130, 76);
            _protShield.Mark = Color.White;
            _protShield.Warning = false;
        }
        else if (_previewMode)
        {
            StylePill(_protPill, awaiting ? "Awaiting approval" : "Safe UI Preview", UiTheme.AmberBg, UiTheme.Amber);
            _protTitle.Text = awaiting ? "This PC is waiting for school approval" : "This PC is in Safe UI Preview";
            _protDesc.Text = awaiting
                ? "Your code was accepted. Ask your school admin to approve this computer to start study mode."
                : "Safe Learners preview mode is on. Windows is not locked and Chrome policies are not changed.";
            _protShield.Fill = UiTheme.Mix(UiTheme.SoftGreen, UiTheme.Muted, 0.25f);
            _protShield.Fill2 = Color.Empty;
            _protShield.Mark = Color.White;
            _protShield.Warning = true;
        }
        else
        {
            StylePill(_protPill, "Not Installed", UiTheme.AmberBg, UiTheme.Amber);
            _protTitle.Text = "This PC is not protected yet";
            _protDesc.Text = "The Safe Learners service is not running, so Windows is not locked to the study browser. Ask your school for the Safe Learners setup.";
            _protShield.Fill = UiTheme.Mix(UiTheme.SoftGreen, UiTheme.Muted, 0.25f);
            _protShield.Fill2 = Color.Empty;
            _protShield.Mark = Color.White;
            _protShield.Warning = true;
        }
        _protShield.Invalidate();
        bool recording = _snapshot?.IsMonitored == true;
        SetPair(_rowWindows, protectedNow ? "Active" : (_previewMode ? "Preview" : "Not installed"), protectedNow);
        SetPair(_rowMonitor, protectedNow ? "Running" : (recording ? "Recording" : "Not running"), protectedNow || recording);
        SetPair(_rowTamper, protectedNow ? "Enabled" : "Not installed", protectedNow);
        SetPair(_rowOffline, protectedNow ? "Ready" : "Not ready", protectedNow);

        // Connection card
        bool online = _deviceExists;
        if (online)
        {
            StylePill(_connPill, "Online", UiTheme.SoftGreen, UiTheme.BrandGreen);
            _connTitle.Text = "Connected to school";
            _connDesc.Text = "Safe Learners can reach your school service. Status and policy updates stay in sync.";
            _connIcon.Glyph = "\uE73E";
            _connIcon.CircleColor = UiTheme.SoftGreen;
            _connIcon.GlyphColor = UiTheme.BrandGreen;
            _connIcon.RingColor = Color.FromArgb(205, 236, 219);
        }
        else
        {
            StylePill(_connPill, "Service Missing", Color.FromArgb(242, 246, 244), UiTheme.Muted);
            _connTitle.Text = "Not connected";
            _connDesc.Text = "The Safe Learners service has not reported on this PC yet, so it cannot reach your school.";
            _connIcon.Glyph = "\uE7BA";
            _connIcon.CircleColor = Color.FromArgb(244, 247, 245);
            _connIcon.GlyphColor = UiTheme.Muted;
            _connIcon.RingColor = UiTheme.Line;
        }
        _connIcon.Invalidate();
        _connLast.Text = "Last checked: " + (_hasSynced ? _lastSync.ToString("HH:mm:ss") : "—");
        _connPolicy.Text = "Policy " + policyLabel;

        // Security overview
        int score = protectedNow ? 100 : (IsActivatedNow ? 80 : 0);
        _scoreRing.Percent = score;
        _scoreRing.Caption = score == 100 ? "Secure" : "At Risk";
        _scoreRing.RingColor = score == 100 ? UiTheme.BrandGreen : UiTheme.Coral;
        _scoreRing.Invalidate();
        if (score == 100)
        {
            _secBrowser.Text = "✓  Browser Control";
            _secFilter.Text = "✓  Website Filter";
            _secApp.Text = "✓  Application Control";
            _secThreat.Text = "✓  Threat Protection";
            _secPill.Text = "✓  No security issues detected.";
            _secPill.BackColor = UiTheme.SoftGreen;
            _secPill.ForeColor = UiTheme.BrandGreen;
        }
        else
        {
            _secBrowser.Text = "△  Browser Control";
            _secFilter.Text = "△  Website Filter";
            _secApp.Text = "△  Application Control";
            _secThreat.Text = "△  Threat Protection";
            _secPill.Text = "△  " + (score > 0 ? "Some items need attention." : "4 items need attention.");
            _secPill.BackColor = UiTheme.AmberBg;
            _secPill.ForeColor = UiTheme.Amber;
        }

        // System information
        _sysDevice.Text = string.IsNullOrWhiteSpace(_hw.Hostname) ? "This PC" : _hw.Hostname;
        _sysOrg.Text = _deviceExists ? "School Managed" : "Not activated";
        _sysConn.Text = online ? "Online" : "Offline";
        _sysVersion.Text = "v1.0.0";
        _sysSync.Text = _hasSynced ? _lastSync.ToString("HH:mm:ss") : "—";

        // Account view
        _accStatus.Text = friendly + (_previewMode ? " · Safe UI Preview" : "");
        _accSubStatus.Text = subActive ? (subStatus == "TRIAL" ? "Trial · " + planName : "Active · " + planName) : "Not active";
        if (_signOutBtn != null) { _signOutBtn.Visible = !_locked; _signOutBtn.Enabled = !_locked; }

        // Subscription view
        if (subActive)
        {
            StylePill(_subCardPill, subStatus == "TRIAL" ? "Trial" : "Active", UiTheme.SoftGreen, UiTheme.BrandGreen);
            _subHeadline.Text = subStatus == "TRIAL" ? "Trial subscription active" : "Active subscription";
            _subDetail.Text = $"{planName} · {(subStatus == "TRIAL" ? "Trial ends" : "Expires")} {PrettyDate(expiry)}";
        }
        else
        {
            StylePill(_subCardPill, "Not active", Color.FromArgb(238, 243, 240), UiTheme.Muted);
            _subHeadline.Text = "No active subscription";
            _subDetail.Text = "No active subscription. Pay once a month to stay in the paid class list. Choose a plan below to get started.";
        }
        _ = subSummary;

        // This PC view
        StylePill(_pcPill, friendly, protectedNow ? UiTheme.SoftGreen : (active ? UiTheme.SoftGreen : UiTheme.AmberBg),
            protectedNow ? UiTheme.BrandGreen : (active ? UiTheme.BrandGreen : UiTheme.Amber));
        _pcTileSoftware.Text = "Safe Learners v1.0.0";
        _pcTileMode.Text = protectedNow ? "Protected • Restrictions Active" : friendly;
        _pcTilePolicy.Text = policyLabel;
        _pcTileServer.Text = online ? "Online" : "Offline";
        _pcTileTicket.Text = "Available";
        _pcTileReports.Text = recording ? "Live monitoring" : "None pending";
        _pcDeviceLine.Text = $"Device ID: {(_device?.DeviceUid ?? _hw.DeviceUid)}   ·   {_hw.Hostname}   ·   Windows {_hw.WindowsEdition}   ·   Chrome {(_hw.ChromeInstalled ? _hw.ChromeVersion : "not installed")}";
        _pcActTitle.Text = active ? "This device is activated" : awaiting ? "Waiting for school approval" : deactivated ? "This device was deactivated" : "This device is not activated";
        _pcActDesc.Text = active ? "This computer is connected to your school and study mode is controlled by your admin."
            : awaiting ? "Your activation code was accepted. Your school admin must approve this device before study mode starts."
            : deactivated ? "Enter a new 6-digit activation code to connect this computer again."
            : "Enter the 6-digit activation code from your school to link this computer to Safe Learners.";
        _previewHelpLabel.Text = _previewMode
            ? "Safe UI Preview: ON — window stays normal; no OS lockdown is applied."
            : "Safe UI Preview: OFF";
        _previewHelpLabel.ForeColor = _previewMode ? UiTheme.Amber : UiTheme.Muted;
        _previewHelpBtn.Visible = _previewMode;

        // Activate view
        StylePill(_actPill, friendly, protectedNow ? UiTheme.SoftGreen : UiTheme.AmberBg, protectedNow ? UiTheme.BrandGreen : UiTheme.Amber);
        if (active)
            _activationHint.Text = "This computer is ACTIVE. Background protection is on; use Windows normally.";
        else if (awaiting)
            _activationHint.Text = "Code accepted. Waiting for your school admin to click Activate / Approve Device in the Admin Dashboard.";
        else if (deactivated)
            _activationHint.Text = "This computer is deactivated. Enter a new 6-digit Activation Code to activate again.";
        else if (!_previewMode)
            _activationHint.Text = "Both your code and an admin approval are required.";
        _codeBox.Enabled = !active;
        _activateBtn.Enabled = !active;
    }

    private static void SetPair(Label value, string text, bool ok)
    {
        value.Text = text;
        value.ForeColor = ok ? UiTheme.BrandGreen : UiTheme.Amber;
    }
}
