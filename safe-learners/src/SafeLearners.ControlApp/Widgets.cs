using System.ComponentModel;
using System.Drawing.Drawing2D;

namespace SafeLearners.ControlApp;

internal static class UiTheme
{
    public static readonly Color Forest = Color.FromArgb(11, 61, 46);
    public static readonly Color ForestDark = Color.FromArgb(7, 42, 32);
    public static readonly Color ForestMid = Color.FromArgb(20, 83, 65);
    public static readonly Color BrandGreen = Color.FromArgb(38, 154, 86);
    public static readonly Color BrandGreenDark = Color.FromArgb(24, 132, 72);
    public static readonly Color Mint = Color.FromArgb(143, 227, 176);
    public static readonly Color Canvas = Color.FromArgb(243, 249, 246);
    public static readonly Color White = Color.White;
    public static readonly Color Ink = Color.FromArgb(18, 37, 28);
    public static readonly Color Muted = Color.FromArgb(107, 126, 116);
    public static readonly Color Line = Color.FromArgb(226, 237, 231);
    public static readonly Color SoftGreen = Color.FromArgb(233, 247, 239);
    public static readonly Color PaleTile = Color.FromArgb(246, 251, 248);
    public static readonly Color Amber = Color.FromArgb(178, 106, 0);
    public static readonly Color AmberBg = Color.FromArgb(255, 245, 223);
    public static readonly Color Coral = Color.FromArgb(192, 57, 43);
    public static readonly Color CoralSoft = Color.FromArgb(253, 236, 233);
    public const string IconFont = "Segoe MDL2 Assets";

    public static Font F(float size, FontStyle style = FontStyle.Regular) => new("Segoe UI", size, style);
    public static Font Icon(float size) => new(IconFont, size);

    public static GraphicsPath RoundRect(RectangleF r, float radius)
    {
        var path = new GraphicsPath();
        if (radius <= 0.1f) { path.AddRectangle(r); return path; }
        float d = Math.Min(radius * 2f, Math.Min(r.Width, r.Height));
        path.AddArc(r.X, r.Y, d, d, 180, 90);
        path.AddArc(r.Right - d, r.Y, d, d, 270, 90);
        path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
        path.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
        path.CloseFigure();
        return path;
    }

    public static Color Mix(Color a, Color b, float t)
    {
        t = Math.Clamp(t, 0f, 1f);
        return Color.FromArgb(
            (int)(a.A + (b.A - a.A) * t),
            (int)(a.R + (b.R - a.R) * t),
            (int)(a.G + (b.G - a.G) * t),
            (int)(a.B + (b.B - a.B) * t));
    }
}

/// <summary>Rounded card panel with an optional thin border.</summary>
internal sealed class RoundedPanel : Panel
{
    [DefaultValue(16)]
    public int Radius { get; set; } = 16;
    public Color BorderColor { get; set; } = Color.Transparent;
    public int BorderWidth { get; set; } = 0;
    public Color GradientTop { get; set; } = Color.Empty;
    public Color GradientBottom { get; set; } = Color.Empty;
    public bool HorizontalGradient { get; set; }

    public RoundedPanel()
    {
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                 ControlStyles.ResizeRedraw | ControlStyles.SupportsTransparentBackColor, true);
        BackColor = UiTheme.White;
    }

    protected override void OnResize(EventArgs eventargs)
    {
        base.OnResize(eventargs);
        if (Width > 0 && Height > 0)
            Region = new Region(UiTheme.RoundRect(new RectangleF(0, 0, Width, Height), Radius));
    }

    protected override void OnPaintBackground(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        var rect = new RectangleF(0, 0, Width, Height);
        using var path = UiTheme.RoundRect(rect, Radius);
        if (GradientTop != Color.Empty && GradientBottom != Color.Empty)
        {
            using var brush = new LinearGradientBrush(new RectangleF(0, 0, Math.Max(1, Width), Math.Max(1, Height)),
                GradientTop, GradientBottom, HorizontalGradient ? 0f : 90f);
            g.FillPath(brush, path);
        }
        else if (BackColor.A > 0)
        {
            using var brush = new SolidBrush(BackColor);
            g.FillPath(brush, path);
        }
        if (BorderWidth > 0 && BorderColor.A > 0)
        {
            using var pen = new Pen(BorderColor, BorderWidth) { Alignment = PenAlignment.Inset };
            g.DrawPath(pen, path);
        }
    }
}

