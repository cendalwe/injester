"""/browse: walk the output target with the arrow keys (or h j k l) and check files."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from prompt_toolkit.application import Application
from prompt_toolkit.data_structures import Point
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.styles import Style

from injester.changes import Summary, report, summary
from injester.check import Report, check, lines
from injester.history import HistoryError
from injester.sources.files import human

UNFINISHED = (".part", ".tmp")
MARK = {"ok": "✓", "note": "·", "warn": "!", "bad": "✗", "dim": " "}

STYLE = Style.from_dict(
    {
        "head": "bold #d75fd7",
        "path": "#d0d0d0",
        "dir": "bold #5fafff",
        "file": "#d0d0d0",
        "unfinished": "#d7af5f",
        "meta": "#8a8a8a",
        "sel": "bg:#5f005f #ffffff bold",
        "foot": "#8a8a8a",
        "key": "bold #d7af5f",
        "ask": "bold #ffffff",
        "ok": "#5fd75f",
        "note": "#5fafd7",
        "warn": "#d7af5f",
        "bad": "bold #ff5f5f",
        "dim": "#8a8a8a",
    }
)


@dataclass(frozen=True)
class Entry:
    path: Path
    is_dir: bool
    size: int
    mtime: float

    @property
    def unfinished(self) -> bool:
        return not self.is_dir and self.path.suffix in UNFINISHED


def list_dir(folder: Path) -> list[Entry]:
    """Folders first, then files, each by name; unreadable entries are skipped."""
    out: list[Entry] = []
    try:
        children = list(folder.iterdir())
    except OSError:
        return out
    for p in children:
        try:
            st = p.stat()
            out.append(Entry(p, p.is_dir(), st.st_size, st.st_mtime))
        except OSError:
            continue
    out.sort(key=lambda e: (not e.is_dir, e.path.name.lower()))
    return out


@dataclass
class Browser:
    """The state and the moves; the keys only call these, so tests can too."""

    root: Path
    here: Path = field(init=False)
    entries: list[Entry] = field(init=False, default_factory=list)
    index: int = 0
    asking: bool = False  # "Check this file?" is on screen
    report: Report | None = None  # a check result is on screen
    message: str = ""
    cwd: Path = field(default_factory=Path.cwd)  # where change reports are written
    changes: Summary | None = None  # the checked file's change history, if any
    written: Path | None = None  # the change report just written

    def __post_init__(self) -> None:
        self.root = self.root.resolve()
        self.here = self.root
        self.refresh()

    def refresh(self) -> None:
        self.entries = list_dir(self.here)
        self.index = min(self.index, max(len(self.entries) - 1, 0))

    @property
    def current(self) -> Entry | None:
        return self.entries[self.index] if self.entries else None

    @property
    def where(self) -> str:
        rel = self.here.relative_to(self.root).as_posix()
        return self.root.name + ("" if rel == "." else "/" + rel)

    # -- moves

    def move(self, step: int) -> None:
        if self.entries:
            self.index = max(0, min(len(self.entries) - 1, self.index + step))
        self.message = ""

    def top(self) -> None:
        self.index = 0

    def bottom(self) -> None:
        self.index = max(len(self.entries) - 1, 0)

    def forward(self) -> None:
        """Right / l / Enter: open a folder, or offer to check a file."""
        entry = self.current
        self.message = ""
        if entry is None:
            return
        if entry.is_dir:
            self.here = entry.path
            self.index = 0
            self.refresh()
            if not self.entries:
                self.message = "empty folder"
        else:
            self.asking = True

    def back(self) -> None:
        """Left / h: up one folder, never above the target; lands on the folder we left."""
        if self.here == self.root:
            self.message = "this is the top of the output target"
            return
        left = self.here
        self.here = self.here.parent
        self.refresh()
        self.index = next((i for i, e in enumerate(self.entries) if e.path == left), 0)
        self.message = ""

    def answer(self, yes: bool) -> None:
        self.asking = False
        if yes and self.current is not None:
            self.report = check(self.current.path)
            self.changes = summary(self.current.path)
            self.written = None

    def write_changes(self) -> None:
        if self.changes is None or self.current is None:
            return
        try:
            self.written = report(self.current.path, self.cwd)
        except (HistoryError, OSError) as exc:
            self.message = f"couldn't write the change report: {exc}"

    def close_report(self) -> None:
        self.report = None
        self.changes = self.written = None
        self.refresh()  # the folder may have changed meanwhile

    # -- drawing

    def header(self) -> StyleAndTextTuples:
        return [("class:head", " inJester · output target  "), ("class:path", self.where)]

    def body(self) -> StyleAndTextTuples:
        if self.report is not None:
            out: StyleAndTextTuples = [("", "\n")]
            for n, (level, text) in enumerate(lines(self.report)):
                lead = "  " if n == 0 else f"    {MARK[level]} "
                out.append((f"class:{level}", lead + text + "\n"))
            out.append(("class:dim", f"\n    {self.report.path}\n"))
            if self.changes is not None:
                out.append(("class:warn", f"\n  ⚠ This file {self.changes.line()}.\n"))
                if self.written is not None:
                    out.append(("class:ok", f"  ✓ Change report written: {self.written}\n"))
                else:
                    out.append(("class:ask", "  Press r for a change report.\n"))
            if self.message:
                out.append(("class:bad", f"  {self.message}\n"))
            return out
        if not self.entries:
            return [("class:meta", "  (nothing here yet)\n")]
        width = max(len(e.path.name) for e in self.entries) + 2
        width = min(width, 60)
        out = []
        for i, e in enumerate(self.entries):
            name = e.path.name + ("/" if e.is_dir else "")
            if len(name) > width:
                name = name[: width - 1] + "…"
            when = datetime.fromtimestamp(e.mtime).strftime("%Y-%m-%d %H:%M")
            size = "" if e.is_dir else human(e.size)
            flag = "  unfinished download" if e.unfinished else ""
            sel = i == self.index
            style = "dir" if e.is_dir else ("unfinished" if e.unfinished else "file")
            mark = "›" if sel else " "
            line = f" {mark} {name:<{width}} {size:>9}  {when}{flag}"
            out.append(("class:sel" if sel else f"class:{style}", line + "\n"))
        return out

    def footer(self) -> StyleAndTextTuples:
        if self.asking and self.current is not None:
            return [
                ("class:ask", f" Check {self.current.path.name}? "),
                ("class:key", "Y"),
                ("class:foot", "/n"),
            ]
        if self.report is not None:
            if self.changes is not None and self.written is None:
                return [
                    ("class:key", " r "),
                    ("class:foot", "change report   "),
                    ("class:foot", "any other key: back to the list"),
                ]
            return [("class:foot", " any key: back to the list")]
        keys = [("↑↓ jk", "move"), ("→ l", "open / check"), ("← h", "up"), ("q", "quit")]
        out: StyleAndTextTuples = []
        for k, what in keys:
            out += [("class:key", f" {k} "), ("class:foot", f"{what}  ")]
        if self.message:
            out += [("class:warn", f"  {self.message}")]
        return out

    # -- the app

    def cursor(self) -> Point:
        return Point(0, self.index if self.report is None else 0)

    def bindings(self) -> KeyBindings:
        kb = KeyBindings()

        def handled(fn):
            """Route a key: an open question or report takes any key first."""

            def handler(event: KeyPressEvent) -> None:
                key = event.key_sequence[0].key
                if self.asking:
                    if key in ("y", "Y", "enter", "right", "l"):
                        self.answer(True)
                    elif key in ("n", "N", "escape", "q", "left", "h", "c-c"):
                        self.answer(False)
                    return
                if self.report is not None:
                    if key == "c-c":
                        event.app.exit()
                    elif key == "r" and self.changes is not None and self.written is None:
                        self.write_changes()
                    else:
                        self.close_report()
                    return
                fn(event)

            return handler

        def on(*keys: str, eager: bool = False):
            def deco(fn):
                for k in keys:
                    kb.add(k, eager=eager)(handled(fn))
                return fn

            return deco

        @on("up", "k")
        def _(e):
            self.move(-1)

        @on("down", "j")
        def _(e):
            self.move(1)

        @on("pageup")
        def _(e):
            self.move(-10)

        @on("pagedown")
        def _(e):
            self.move(10)

        @on("home", "g")
        def _(e):
            self.top()

        @on("end", "G")
        def _(e):
            self.bottom()

        @on("right", "l", "enter")
        def _(e):
            self.forward()

        @on("left", "h", "backspace")
        def _(e):
            self.back()

        @on("q", "escape", "c-c", eager=True)
        def _(e):
            e.app.exit()

        @on("y", "Y", "n", "N", "r")
        def _(e):
            pass  # only used to answer a question

        @kb.add("<any>")
        def _(e):
            if self.asking or self.report is not None:
                handled(lambda ev: None)(e)

        return kb

    def app(self, **kwargs) -> Application:
        body = Window(
            FormattedTextControl(self.body, get_cursor_position=self.cursor, focusable=True),
            always_hide_cursor=True,
        )
        layout = Layout(
            HSplit(
                [
                    Window(FormattedTextControl(self.header), height=1),
                    Window(height=1, char="─", style="class:meta"),
                    body,
                    Window(height=1, char="─", style="class:meta"),
                    Window(FormattedTextControl(self.footer), height=1),
                ]
            ),
            focused_element=body,
        )
        app: Application = Application(
            layout=layout, key_bindings=self.bindings(), style=STYLE, full_screen=True, **kwargs
        )
        app.ttimeoutlen = 0.05  # Esc reacts at once
        return app


def browse(root: Path, cwd: Path | None = None) -> None:
    Browser(root, cwd=cwd or Path.cwd()).app().run()
