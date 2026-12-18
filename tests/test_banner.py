from injester.ui import logo_art
from injester.ui.banner import pick_logo, supports_braille


def test_art_is_rectangular_braille():
    for lines in (logo_art.LARGE, logo_art.SMALL):
        assert len({len(line) for line in lines}) == 1
        assert all(0x2800 <= ord(ch) <= 0x28FF for line in lines for ch in line)


def test_logo_follows_terminal():
    assert supports_braille("utf-8") and not supports_braille("cp1252")
    large, side = pick_logo(120, "utf-8")
    assert side and len(large.plain.splitlines()[0]) == len(logo_art.LARGE[0])
    small, side = pick_logo(90, "utf-8")
    assert side and len(small.plain.splitlines()[0]) == len(logo_art.SMALL[0])
    _, side = pick_logo(60, "utf-8")
    assert not side
    text, _ = pick_logo(120, "cp1252")
    assert "o   o   o" in text.plain