/// <summary>Flat, rounded, owner-drawn button with optional icon glyph.</summary>
internal sealed class RoundedButton : Button
{
    private bool _hover;
    private bool _down;
    public int Radius { get; set; } = 10;
    public Color BorderColor { get; set; } = Color.Transparent;
    public int BorderWidth { get; set; } = 0;
    public Color HoverColor { get; set; } = Color.Empty;
    public string Glyph { get; set; } = "";
    public float GlyphSize { get; set; } = 10.5f;
    public int GlyphLeft { get; set; } = 14;
    public bool UseGradient { get; set; }

    public RoundedButton()
    {
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                 ControlStyles.ResizeRedraw | ControlStyles.SupportsTransparentBackColor, true);
        FlatStyle = FlatStyle.Flat;
        FlatAppearance.BorderSize = 0;
        UseVisualStyleBackColor = false;
        BackColor = UiTheme.BrandGreen;
        ForeColor = Color.White;
        Font = UiTheme.F(9.5f, FontStyle.Bold);
        Cursor = Cursors.Hand;
    }

    protected override void OnMouseEnter(EventArgs e) { _hover = true; Invalidate(); base.OnMouseEnter(e); }
    protected override void OnMouseLeave(EventArgs e) { _hover = false; _down = false; Invalidate(); base.OnMouseLeave(e); }
    protected override void OnMouseDown(MouseEventArgs mevent) { _down = true; Invalidate(); base.OnMouseDown(mevent); }
    protected override void OnMouseUp(MouseEventArgs mevent) { _down = false; Invalidate(); base.OnMouseUp(mevent); }
    protected override void OnResize(EventArgs e)
    {
        base.OnResize(e);
        if (Width > 0 && Height > 0)
            Region = new Region(UiTheme.RoundRect(new RectangleF(0, 0, Width, Height), Radius));
    }

    protected override void OnPaint(PaintEventArgs pevent)
    {
        var g = pevent.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        var full = new RectangleF(0, 0, Width, Height);
        using var path = UiTheme.RoundRect(full, Radius);

        Color fill = BackColor;
        if (!Enabled)
        {
            fill = BackColor.A == 0 ? Color.Transparent : UiTheme.Mix(BackColor, UiTheme.Canvas, 0.65f);
        }
        else if (_down) fill = UiTheme.Mix(fill, Color.Black, 0.12f);
        else if (_hover)
            fill = HoverColor != Color.Empty ? HoverColor :
                   (fill.A == 0 ? Color.FromArgb(24, 255, 255, 255) : UiTheme.Mix(fill, Color.White, 0.10f));

        if (fill.A > 0)
        {
            if (UseGradient && Enabled)
            {
                using var brush = new LinearGradientBrush(full, UiTheme.BrandGreen, UiTheme.BrandGreenDark, 0f);
                g.FillPath(brush, path);
            }
            else
            {
                using var brush = new SolidBrush(fill);
                g.FillPath(brush, path);
            }
        }
        if (BorderWidth > 0 && BorderColor.A > 0)
        {
            using var pen = new Pen(BorderColor, BorderWidth) { Alignment = PenAlignment.Inset };
            g.DrawPath(pen, path);
        }

        Color fg = Enabled ? ForeColor : UiTheme.Muted;
        using var sfCenter = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
        using var sfLeft = new StringFormat { Alignment = StringAlignment.Near, LineAlignment = StringAlignment.Center, Trimming = StringTrimming.EllipsisCharacter, FormatFlags = StringFormatFlags.NoWrap };
        using var glyphFont = UiTheme.Icon(GlyphSize);

        if (!string.IsNullOrEmpty(Glyph))
        {
            var glyphRect = new RectangleF(GlyphLeft, 0, 28, Height);
            using var glyphBrush = new SolidBrush(fg);
            g.DrawString(Glyph, glyphFont, glyphBrush, glyphRect, sfLeft);
            if (!string.IsNullOrEmpty(Text))
            {
                var tr = new RectangleF(GlyphLeft + 26, 0, Width - GlyphLeft - 34, Height);
                using var textBrush = new SolidBrush(fg);
                g.DrawString(Text, Font, textBrush, tr, sfLeft);
            }
        }
        else
        {
            var tr = new RectangleF(8, 0, Width - 16, Height);
            using var textBrush = new SolidBrush(fg);
            g.DrawString(Text, Font, textBrush, tr, sfCenter);
        }
    }
}

