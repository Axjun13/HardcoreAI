"""Generate the app's logo files from the brand masters in branding/.

Run after the brand files change:
    backend\\.venv\\Scripts\\python.exe scripts\\make_brand_assets.py

Writes trimmed, web-sized logos to frontend/src/assets/brand/, and the browser
tab / window icons to frontend/public/. The Windows .exe icon is made from the
same master by packaging/windows/build_release.py (make_icon).
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image

REPO = Path(__file__).resolve().parents[1]
BRANDING = REPO / "branding"
BRAND_OUT = REPO / "frontend" / "src" / "assets" / "brand"
PUBLIC = REPO / "frontend" / "public"

MASTERS = {
    "mark": "Symbol {}.png",
    "horizontal": "Horizontal {}.png",
    "vertical": "Vertical {}.png",
}
COLOURS = {"color": "color", "white": "white", "black": "Black"}
# Logo height in pixels: 2x the largest size the UI shows, for sharp HiDPI.
HEIGHTS = {"mark": 128, "horizontal": 96, "vertical": 240}


def master(kind: str, colour: str) -> Path:
    name = MASTERS[kind].format(COLOURS[colour])
    path = BRANDING / name
    if not path.exists():  # "Symbol Black.png" vs "Horizontal black.png"
        path = BRANDING / MASTERS[kind].format(colour)
    return path


def trimmed(path: Path) -> Image.Image:
    img = Image.open(path).convert("RGBA")
    box = img.getchannel("A").point(lambda v: 255 if v > 8 else 0).getbbox()
    return img.crop(box)


def scaled(img: Image.Image, height: int) -> Image.Image:
    width = round(img.width * height / img.height)
    return img.resize((width, height), Image.LANCZOS)


def square_icon(size: int, padding: float = 0.08) -> Image.Image:
    """The colour mark centred on a transparent square."""
    mark = trimmed(master("mark", "color"))
    inner = round(size * (1 - 2 * padding))
    mark = scaled(mark, inner) if mark.height >= mark.width else mark.resize(
        (inner, round(mark.height * inner / mark.width)), Image.LANCZOS)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    canvas.alpha_composite(mark, ((size - mark.width) // 2, (size - mark.height) // 2))
    return canvas


def main() -> int:
    BRAND_OUT.mkdir(parents=True, exist_ok=True)
    PUBLIC.mkdir(parents=True, exist_ok=True)
    for kind in MASTERS:
        for colour in COLOURS:
            out = BRAND_OUT / f"{kind}-{colour}.png"
            scaled(trimmed(master(kind, colour)), HEIGHTS[kind]).save(out, optimize=True)
            print("wrote", out.relative_to(REPO))
    big = square_icon(512)
    big.save(PUBLIC / "icon-512.png", optimize=True)
    big.resize((192, 192), Image.LANCZOS).save(PUBLIC / "icon-192.png", optimize=True)
    big.resize((180, 180), Image.LANCZOS).save(PUBLIC / "apple-touch-icon.png", optimize=True)
    square_icon(256).save(PUBLIC / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
    print("wrote frontend/public icons")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
