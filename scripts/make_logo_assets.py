"""Build every logo asset from the original artwork. Dev-only; run with:

    uv run --with pillow scripts/make_logo_assets.py [--font PATH]

The wordmark uses "Good Times" by Typodermic Fonts (free desktop license: fine for
logos and images, but the font file must not be shipped, so it isn't in this repo).
Get it from https://www.dafont.com/good-times.font and install it, or pass --font.

Writes:
  docs/assets/logo-dark.png      white jester on transparent (for dark themes)
  docs/assets/logo-light.png     dark jester on transparent (for light themes)
  docs/assets/banner-dark.png    logo + "inJester" wordmark, for dark themes
  docs/assets/banner-light.png   same, for light themes
  src/injester/ui/logo_art.py    terminal art (braille), so the app needs no Pillow
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFont

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "docs" / "assets"
ORIGINAL = ASSETS / "injester-logo-original.png"
ART_MODULE = ROOT / "src" / "injester" / "ui" / "logo_art.py"

LIGHT_INK = (24, 24, 27)  # jester colour on light backgrounds
WORD_DARK = (240, 240, 245)  # wordmark on dark backgrounds
WORD_LIGHT = (24, 24, 27)
ACCENT = (215, 95, 215)  # the shell's magenta, for "in"

FONT_NAME = "Good Times Rg.otf"
FONT_DIRS = [
    Path.home() / ".local/share/fonts",
    Path.home() / "Library/Fonts",
    Path("/usr/share/fonts"),
    Path("C:/Windows/Fonts"),
]


def find_font() -> str | None:
    for d in FONT_DIRS:
        hits = list(d.rglob(FONT_NAME)) if d.is_dir() else []
        if hits:
            return str(hits[0])
    return None


def cropped_luma() -> Image.Image:
    luma = Image.open(ORIGINAL).convert("L")
    inner = luma.crop((4, 4, luma.width - 4, luma.height - 4))  # skip edge noise
    left, top, right, bottom = inner.point(lambda v: 255 if v > 60 else 0).getbbox()
    pad = 24
    return luma.crop(
        (max(0, left + 4 - pad), max(0, top + 4 - pad), right + 4 + pad, bottom + 4 + pad)
    )


def ink(luma: Image.Image, colour: tuple[int, int, int], invert_shading: bool) -> Image.Image:
    """Turn the white-on-black artwork into coloured ink on transparency.

    Brightness becomes opacity, so the black outlines and background vanish and
    any page colour shows through them, just as black did in the original."""
    alpha = luma.point(lambda v: 0 if v < 24 else min(255, round((v - 24) * 255 / 200)))
    out = Image.new("RGBA", luma.size, colour + (0,))
    if invert_shading:
        out.putalpha(alpha)
        return out
    shade = Image.merge("RGB", [luma, luma, luma])
    out = shade.convert("RGBA")
    out.putalpha(alpha)
    return out


def save_png(img: Image.Image, path: Path, width: int) -> None:
    h = round(img.height * width / img.width)
    img.resize((width, h), Image.LANCZOS).save(path, optimize=True)
    print(f"wrote {path.relative_to(ROOT)}  {width}x{h}  {path.stat().st_size // 1024} KB")


def banner(logo: Image.Image, word_rgb, font: str) -> Image.Image:
    logo_h = 360
    logo = logo.resize((round(logo.width * logo_h / logo.height), logo_h), Image.LANCZOS)
    size = 150  # Good Times is wide
    f_in = f_jester = ImageFont.truetype(font, size)
    gap = 48
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    w_in = probe.textlength("in", font=f_in)
    w_j = probe.textlength("Jester", font=f_jester)
    width = logo.width + gap + int(w_in + w_j) + 20
    canvas = Image.new("RGBA", (width, logo_h), (0, 0, 0, 0))
    canvas.alpha_composite(logo, (0, 0))
    draw = ImageDraw.Draw(canvas)
    # Vertically centre the text on the logo using the cap height of "J".
    top, bottom = draw.textbbox((0, 0), "J", font=f_jester)[1::2]
    y = (logo_h - (bottom - top)) // 2 - top
    x = logo.width + gap
    draw.text((x, y), "in", font=f_in, fill=ACCENT + (255,))
    draw.text((x + w_in, y), "Jester", font=f_jester, fill=word_rgb + (255,))
    return canvas


# ---- terminal art -------------------------------------------------------------

BRAILLE_BITS = [
    (0, 0, 0x01), (0, 1, 0x02), (0, 2, 0x04), (1, 0, 0x08),
    (1, 1, 0x10), (1, 2, 0x20), (0, 3, 0x40), (1, 3, 0x80),
]  # fmt: skip


def braille(luma: Image.Image, cols: int, contrast: float = 1.3) -> list[str]:
    """Braille art: each character is a 2x4 dot grid. Floyd-Steinberg dithering
    keeps the grey shading of the face and hat instead of a flat silhouette."""
    w = cols * 2
    h = max(4, round(luma.height * w / luma.width / 4) * 4)
    small = ImageEnhance.Contrast(luma.resize((w, h), Image.LANCZOS)).enhance(contrast)
    px = small.convert("1").load()
    lines = []
    for y in range(0, h, 4):
        row = ""
        for x in range(0, w, 2):
            code = sum(bit for dx, dy, bit in BRAILLE_BITS if px[x + dx, y + dy])
            row += chr(0x2800 + code)
        lines.append(row)
    while lines and not lines[-1].strip("\u2800"):
        lines.pop()
    while lines and not lines[0].strip("\u2800"):
        lines.pop(0)
    return lines


def preview(lines: list[str], path: Path) -> None:
    """Draw braille lines as dots so the art can be checked without a terminal."""
    cell_w, cell_h, r = 8, 16, 1.6
    img = Image.new("RGB", (len(lines[0]) * cell_w, len(lines) * cell_h), (12, 12, 16))
    d = ImageDraw.Draw(img)
    for row, line in enumerate(lines):
        for col, ch in enumerate(line):
            code = ord(ch) - 0x2800
            for dx, dy, bit in BRAILLE_BITS:
                if code & bit:
                    cx = col * cell_w + 2 + dx * 4
                    cy = row * cell_h + 2 + dy * 4
                    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(235, 235, 240))
    img.save(path)


def write_art_module(sizes: dict[str, list[str]]) -> None:
    body = [
        '"""Terminal art of the inJester logo. Generated by scripts/make_logo_assets.py;',
        'do not edit by hand."""',
        "",
    ]
    for name, lines in sizes.items():
        body.append(f"{name} = [")
        body += [f'    "{line}",' for line in lines]
        body.append("]")
        body.append("")
    ART_MODULE.write_text("\n".join(body), encoding="utf-8")
    print(
        f"wrote {ART_MODULE.relative_to(ROOT)}  "
        + ", ".join(f"{k} {len(v[0])}x{len(v)}" for k, v in sizes.items())
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--font", default=None, help="path to Good Times Rg.otf")
    parser.add_argument("--preview-dir", type=Path, default=None)
    args = parser.parse_args()
    font = args.font or find_font()
    if not font:
        parser.error(f"{FONT_NAME} not found: install Good Times (see the top of this file)")

    luma = cropped_luma()
    dark = ink(luma, (255, 255, 255), invert_shading=False)
    light = ink(luma, LIGHT_INK, invert_shading=True)
    save_png(dark, ASSETS / "logo-dark.png", 512)
    save_png(light, ASSETS / "logo-light.png", 512)
    for name, logo, word in (("dark", dark, WORD_DARK), ("light", light, WORD_LIGHT)):
        img = banner(logo, word, font)
        save_png(img, ASSETS / f"banner-{name}.png", 900)

    sizes = {"LARGE": braille(luma, 44), "SMALL": braille(luma, 30)}
    write_art_module(sizes)
    if args.preview_dir:
        for name, lines in sizes.items():
            preview(lines, args.preview_dir / f"art-{name.lower()}.png")


if __name__ == "__main__":
    main()