/// <summary>Vertical or horizontal gradient background panel.</summary>
internal sealed class GradientPanel : Panel
{
    public Color ColorTop { get; set; } = UiTheme.Forest;
    public Color ColorBottom { get; set; } = UiTheme.ForestDark;
    public Color ColorLeft { get; set; } = Color.Empty;
    public Color ColorRight { get; set; } = Color.Empty;
    public float Angle { get; set; } = 90f;

    public GradientPanel()
    {
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                 ControlStyles.ResizeRedraw, true);
    }

    protected override void OnPaintBackground(PaintEventArgs e)
    {
        var g = e.Graphics;
        if (Width <= 0 || Height <= 0) return;
        var rect = new Rectangle(0, 0, Width, Height);
        if (ColorLeft != Color.Empty && ColorRight != Color.Empty)
        {
            using var brush = new LinearGradientBrush(rect, ColorLeft, ColorRight, 0f);
            g.FillRectangle(brush, rect);
        }
        else
        {
            using var brush = new LinearGradientBrush(rect, ColorTop, ColorBottom, Angle);
            g.FillRectangle(brush, rect);
        }
    }
}

/// <summary>Circular icon badge.</summary>
internal sealed class IconCircle : Control
{
    public string Glyph { get; set; } = "";
    public Color CircleColor { get; set; } = UiTheme.SoftGreen;
    public Color GlyphColor { get; set; } = UiTheme.BrandGreen;
    public float GlyphSize { get; set; } = 12f;
    public Color RingColor { get; set; } = Color.Transparent;

    public IconCircle()
    {
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                 ControlStyles.ResizeRedraw | ControlStyles.SupportsTransparentBackColor, true);
        BackColor = Color.Transparent;
        Size = new Size(40, 40);
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        var rect = new RectangleF(1, 1, Width - 2, Height - 2);
        using var fill = new SolidBrush(CircleColor);
        g.FillEllipse(fill, rect);
        if (RingColor.A > 0)
        {
            using var pen = new Pen(RingColor, 1.4f);
            g.DrawEllipse(pen, rect);
        }
        using var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
        using var font = UiTheme.Icon(GlyphSize);
        using var brush = new SolidBrush(GlyphColor);
        g.DrawString(Glyph, font, brush, new RectangleF(0, 1, Width, Height), sf);
    }
}

/// <summary>Shield illustration with a check mark or warning triangle.</summary>
internal sealed class ShieldIcon : Control
{
    public Color Fill { get; set; } = Color.White;
    public Color Fill2 { get; set; } = Color.Empty;
    public Color Mark { get; set; } = UiTheme.BrandGreen;
    public bool Warning { get; set; }
    public bool ShowMark { get; set; } = true;

    public ShieldIcon()
    {
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                 ControlStyles.ResizeRedraw | ControlStyles.SupportsTransparentBackColor, true);
        BackColor = Color.Transparent;
    }

    public static GraphicsPath ShieldPath(RectangleF r)
    {
        float cx = r.X + r.Width / 2f;
        float t = r.Top, b = r.Bottom, l = r.Left, rr = r.Right;
        float w = r.Width, h = r.Height;
        var p = new GraphicsPath();
        p.StartFigure();
        p.AddBezier(l + w * 0.05f, t + h * 0.14f, l + w * 0.22f, t + h * 0.03f, cx - w * 0.11f, t, cx, t);
        p.AddBezier(cx, t, cx + w * 0.11f, t, rr - w * 0.22f, t + h * 0.03f, rr - w * 0.05f, t + h * 0.14f);
        p.AddLine(rr - w * 0.05f, t + h * 0.14f, rr - w * 0.05f, t + h * 0.52f);
        p.AddBezier(rr - w * 0.05f, t + h * 0.52f, rr - w * 0.05f, t + h * 0.78f, cx + w * 0.20f, b - h * 0.04f, cx, b);
        p.AddBezier(cx, b, cx - w * 0.20f, b - h * 0.04f, l + w * 0.05f, t + h * 0.78f, l + w * 0.05f, t + h * 0.52f);
        p.AddLine(l + w * 0.05f, t + h * 0.52f, l + w * 0.05f, t + h * 0.14f);
        p.CloseFigure();
        return p;
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        var rect = new RectangleF(2, 2, Width - 4, Height - 4);
        using var path = ShieldPath(rect);
        if (Fill2 != Color.Empty)
        {
            using var brush = new LinearGradientBrush(rect, Fill, Fill2, 90f);
            g.FillPath(brush, path);
        }
        else
        {
            using var brush = new SolidBrush(Fill);
            g.FillPath(brush, path);
        }
        if (!ShowMark) return;

        if (Warning)
        {
            float cx = rect.X + rect.Width / 2f;
            float cy = rect.Y + rect.Height * 0.50f;
            float tw = rect.Width * 0.30f, th = rect.Height * 0.27f;
            var tri = new PointF[]
            {
                new(cx, cy - th * 0.55f),
                new(cx + tw * 0.62f, cy + th * 0.50f),
                new(cx - tw * 0.62f, cy + th * 0.50f),
            };
            using var pen = new Pen(Mark, Math.Max(1.6f, Width * 0.022f)) { LineJoin = LineJoin.Round };
            g.DrawPolygon(pen, tri);
            using var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
            using var f = UiTheme.F(Math.Max(7f, Width * 0.105f), FontStyle.Bold);
            using var b = new SolidBrush(Mark);
            g.DrawString("!", f, b, new RectangleF(cx - tw * 0.5f, cy - th * 0.22f, tw, th * 0.9f), sf);
        }
        else
        {
            float w = rect.Width, h = rect.Height;
            var pts = new[]
            {
                new PointF(rect.X + w * 0.30f, rect.Y + h * 0.50f),
                new PointF(rect.X + w * 0.44f, rect.Y + h * 0.64f),
                new PointF(rect.X + w * 0.70f, rect.Y + h * 0.36f),
            };
            using var pen = new Pen(Mark, Math.Max(2.2f, Width * 0.085f)) { StartCap = LineCap.Round, EndCap = LineCap.Round, LineJoin = LineJoin.Round };
            g.DrawLines(pen, pts);
        }
    }
}

