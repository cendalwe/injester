"""The jester: braille art of the logo, with a plain-text fallback."""

from __future__ import annotations

from rich.text import Text

from injester.ui import logo_art

ART_STYLE = "#d0d0d8"

# Plain-text logo for terminals that can't show braille (e.g. legacy Windows consoles).
TEXT_LOGO = [
    ("  o   o   o  ", "bold yellow"),
    ("   \\  |  /   ", "magenta"),
    ("  .-'-'-'-.  ", "magenta"),
    (" ( ^     ^ ) ", "bold white"),
    ("  \\  \\_/  /  ", "bold white"),
    ("   '-----'   ", "magenta"),
]


def supports_braille(encoding: str | None) -> bool:
    try:
        "\u28ff".encode(encoding or "ascii")
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def text_logo() -> Text:
    return Text("\n").join(Text(line, style=style) for line, style in TEXT_LOGO)


def art(size: str) -> Text:
    lines = logo_art.LARGE if size == "large" else logo_art.SMALL
    return Text("\n".join(lines), style=ART_STYLE, no_wrap=True)


def wordmark() -> Text:
    return Text.assemble(("in", "#d75fd7"), ("Jester", "bold"))


def pick_logo(width: int, encoding: str | None) -> tuple[Text, bool]:
    """Choose a logo for the terminal. Returns (logo, side_by_side)."""
    if not supports_braille(encoding):
        return text_logo(), True
    if width >= 108:
        return art("large"), True
    if width >= 86:
        return art("small"), True
    if width >= 40:
        return art("small"), False
    return text_logo(), False
