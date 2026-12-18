from typer.testing import CliRunner

from injester import __version__
from injester.cli.app import app

runner = CliRunner()


def test_version():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout


def test_banner_on_bare_command():
    result = runner.invoke(app, [])
    assert result.exit_code == 0
    assert "inJester" in result.stdout and "/ commands" in result.stdout


def test_doctor_lists_folders():
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0
    for key in ("config", "cache", "state"):
        assert key in result.stdout


def test_every_command_has_a_help_page_that_renders():
    """Help text is Rich markup: an unescaped [/x] once crashed `import --help`."""
    from typer.main import get_command
    from typer.testing import CliRunner

    from injester.cli.app import app

    names = sorted(get_command(app).commands)  # type: ignore[attr-defined]
    assert {"import", "discover", "publicapis", "kaggle"} <= set(names)
    for name in names:
        result = CliRunner().invoke(app, [name, "--help"])
        assert result.exit_code == 0, f"{name} --help: {result.output[-300:]}"
