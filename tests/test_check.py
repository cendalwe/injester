import gzip
import json
import os
import zipfile

import pytest

from injester.check import check, entropy


def verdict(path):
    return check(path).verdict


def texts(path):
    return " | ".join(f.text for f in check(path).findings)


def test_good_files_pass(tmp_path):
    (tmp_path / "a.csv").write_text("x,y\n1,2\n3,4\n", encoding="utf-8")
    (tmp_path / "a.json").write_text(json.dumps([{"a": 1}, {"a": 2}]), encoding="utf-8")
    (tmp_path / "a.jsonl").write_text('{"a":1}\n{"a":2}\n', encoding="utf-8")
    (tmp_path / "a.xml").write_text("<r><i>1</i><i>2</i></r>", encoding="utf-8")
    (tmp_path / "a.md").write_text("# Title\n\ntext\n", encoding="utf-8")
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.7\n1 0 obj\n%%EOF\n")
    with zipfile.ZipFile(tmp_path / "a.zip", "w") as z:
        z.writestr("x.csv", "a\n1\n")
    (tmp_path / "a.gz").write_bytes(gzip.compress(b"hello\n" * 100))
    footer = b"\x00" * 20
    (tmp_path / "a.parquet").write_bytes(
        b"PAR1" + b"\x01" * 50 + footer + (20).to_bytes(4, "little") + b"PAR1"
    )
    for name in (
        "a.csv",
        "a.json",
        "a.jsonl",
        "a.xml",
        "a.md",
        "a.pdf",
        "a.zip",
        "a.gz",
        "a.parquet",
    ):
        assert verdict(tmp_path / name) == "OK", (name, texts(tmp_path / name))
    assert "2 rows × 2 columns" in texts(tmp_path / "a.csv")
    assert "a list of 2 items" in texts(tmp_path / "a.json")


def test_missing_empty_and_blank(tmp_path):
    assert "not found" in texts(tmp_path / "nope.csv")
    assert "folder" in texts(tmp_path)
    (tmp_path / "e.csv").write_bytes(b"")
    (tmp_path / "z.json").write_bytes(b"\x00" * 5000)
    (tmp_path / "w.md").write_text("  \n\n\t", encoding="utf-8")
    assert "0 bytes" in texts(tmp_path / "e.csv")
    assert "zeros" in texts(tmp_path / "z.json")
    assert "whitespace" in texts(tmp_path / "w.md")
    for name in ("e.csv", "z.json", "w.md"):
        assert verdict(tmp_path / name) == "BAD"


def test_random_bytes_look_encrypted(tmp_path):
    (tmp_path / "data.csv").write_bytes(os.urandom(50_000))
    (tmp_path / "data").write_bytes(os.urandom(50_000))
    assert verdict(tmp_path / "data.csv") == "BAD"
    assert "encrypted" in texts(tmp_path / "data.csv")
    assert verdict(tmp_path / "data") == "BAD"  # no suffix: judged by its bytes


def test_compressed_formats_may_have_high_entropy(tmp_path):
    with zipfile.ZipFile(tmp_path / "a.zip", "w") as z:
        z.writestr("noise.bin", os.urandom(100_000))
    r = check(tmp_path / "a.zip")
    assert r.verdict == "OK"
    assert any(f.level == "note" and "entropy" in f.text for f in r.findings)


@pytest.mark.parametrize(
    ("name", "content", "expect", "words"),
    [
        ("cut.json", b'{"data": [1, 2', "BAD", "cut short"),
        ("empty.json", b"[]", "WARN", "no data"),
        ("ragged.csv", b"a,b\n1,2\n3\n", "WARN", "have 2 columns"),
        ("header.csv", b"a,b\n", "WARN", "header only"),
        ("bad.xml", b"<r><i></r>", "BAD", "doesn't parse"),
        ("cut.pdf", b"%PDF-1.4\nstuff", "WARN", "%%EOF"),
        ("fake.pdf", b"hello there", "BAD", "not a PDF"),
        ("cut.parquet", b"PAR1" + b"\x01" * 40, "BAD", "cut short"),
        ("bad.jsonl", b'{"a":1}\nnope\n', "BAD", "line 2"),
        ("latin.md", "olá\n".encode("latin-1"), "WARN", "UTF-8"),
        ("x.csv.part", b"a,b\n1,2\n", "WARN", "unfinished"),
    ],
)
def test_broken_files(tmp_path, name, content, expect, words):
    (tmp_path / name).write_bytes(content)
    r = check(tmp_path / name)
    assert r.verdict == expect, texts(tmp_path / name)
    assert words in texts(tmp_path / name)


def test_damaged_zip(tmp_path):
    good = tmp_path / "a.zip"
    with zipfile.ZipFile(good, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("x.txt", "hello " * 1000)
    data = bytearray(good.read_bytes())
    data[40:60] = b"\xff" * 20  # inside the compressed member
    good.write_bytes(bytes(data))
    assert verdict(good) == "BAD"


def test_entropy_scale():
    assert entropy(b"") == 0
    assert entropy(b"aaaa") == 0
    assert 7.9 < entropy(os.urandom(100_000)) <= 8


def test_check_command_exit_codes(tmp_path):
    from typer.testing import CliRunner

    from injester.cli.app import app

    (tmp_path / "ok.csv").write_text("a\n1\n", encoding="utf-8")
    (tmp_path / "e.csv").write_text("", encoding="utf-8")
    runner = CliRunner()
    assert runner.invoke(app, ["check", str(tmp_path / "ok.csv")]).exit_code == 0
    res = runner.invoke(app, ["check", str(tmp_path / "e.csv")])
    assert res.exit_code == 1 and "BAD" in res.output


def test_shell_check_finds_files_in_the_target(tmp_path, monkeypatch, capsys):
    from injester.cli.shell import Shell

    target = tmp_path / "out"
    (target / "S-x").mkdir(parents=True)
    (target / "S-x" / "d.csv").write_text("a\n1\n", encoding="utf-8")
    Shell(cwd=tmp_path / "elsewhere", out=target).handle("/check S-x/d.csv")
    assert "OK" in capsys.readouterr().out