/// <summary>Circular progress / risk ring.</summary>
internal sealed class ScoreRing : Control
{
    public int Percent { get; set; } = 0;
    public string Caption { get; set; } = "At Risk";
    public Color RingColor { get; set; } = UiTheme.Coral;

    public ScoreRing()
    {
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                 ControlStyles.ResizeRedraw | ControlStyles.SupportsTransparentBackColor, true);
        BackColor = Color.Transparent;
        Size = new Size(112, 112);
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        float size = Math.Min(Width, Height) - 16;
        var rect = new RectangleF((Width - size) / 2f, (Height - size) / 2f, size, size);
        using var track = new Pen(Color.FromArgb(226, 242, 233), 9f);
        g.DrawEllipse(track, rect);
        if (Percent > 0)
        {
            using var pen = new Pen(RingColor, 9f) { StartCap = LineCap.Round, EndCap = LineCap.Round };
            g.DrawArc(pen, rect, -90f, 360f * Math.Clamp(Percent, 0, 100) / 100f);
        }
        else
        {
            using var dot = new SolidBrush(RingColor);
            float cy = rect.Y + size / 2f;
            g.FillEllipse(dot, rect.X + size / 2f - 5, rect.Y - 4, 10, 10);
        }
        using var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
        using var big = UiTheme.F(17f, FontStyle.Bold);
        using var small = UiTheme.F(7.5f);
        using var inkBrush = new SolidBrush(UiTheme.Ink);
        using var mutedBrush = new SolidBrush(UiTheme.Muted);
        g.DrawString(Percent + "%", big, new SolidBrush(RingColor), new RectangleF(0, Height / 2f - 20, Width, 26), sf);
        g.DrawString(Caption, small, mutedBrush, new RectangleF(0, Height / 2f + 6, Width, 18), sf);
    }
}

/// <summary>Two-line status pill (title + subtitle), for the top bar.</summary>
internal sealed class InfoPill : Control
{
    public string Title { get; set; } = "";
    public string Subtitle { get; set; } = "";
    public Color PillBack { get; set; } = UiTheme.AmberBg;
    public Color TitleColor { get; set; } = UiTheme.Amber;
    public Color SubColor { get; set; } = UiTheme.Amber;
    public string Glyph { get; set; } = "\uE73E";

