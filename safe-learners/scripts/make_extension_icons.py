"""Generate PNG icons for the Safe Learners Chrome extension (PIL)."""
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1] / "extension" / "icons"
FOREST = (11, 61, 46, 255)
FOREST_DARK = (7, 42, 32, 255)
MINT = (143, 227, 176, 255)
WHITE = (255, 255, 255, 255)


def draw_icon(size: int) -> Image.Image:
    scale = 8
    s = size * scale
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    radius = int(s * 0.22)
    d.rounded_rectangle((0, 0, s - 1, s - 1), radius=radius, fill=FOREST)

    # Shield outline
    cx = s / 2
    top = s * 0.16
    bottom = s * 0.88
    half = s * 0.27
    shoulder = s * 0.42
    shield = [
        (cx, top),
        (cx + half, top + s * 0.07),
        (cx + half, shoulder),
        (cx + half * 0.55, s * 0.70),
        (cx, bottom),
        (cx - half * 0.55, s * 0.70),
        (cx - half, shoulder),
        (cx - half, top + s * 0.07),
    ]
    d.polygon(shield, fill=FOREST_DARK, outline=MINT)
    # Thicker shield border
    d.line(shield + [shield[0]], fill=MINT, width=max(2, int(s * 0.035)), joint="curve")

    # Check mark
    p1 = (cx - s * 0.13, s * 0.50)
    p2 = (cx - s * 0.03, s * 0.62)
    p3 = (cx + s * 0.16, s * 0.37)
    width = max(3, int(s * 0.075))
    d.line([p1, p2, p3], fill=WHITE, width=width, joint="curve")
    for p in (p1, p2, p3):
        r = width / 2
        d.ellipse((p[0] - r, p[1] - r, p[0] + r, p[1] + r), fill=WHITE)

    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    for size in (16, 32, 48, 128):
        draw_icon(size).save(ROOT / f"icon{size}.png", "PNG")
        print("wrote icon" + str(size) + ".png")


if __name__ == "__main__":
    main()