    public InfoPill()
    {
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                 ControlStyles.ResizeRedraw | ControlStyles.SupportsTransparentBackColor, true);
        BackColor = Color.Transparent;
        Size = new Size(224, 46);
        Cursor = Cursors.Hand;
    }

    public void SetState(string title, string subtitle, Color back, Color titleColor, Color subColor)
    {
        Title = title;
        Subtitle = subtitle;
        PillBack = back;
        TitleColor = titleColor;
        SubColor = subColor;
        Invalidate();
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        var rect = new RectangleF(0, 0, Width - 1, Height - 1);
        using var path = UiTheme.RoundRect(rect, 12);
        using var bg = new SolidBrush(PillBack);
        g.FillPath(bg, path);

        using var iconFont = UiTheme.Icon(8.5f);
        using var iconBrush = new SolidBrush(TitleColor);
        using var titleFont = UiTheme.F(8.7f, FontStyle.Bold);
        using var subFont = UiTheme.F(7.3f);
        using var sfCenter = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
        using var sfLeft = new StringFormat { Alignment = StringAlignment.Near, LineAlignment = StringAlignment.Center, Trimming = StringTrimming.EllipsisCharacter, FormatFlags = StringFormatFlags.NoWrap };
        if (!string.IsNullOrEmpty(Glyph))
            g.DrawString(Glyph, iconFont, iconBrush, new RectangleF(12, 3, 16, 16), sfCenter);
        using var tb = new SolidBrush(TitleColor);
        using var sb = new SolidBrush(SubColor);
        g.DrawString(Title, titleFont, tb, new RectangleF(32, 6, Width - 40, 17), sfLeft);
        g.DrawString(Subtitle, subFont, sb, new RectangleF(32, 24, Width - 40, 15), sfLeft);
    }
}

/// <summary>Round initials avatar that paints its own opaque background (no clipping ghosts).</summary>
internal sealed class AvatarBadge : Control
{
    public string Initials { get; set; } = "SL";
    public Color Fill { get; set; } = UiTheme.SoftGreen;
    public Color TextColor { get; set; } = UiTheme.BrandGreen;
    public Color BackColorCustom { get; set; } = Color.White;

    public AvatarBadge()
    {
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                 ControlStyles.ResizeRedraw, true);
        BackColor = Color.White;
        Size = new Size(84, 84);
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        using (var clear = new SolidBrush(BackColorCustom))
            g.FillRectangle(clear, ClientRectangle);
        var circle = new RectangleF(1, 1, Width - 2, Height - 2);
        using var fill = new SolidBrush(Fill);
        g.FillEllipse(fill, circle);
        using var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
        using var font = UiTheme.F(21f, FontStyle.Bold);
        using var brush = new SolidBrush(TextColor);
        g.DrawString(Initials, font, brush, new RectangleF(0, 1, Width, Height), sf);
    }
}

/// <summary>Pale rounded tile with a centered icon and caption (Quick Control).</summary>
internal sealed class QuickTile : Control
{
    private bool _hover;
    public string Glyph { get; set; } = "";
    public Color TileBack { get; set; } = UiTheme.PaleTile;
    public Color TileBorder { get; set; } = UiTheme.Line;
    public Color IconBack { get; set; } = UiTheme.SoftGreen;
    public Color IconColor { get; set; } = UiTheme.BrandGreen;

    public QuickTile()
    {
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                 ControlStyles.ResizeRedraw | ControlStyles.SupportsTransparentBackColor, true);
        BackColor = Color.Transparent;
        Cursor = Cursors.Hand;
    }

    protected override void OnMouseEnter(EventArgs e) { _hover = true; Invalidate(); base.OnMouseEnter(e); }
    protected override void OnMouseLeave(EventArgs e) { _hover = false; Invalidate(); base.OnMouseLeave(e); }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        var rect = new RectangleF(0, 0, Width - 1, Height - 1);
        using var path = UiTheme.RoundRect(rect, 12);
        using var bg = new SolidBrush(_hover ? UiTheme.Mix(TileBack, UiTheme.SoftGreen, 0.55f) : TileBack);
        g.FillPath(bg, path);
        using var pen = new Pen(_hover ? UiTheme.Mint : TileBorder, 1f);
        g.DrawPath(pen, path);

        float box = 32f;
        var iconRect = new RectangleF((Width - box) / 2f, 11f, box, box);
        using var ib = UiTheme.RoundRect(iconRect, 9f);
        using var iconBg = new SolidBrush(IconBack);
        g.FillPath(iconBg, ib);
        using var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
        using var iconFont = UiTheme.Icon(10f);
        using var iconBrush = new SolidBrush(IconColor);
        g.DrawString(Glyph, iconFont, iconBrush, new RectangleF(iconRect.X, iconRect.Y + 1, iconRect.Width, iconRect.Height), sf);
        using var textFont = UiTheme.F(8.2f, FontStyle.Bold);
        using var textBrush = new SolidBrush(UiTheme.Ink);
        g.DrawString(Text, textFont, textBrush, new RectangleF(4, Height - 28, Width - 8, 22),
            new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center, Trimming = StringTrimming.EllipsisCharacter, FormatFlags = StringFormatFlags.NoWrap });
    }
}
