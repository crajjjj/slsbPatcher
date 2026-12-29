"""The slsbPatcher window, laid out like Pandora: on the left everything that can be patched
or converted, ticked or unticked; on the right the report; one big Run button at the bottom.

Opening the window reads the load order and previews at once; every tick refreshes the
preview; Run writes the output. Settings live beside the exe (slsbPatcher.settings.json).

Two pages share the window, the output folder and the Run button: the scenes (App) and the
armor keywords (armorgui.ArmorPage). One works at a time; Run belongs to the page shown.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import sys
import threading
import traceback
import webbrowser
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import __version__, actionlog, armor, convert, engine, gamedata, i18n, install, runlog, scenebuilder
from .armorgui import ArmorPage, KeywordList
from .widgets import CHECKED, MIXED, UNCHECKED, open_folder as _open_folder

_ = i18n._
_n = i18n._n
_fmt = i18n._fmt

NEXUS = "https://www.nexusmods.com/skyrimspecialedition/mods/202287"
ICON = Path(__file__).with_name("icon.ico")  # and icon.png beside it
THEMES = {
    "dark": dict(bg="#1c1b24", panel="#262531", field="#2e2d3b", text="#ebe9f3", muted="#9d9aae", off="#66637a",
                 accent="#8b7cf6", accent_dark="#7566e0", accent_text="#ffffff", select="#3b3656", border="#3a384c",
                 good="#7ad39a", warn="#f0b35c"),
    "light": dict(bg="#f3f2f8", panel="#ffffff", field="#ffffff", text="#1d1c26", muted="#6c6a7c", off="#a9a6b8",
                  accent="#6f5ce6", accent_dark="#5d4bd0", accent_text="#ffffff", select="#e4e0fb", border="#d8d5e6",
                  good="#2f9a5d", warn="#b7791f"),
}
MONO = ("Consolas", 10)  # the report holds scene names, tags and event names: always English data


def ui_fonts() -> tuple[tuple, tuple, tuple]:
    """(text, bold, big) in a family that has the glyphs of the language in use.

    Segoe UI has no Chinese glyphs and Windows falls back one glyph at a time, which looks
    ragged; Microsoft YaHei UI is Windows' own Chinese UI face.  MONO stays Consolas: the
    report is data, not prose.

    Bold is a weight, not a family: "Segoe UI Semibold" exists as a family, "Microsoft YaHei
    UI Semibold" does not, and naming a family Tk cannot find falls back to SimSun at normal
    weight (measured: tkfont.Font(...).actual("family") == "\u5b8b\u4f53").
    """
    if i18n.current().startswith("zh"):
        return ("Microsoft YaHei UI", 10), ("Microsoft YaHei UI", 10, "bold"), ("Microsoft YaHei UI", 14, "bold")
    return ("Segoe UI", 10), ("Segoe UI Semibold", 10), ("Segoe UI Semibold", 14)


def _set_icon(root: tk.Tk) -> None:
    """For the window, its dialogs and the taskbar."""
    try:
        if os.name == "nt":  # picks the drawing made for each size
            root.iconbitmap(default=str(ICON))
        else:
            root.iconphoto(True, tk.PhotoImage(master=root, file=str(ICON.with_suffix(".png"))))
    except tk.TclError:
        pass  # Tk's own feather, then


def _load_settings() -> dict:
    try:
        return json.loads(install.settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_settings(settings: dict) -> None:
    try:
        path = install.settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    except OSError:
        pass


# A count and its noun are one msgid: "3 registries" has no Chinese equivalent built from
# "3" and "registries", so each phrase below is translated whole, number included.
def _scenes(count: int) -> str:
    return _fmt(_n("%(n)d scene", "%(n)d scenes", count), n=count)


def _registries(count: int) -> str:
    return _fmt(_n("%(n)d registry", "%(n)d registries", count), n=count)


def _packs(count: int) -> str:
    return _fmt(_n("%(n)d pack", "%(n)d packs", count), n=count)


def _files(count: int) -> str:
    return _fmt(_n("%(n)d file", "%(n)d files", count), n=count)


def _problems(count: int) -> str:
    return _fmt(_n("%(n)d problem", "%(n)d problems", count), n=count)


def _joined(parts: list[str]) -> str:
    """Phrases that are already translated, joined the way this language writes a list."""
    return _(", ").join(parts)


def _sentences(parts: list[str]) -> str:
    """Whole sentences, already translated, set one after another.

    The space between them is not a msgid on purpose: gettext reads an empty msgstr as "not
    translated" and falls back to the msgid, so " " could never be translated away.
    """
    return " ".join(parts)


def _line_count(actionlog_file) -> str:
    """One row of the log column: how many lines, and how many of them add or remove a tag."""
    return _fmt("%(lines)d (%(adds)d+ %(removes)d-)", lines=len(actionlog_file.lines),
                adds=actionlog_file.adds, removes=actionlog_file.removes)


def _describe_input(path: Path) -> str:
    try:
        if not path.is_dir():
            return _("folder not found")
        instance = gamedata.Mo2Instance.read(path)
        layers = gamedata.mo2_layers(path)
        if layers is not None:
            mods = sum(not layer.name.startswith("(") for layer in layers)
            enabled = _fmt(_n("%(n)d enabled mod", "%(n)d enabled mods", mods), n=mods)
            if instance:
                return _fmt("MO2, profile %(profile)s, %(mods)s",
                            profile=instance.selected_profile(), mods=enabled)
            return _fmt("MO2 profile, %(mods)s", mods=enabled)
        if gamedata.looks_like_data(path):
            return _("one mod / Data folder")
        return _fmt("folder of %(n)d pack folders", n=len(gamedata.layers_for_input(path)))
    except Exception as error:  # a bad folder must not break the window
        return _fmt("unreadable: %(error)s", error=error)


@dataclass
class PackRow:
    key: str                 # json file name (lower), or "reg:" + registry rel path (lower)
    name: str
    mod: str
    count: str
    json_index: int | None = None
    reg_index: int | None = None


@dataclass
class LogRow:
    key: str                 # file name, lower
    name: str
    source: str
    lines: str
    installed: bool
    path: Path


class _QueueHandler(logging.Handler):
    def __init__(self, messages: queue.Queue):
        super().__init__(logging.INFO)
        self.messages = messages

    def emit(self, record):
        self.messages.put(("log", self.format(record)))


class App:
    def __init__(self, root: tk.Tk, inputs: list[Path]):
        self.root = root
        self.settings = _load_settings()
        s = self.settings
        self.theme = s.get("theme", "dark")
        self.colors = THEMES[self.theme]
        self.messages: queue.Queue = queue.Queue()
        self.busy, self.job = False, "scenes"  # one job at a time, and the page it is for
        self.pending: dict[str, str] = {}  # page -> what to do there once the running job is done
        # Each page's status line and Run button. The button text is translated here: _say()
        # writes it back whenever a page is shown, so a plain "Run" would undo the translation.
        self.said = {"scenes": ["", _("Run")], "armor": ["", _("Run")]}
        self.old: set[str] = set()  # pages to preview again when they are shown: an option changed
        self.page = "scenes"
        self.scanned: engine.Scan | None = None
        self.scan_key: tuple | None = None
        self.outcome: engine.Outcome | None = None
        self.rows: list[PackRow] = []
        self.log_rows: list[LogRow] = []
        self._preview_job: str | None = None

        self.inputs = inputs or [Path(p) for p in s.get("inputs", [])] or install.default_inputs()
        self.extra_logs = [Path(p) for p in s.get("logs", [])]
        self.skip_logs = set(s.get("skip_logs", []))
        self.skip_packs = set(s.get("skip_packs", []))
        self.skip_registries = set(s.get("skip_registries", []))
        self.skip_animations: list[str] = list(s.get("skip_animations", []))  # names, or * patterns
        self.reconvert = set(s.get("reconvert", []))
        self.update_dirs = [Path(p) for p in s.get("update", [])]
        self.out = s.get("out") or str(install.default_out())  # saved only when chosen: the default depends on how it starts
        self.zip = bool(s.get("zip", False))
        self.patch = bool(s.get("patch", True))
        self.placement = bool(s.get("placement", True))
        self.convert = bool(s.get("convert", True))
        self.official = bool(s.get("official_tags", False))
        self.author = s.get("author", "")
        self.scene_builder = s.get("scene_builder", "")
        saved = s.get("language")  # the choice in Options, "" for the language of Windows; shows after a restart
        self.language = saved if isinstance(saved, str) else ""
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._fill_page())
        self.status_var = tk.StringVar()

        root.title(f"slsbPatcher {__version__}")
        _set_icon(root)
        root.minsize(1100, 720)
        geometry = s.get("geometry", "")
        placed = re.fullmatch(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", geometry)
        # A remembered place on a screen that is gone would open the window out of sight.
        if placed and 0 <= int(placed.group(3)) < root.winfo_screenwidth() - 200 \
                and 0 <= int(placed.group(4)) < root.winfo_screenheight() - 200:
            root.geometry(geometry)
        else:
            root.geometry("1380x860")
        root.report_callback_exception = self._callback_failed
        self._build()
        if s.get("page") == "armor":
            self.page = "armor"
            self.pages.select(1)
        self._apply_theme()

        handler = _QueueHandler(self.messages)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logging.getLogger("slsbpatcher").addHandler(handler)
        if logging.getLogger("slsbpatcher").level in (logging.NOTSET, logging.WARNING):
            logging.getLogger("slsbpatcher").setLevel(logging.INFO)
        root.protocol("WM_DELETE_WINDOW", self._close)
        self._poll_job = root.after(100, self._poll)
        if self.inputs:
            root.after(150, lambda: self._start("preview"))
        else:
            for page in self.said:
                self._set_report(_("No load order yet.\n\nMenu > Options: add your MO2 profile folder (for example "
                                   "MO2\\profiles\\Default), a Data folder, or a folder of extracted SLAL packs."), page)
                self._say(page, _("Menu > Options to add your load order."))

    # ------------------------------------------------------------------ layout

    def _build(self) -> None:
        root = self.root
        self.ui, self.ui_bold, self.big = ui_fonts()
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        top = self.topbar = tk.Frame(root)
        top.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 4))
        top.columnconfigure(2, weight=1)
        self.menu_button = tk.Button(top, text=_("Menu"), command=self._show_menu)
        self.menu_button.grid(row=0, column=0, padx=(0, 4))
        self.about_button = tk.Button(top, text=_("About"), command=self._about)
        self.about_button.grid(row=0, column=1)
        search = ttk.Frame(top)
        search.grid(row=0, column=2)
        ttk.Entry(search, textvariable=self.search_var, width=44, font=self.ui).pack(side="left", ipady=3)
        ttk.Label(search, text=" ⌕", font=(self.ui[0], 12)).pack(side="left")
        self.theme_button = tk.Button(top, text="☾" if self.theme == "dark" else "☀", command=self._toggle_theme)
        self.theme_button.grid(row=0, column=3)

        self.pages = ttk.Notebook(root, style="Pages.TNotebook")
        self.pages.grid(row=1, column=0, sticky="nsew", padx=12, pady=4)
        self.panes = ttk.Panedwindow(self.pages, orient="horizontal")
        self.pages.add(self.panes, text=_("Scenes"))
        self.armor = ArmorPage(self, self.pages)
        self.pages.add(self.armor.panes, text=_("Armor keywords"))
        self.pages.bind("<<NotebookTabChanged>>", self._page_changed)
        left = ttk.Frame(self.panes)
        right = ttk.Frame(self.panes)
        self.panes.add(left, weight=3)
        self.panes.add(right, weight=2)

        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        self.caption = ttk.Label(left, style="Muted.TLabel")
        self.caption.grid(row=0, column=0, sticky="w", pady=(0, 4))
        vpanes = ttk.Panedwindow(left, orient="vertical")
        vpanes.grid(row=1, column=0, sticky="nsew")

        packs = ttk.Frame(vpanes)
        packs.columnconfigure(0, weight=1)
        packs.rowconfigure(1, weight=1)
        self.packs_label = ttk.Label(packs, text=_("SLAL packs and registries"), style="Title.TLabel")
        self.packs_label.grid(row=0, column=0, sticky="w", pady=(0, 2))
        self.packs_tree = self._tree(packs, (("tick", "", 34, False, "center"), ("num", "", 36, False, "e"),
                                             ("name", _("Name"), 210, True, "w"), ("mod", _("Mod"), 210, True, "w"),
                                             ("count", _("Animations"), 86, False, "e"),
                                             ("status", _("What happens"), 330, True, "w")))
        self.packs_tree.bind("<Button-1>", lambda e: self._on_click(e, self.packs_tree, self._pack_on, self._set_pack))
        self.packs_tree.bind("<Button-3>", self._pack_menu)
        self.packs_tree.bind("<Double-1>", self._pack_double_click)
        self.packs_tree.bind("<space>", lambda e: self._toggle_selected(self.packs_tree, self._pack_on, self._set_pack))
        vpanes.add(packs, weight=3)

        logs = ttk.Frame(vpanes)
        logs.columnconfigure(0, weight=1)
        logs.rowconfigure(1, weight=1)
        self.logs_label = ttk.Label(logs, text=_("SLATE action logs"), style="Title.TLabel")
        self.logs_label.grid(row=0, column=0, sticky="w", pady=(6, 2))
        self.logs_tree = self._tree(logs, (("tick", "", 34, False, "center"), ("num", "", 36, False, "e"),
                                           ("name", _("Name"), 230, True, "w"), ("source", _("From"), 210, True, "w"),
                                           ("lines", _("Lines"), 130, False, "e"),
                                           ("status", _("What happens"), 300, True, "w")))
        self.logs_tree.bind("<Button-1>", lambda e: self._on_click(e, self.logs_tree, self._log_on, self._set_log))
        self.logs_tree.bind("<Button-3>", self._log_menu)
        self.logs_tree.bind("<space>", lambda e: self._toggle_selected(self.logs_tree, self._log_on, self._set_log))
        vpanes.add(logs, weight=1)

        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)
        self.tabs, self.report_text, self.changes_tree = self._result_tabs(right, (
            ("#0", _("What"), 360, "w"), ("added", _("Added"), 64, "e"), ("removed", _("Removed"), 70, "e"),
            ("detail", _("Details"), 220, "w")))

        self.status = ttk.Label(root, textvariable=self.status_var, style="Muted.TLabel")
        self.status.grid(row=2, column=0, sticky="w", padx=14, pady=(2, 4))
        self.run_button = tk.Button(root, text=_("Run"), command=lambda: self._start("run"), font=self.big, relief="flat",
                                    bd=0, cursor="hand2", pady=14)
        self.run_button.grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 12))

    @staticmethod
    def _result_tabs(parent, columns) -> tuple[ttk.Notebook, tk.Text, ttk.Treeview]:
        """The right side of a page: the Report text and the Changes tree."""
        tabs = ttk.Notebook(parent)
        tabs.grid(row=0, column=0, sticky="nsew")
        report = ttk.Frame(tabs, style="Panel.TFrame")
        report.columnconfigure(0, weight=1)
        report.rowconfigure(0, weight=1)
        text = tk.Text(report, wrap="none", font=MONO, relief="flat", padx=10, pady=8, bd=0, highlightthickness=0)
        text.grid(row=0, column=0, sticky="nsew")
        vbar = ttk.Scrollbar(report, orient="vertical", command=text.yview)
        vbar.grid(row=0, column=1, sticky="ns")
        hbar = ttk.Scrollbar(report, orient="horizontal", command=text.xview)
        hbar.grid(row=1, column=0, sticky="ew")
        text.configure(yscrollcommand=vbar.set, xscrollcommand=hbar.set)
        tabs.add(report, text=_("Report"))
        changes = ttk.Frame(tabs, style="Panel.TFrame")
        changes.columnconfigure(0, weight=1)
        changes.rowconfigure(0, weight=1)
        tree = ttk.Treeview(changes, columns=[c[0] for c in columns if c[0] != "#0"])
        for column, title, width, anchor in columns:
            tree.heading(column, text=title, anchor=anchor)
            tree.column(column, width=width, anchor=anchor, stretch=column in ("#0", "detail"))
        tree.grid(row=0, column=0, sticky="nsew")
        bar = ttk.Scrollbar(changes, orient="vertical", command=tree.yview)
        bar.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=bar.set)
        tabs.add(changes, text=_("Changes"))
        return tabs, text, tree

    def _page_changed(self, _event=None) -> None:
        page = "armor" if self.pages.index("current") == 1 else "scenes"
        if page == self.page:
            return
        self.page = page
        self._fill_page()  # the search box filters the page shown
        if not self.busy:
            self._say(page)
        scanned, key = (self.armor.scanned, self.armor.scan_key) if page == "armor" else (self.scanned, self.scan_key)
        if self.inputs and (scanned is None or key != self._scan_key(page) or page in self.old):
            self._start("preview")

    def _say(self, page: str, status: str | None = None, button: str | None = None) -> None:
        """Keep a page's status line and Run button; show them when it is the page shown."""
        said = self.said[page]
        said[0] = said[0] if status is None else status
        said[1] = said[1] if button is None else button
        if page == self.page:
            self.status_var.set(said[0])
            if not self.busy:
                self.run_button.configure(text=said[1])

    def _fill_page(self) -> None:
        self.armor.fill() if self.page == "armor" else self._fill_lists()

    def _changed(self) -> None:
        """A tick changed on the page shown."""
        self._fill_page()
        self._stale()

    def _tree(self, parent, columns) -> ttk.Treeview:
        tree = ttk.Treeview(parent, columns=[c[0] for c in columns], show="headings", selectmode="browse")
        for name, text, width, stretch, anchor in columns:
            tree.heading(name, text=text, anchor="center" if name == "tick" else anchor)
            tree.column(name, width=width, minwidth=width if not stretch else 60, stretch=stretch, anchor=anchor)
        tree.grid(row=1, column=0, sticky="nsew")
        bar = ttk.Scrollbar(parent, orient="vertical", command=tree.yview)
        bar.grid(row=1, column=1, sticky="ns")
        tree.configure(yscrollcommand=bar.set)
        return tree

    def _apply_theme(self) -> None:
        c = self.colors = THEMES[self.theme]
        self.ui, self.ui_bold, self.big = ui_fonts()
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", background=c["bg"], foreground=c["text"], font=self.ui, bordercolor=c["border"],
                        lightcolor=c["bg"], darkcolor=c["bg"], troughcolor=c["bg"], focuscolor=c["accent"])
        style.configure("TFrame", background=c["bg"])
        style.configure("Panel.TFrame", background=c["panel"])
        style.configure("TLabel", background=c["bg"], foreground=c["text"])
        style.configure("Muted.TLabel", foreground=c["muted"])
        style.configure("Title.TLabel", font=self.ui_bold)
        style.configure("TPanedwindow", background=c["bg"])
        style.configure("Sash", sashthickness=6, gripcount=0)
        style.configure("Treeview", background=c["panel"], fieldbackground=c["panel"], foreground=c["text"],
                        rowheight=26, borderwidth=0, relief="flat")
        style.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        style.map("Treeview", background=[("selected", c["select"])], foreground=[("selected", c["text"])])
        style.configure("Treeview.Heading", background=c["bg"], foreground=c["muted"], relief="flat",
                        font=self.ui_bold, padding=(6, 6), borderwidth=0)
        style.map("Treeview.Heading", background=[("active", c["bg"]), ("pressed", c["bg"])])
        style.configure("TScrollbar", background=c["panel"], troughcolor=c["bg"], bordercolor=c["bg"],
                        arrowcolor=c["muted"], relief="flat", gripcount=0)
        style.map("TScrollbar", background=[("active", c["select"]), ("pressed", c["select"])])
        style.configure("TNotebook", background=c["bg"], borderwidth=0, tabmargins=(0, 0, 0, 0))
        style.configure("TNotebook.Tab", background=c["bg"], foreground=c["muted"], padding=(16, 7),
                        font=self.ui_bold, borderwidth=0)
        style.map("TNotebook.Tab", background=[("selected", c["panel"])], foreground=[("selected", c["text"])],
                  expand=[("selected", (0, 0, 0, 0))],
                  padding=[("selected", (16, 7))])
        # The page bar: larger, and the page shown is marked by its color, not by a box.
        style.configure("Pages.TNotebook", background=c["bg"], borderwidth=0, tabmargins=(0, 0, 0, 6))
        style.configure("Pages.TNotebook.Tab", background=c["bg"], foreground=c["muted"], padding=(18, 8),
                        font=(self.ui_bold[0], 11) + tuple(self.ui_bold[2:]), borderwidth=0)
        style.map("Pages.TNotebook.Tab", background=[("selected", c["select"]), ("active", c["panel"])],
                  foreground=[("selected", c["text"])], expand=[("selected", (0, 0, 0, 0))],
                  padding=[("selected", (18, 8))])
        style.configure("TEntry", fieldbackground=c["field"], foreground=c["text"], insertcolor=c["text"],
                        bordercolor=c["border"], lightcolor=c["border"], darkcolor=c["border"], padding=(8, 4))
        # A readonly Combobox draws its own field: without this it keeps clam's white field and
        # light text, which is nearly unreadable on the dark theme.
        style.configure("TCombobox", fieldbackground=c["field"], background=c["panel"], foreground=c["text"],
                        arrowcolor=c["muted"], bordercolor=c["border"], lightcolor=c["border"],
                        darkcolor=c["border"], insertcolor=c["text"], padding=(8, 4))
        style.map("TCombobox",
                  fieldbackground=[("readonly", c["field"])],
                  foreground=[("readonly", c["text"])],
                  background=[("active", c["select"]), ("pressed", c["select"])],
                  arrowcolor=[("active", c["text"]), ("pressed", c["text"])])
        # The dropdown itself is a plain Tk Listbox, outside ttk's style system.
        for option, value in (("background", c["field"]), ("foreground", c["text"]),
                              ("selectBackground", c["select"]), ("selectForeground", c["text"])):
            self.root.option_add("*TCombobox*Listbox." + option, value, 80)
        style.configure("TButton", background=c["panel"], foreground=c["text"], bordercolor=c["border"],
                        lightcolor=c["panel"], darkcolor=c["panel"], padding=(12, 6), relief="flat")
        style.map("TButton", background=[("active", c["select"]), ("pressed", c["select"])])
        style.configure("TCheckbutton", background=c["bg"], foreground=c["text"], indicatorbackground=c["field"],
                        indicatorforeground=c["accent"], upperbordercolor=c["border"], lowerbordercolor=c["border"])
        style.map("TCheckbutton", background=[("active", c["bg"])],
                  indicatorbackground=[("selected", c["field"]), ("pressed", c["field"])])
        style.configure("TLabelframe", background=c["bg"], bordercolor=c["border"], relief="solid")
        style.configure("TLabelframe.Label", background=c["bg"], foreground=c["muted"], font=self.ui_bold)

        self.root.configure(bg=c["bg"])
        self.topbar.configure(bg=c["bg"])
        for button in (self.menu_button, self.about_button, self.theme_button):
            button.configure(bg=c["bg"], fg=c["text"], activebackground=c["select"], activeforeground=c["text"],
                             relief="flat", bd=0, font=self.ui_bold, padx=12, pady=6, cursor="hand2",
                             highlightthickness=0)
        self.theme_button.configure(text="☾" if self.theme == "dark" else "☀", font=(self.ui[0], 12))
        for text in (self.report_text, self.armor.report_text):
            text.configure(bg=c["panel"], fg=c["text"], insertbackground=c["text"],
                           selectbackground=c["select"], selectforeground=c["text"])
        self.run_button.configure(bg=c["accent"], fg=c["accent_text"], activebackground=c["accent_dark"],
                                  activeforeground=c["accent_text"], disabledforeground=c["accent_text"],
                                  highlightthickness=0)
        for tree in (self.packs_tree, self.logs_tree, self.armor.outfits_tree, self.armor.plugins_tree):
            tree.tag_configure("off", foreground=c["off"])
            tree.tag_configure("on", foreground=c["text"])
            tree.tag_configure("convert", foreground=c["good"])
            tree.tag_configure("reconvert", foreground=c["accent"])
            tree.tag_configure("warn", foreground=c["warn"])
        style.configure("Warn.TLabel", foreground=c["warn"], font=self.ui_bold)
        self.armor.preview.themed()

    def _toggle_theme(self) -> None:
        self.theme = "light" if self.theme == "dark" else "dark"
        self._apply_theme()
        self._remember()

    def _callback_failed(self, kind, value, tb) -> None:
        """A Tk callback raised. The windowed exe has no console, so log it and say so on screen."""
        logging.getLogger("slsbpatcher").error("".join(traceback.format_exception(kind, value, tb)))
        self.status_var.set(_fmt("Error: %(error)s (details in slsbPatcher.log)", error=value))

    # ------------------------------------------------------------------ menus and dialogs

    def _menu(self, parent: tk.Misc | None = None) -> tk.Menu:
        c = self.colors
        return tk.Menu(parent or self.root, tearoff=0, bg=c["panel"], fg=c["text"], activebackground=c["select"],
                       activeforeground=c["text"], relief="flat", bd=0, font=self.ui)

    def _show_menu(self) -> None:
        menu = self._menu()
        menu.add_command(label=_("Options..."), command=self._options)
        menu.add_command(label=_("Refresh preview"), command=lambda: self._start("preview", rescan=True))
        menu.add_separator()
        if self.page == "armor":
            items = ((_("outfits"), self.armor.outfits_tree, self.armor.set_outfit),
                     (_("plugins"), self.armor.plugins_tree, self.armor.set_plugin))
        else:
            items = ((_("packs"), self.packs_tree, self._set_pack),
                     (_("logs"), self.logs_tree, self._set_log))
        for what, tree, set_on in items:
            menu.add_command(label=_fmt("Tick all %(what)s", what=what),
                             command=lambda t=tree, s=set_on: self._set_all(t, s, True))
            menu.add_command(label=_fmt("Untick all %(what)s", what=what),
                             command=lambda t=tree, s=set_on: self._set_all(t, s, False))
        menu.add_separator()
        out = Path(self.out)
        menu.add_command(label=_("Open output folder"), command=lambda: _open_folder(out),
                         state="normal" if out.exists() else "disabled")
        menu.add_command(label=_("Open log file"), command=lambda: _open_folder(runlog.path()),
                         state="normal" if runlog.path().exists() else "disabled")
        menu.add_separator()
        menu.add_command(label=_("Exit"), command=self._close)
        x = self.menu_button.winfo_rootx()
        y = self.menu_button.winfo_rooty() + self.menu_button.winfo_height()
        menu.tk_popup(x, y)

    def _about(self) -> None:
        c = self.colors
        win = tk.Toplevel(self.root, bg=c["bg"])
        win.title(_("About slsbPatcher"))
        win.transient(self.root)
        win.resizable(False, False)
        body = ttk.Frame(win, padding=(20, 18, 24, 10))
        body.pack(fill="both")
        head = ttk.Frame(body)
        head.pack(anchor="w", pady=(0, 6))
        try:
            win.icon = tk.PhotoImage(master=win, file=str(ICON.with_suffix(".png"))).subsample(4)  # Tk keeps no reference
            ttk.Label(head, image=win.icon).pack(side="left", padx=(0, 14))
        except tk.TclError:
            pass
        name = ttk.Frame(head)
        name.pack(side="left")
        ttk.Label(name, text=f"slsbPatcher {__version__}", font=self.big).pack(anchor="w")
        ttk.Label(name, text=_("by crajjjj, GPL-3.0"), style="Muted.TLabel").pack(anchor="w")
        for title, text in (
                (_("Scenes"), _("Patches SexLab P+ scene registries with your SLATE action logs, and converts SLAL packs that "
                                "have no conversion yet.")),
                (_("Armor keywords"), _("Measures how much skin outfits show and gives the ones nobody tagged the keywords that "
                                        "Advanced Nudity Detection, SexLab Aroused, The New Gentleman, Schlongs of Skyrim, Skyrim "
                                        "Pubic Hair, Clothing and Armor Exposure (CAEKD) and Outfit Recognition Framework go by, "
                                        "and any item the ones you pick by hand. Keyword Item Distributor gives them out.")),
                (_("Built on"), _("SexLab Scene Builder (Scrab, I unpause, Miss Corruption, BabyImpala; Apache-2.0), the patch "
                                  "rules of SLATE NG (GPL-3.0), NumPy and lz4 (BSD).")),
                (_("This installation"), _fmt("%(installed)s\nSettings: %(settings)s\nLog: %(log)s",
                                              installed=install.describe() or _("Not installed in an MO2 instance."),
                                              settings=install.settings_path(), log=runlog.path()))):
            ttk.Label(body, text=title, style="Title.TLabel").pack(anchor="w", pady=(10, 2))
            ttk.Label(body, text=text, justify="left", wraplength=640).pack(anchor="w")
        buttons = ttk.Frame(win)
        buttons.pack(pady=(8, 16))
        ttk.Button(buttons, text=_("Nexus page"), command=lambda: webbrowser.open(NEXUS)).pack(side="left", padx=4)
        ttk.Button(buttons, text=_("Close"), command=win.destroy).pack(side="left", padx=4)
        win.wait_visibility()  # a grab on a window that is not mapped yet fails
        win.grab_set()

    def _options(self) -> None:
        dialog = OptionsDialog(self)
        if dialog.result == "scan":
            self.scanned, self.scan_key, self.outcome = None, None, None
            self.armor.forget()
            self._refresh_caption()
            if self.inputs:
                self._start("preview")
            else:
                self.rows, self.log_rows = [], []
                self._fill_lists()
        elif dialog.result == "preview":
            self.old = set(self.said)  # the other page previews with the new options when it is shown
            self.armor.take_rows()
            self._refresh_caption()
            self._stale()

    def _pack_menu(self, event) -> None:
        tree = self.packs_tree
        iid = tree.identify_row(event.y)
        if not iid or not self.scanned:
            return
        tree.selection_set(iid)
        row = next(r for r in self.rows if r.key == iid)
        menu = self._menu()
        if row.json_index is not None:
            item = self.scanned.slal[row.json_index]
            forced = item.covered and self._left_out(item) > 0  # left-out animations re-convert it anyway
            var = tk.BooleanVar(value=forced or item.winner.path.name.lower() in self.reconvert)
            menu.add_checkbutton(label=_("Re-convert (build its registry again, replacing the old one)"), variable=var,
                                 state="normal" if item.covered and not forced else "disabled",
                                 command=lambda: self._set_reconvert(item.winner.path.name.lower(), var.get()))
            menu.add_command(label=_("Choose animations..."), command=lambda: self._choose_animations(item))
            path = item.winner.path
        else:
            path = self.scanned.registries[row.reg_index].winner.path
        menu.add_command(label=_("Open containing folder"), command=lambda: _open_folder(path))
        menu.tk_popup(event.x_root, event.y_root)

    def _choose_animations(self, item: engine.SlalJson) -> None:
        if AnimationsDialog(self, item).changed:
            self._remember()
            self._fill_lists()
            self._stale()

    def _pack_double_click(self, event):
        tree = self.packs_tree
        iid = tree.identify_row(event.y)
        if not iid or tree.identify_column(event.x) == "#1" or not self.scanned:
            return None
        row = next(r for r in self.rows if r.key == iid)
        if row.json_index is not None:
            self._choose_animations(self.scanned.slal[row.json_index])
        return "break"

    def _left_out(self, item: engine.SlalJson) -> int:
        return sum(convert.left_out(name, self.skip_animations) for name, _ in item.animations)

    def _log_menu(self, event) -> None:
        tree = self.logs_tree
        iid = tree.identify_row(event.y)
        if not iid:
            return
        tree.selection_set(iid)
        row = self.log_rows[int(iid.split(":")[0])]
        menu = self._menu()
        menu.add_command(label=_("Open containing folder"), command=lambda: _open_folder(row.path))
        if not row.installed:
            menu.add_command(label=_("Remove this added log"), command=lambda: self._remove_log(row))
        menu.tk_popup(event.x_root, event.y_root)

    def _remove_log(self, row: LogRow) -> None:
        self.extra_logs = [p for p in self.extra_logs if p.resolve() != row.path.resolve()]
        self.scanned, self.scan_key = None, None
        self._start("preview")

    # ------------------------------------------------------------------ ticks

    def _pack_on(self, key: str) -> bool:
        return key[4:] not in self.skip_registries if key.startswith("reg:") else key not in self.skip_packs

    def _set_pack(self, key: str, on: bool) -> None:
        target, value = (self.skip_registries, key[4:]) if key.startswith("reg:") else (self.skip_packs, key)
        target.discard(value) if on else target.add(value)

    def _log_on(self, iid: str) -> bool:
        return self.log_rows[int(iid.split(":")[0])].key not in self.skip_logs

    def _set_log(self, iid: str, on: bool) -> None:
        key = self.log_rows[int(iid.split(":")[0])].key
        self.skip_logs.discard(key) if on else self.skip_logs.add(key)

    def _set_reconvert(self, name: str, on: bool) -> None:
        self.reconvert.discard(name) if not on else self.reconvert.add(name)
        self._fill_lists()
        self._stale()

    def _on_click(self, event, tree, is_on, set_on):
        if tree.identify_column(event.x) != "#1":
            return None
        region = tree.identify_region(event.x, event.y)
        if region == "heading":
            keys = tree.get_children()
            all_on = all(is_on(k) for k in keys)
            for key in keys:
                set_on(key, not all_on)
        elif region == "cell":
            iid = tree.identify_row(event.y)
            if not iid:
                return None
            set_on(iid, not is_on(iid))
        else:
            return None
        self._changed()
        return "break"

    def _toggle_selected(self, tree, is_on, set_on):
        for iid in tree.selection():
            set_on(iid, not is_on(iid))
        self._changed()
        return "break"

    def _set_all(self, tree, set_on, on: bool) -> None:
        for key in tree.get_children():
            set_on(key, on)
        self._changed()

    # ------------------------------------------------------------------ lists

    def _rows_from_scan(self) -> None:
        found = self.scanned
        self.rows = []
        if not found:
            self.log_rows = []
            return
        for index, item in enumerate(found.slal):
            self.rows.append(PackRow(item.winner.path.name.lower(), item.winner.path.name, item.winner.layer.name,
                                     str(len(item.animations)), json_index=index))
        sources = found.registry_sources()
        for index, registry in enumerate(found.registries):
            if index not in sources:  # a registry no installed SLAL json is the source of
                self.rows.append(PackRow("reg:" + registry.winner.rel.lower(), registry.winner.path.name,
                                         registry.winner.layer.name, _scenes(len(registry.parsed.scenes)),
                                         reg_index=index))
        self.rows.sort(key=lambda r: (r.mod.lower(), r.name.lower()))
        actionlog.build_logs(found.installed_logs + found.extra_logs, self.official)  # fills the line counts
        self.log_rows = []
        for f in found.installed_logs:
            self.log_rows.append(LogRow(f.path.name.lower(), f.path.name, f.layer, _line_count(f), True, f.path))
        for f in found.extra_logs:
            self.log_rows.append(LogRow(f.path.name.lower(), f.path.name, str(f.path.parent), _line_count(f), False, f.path))

    def _registry_status(self, rel: str) -> tuple[str, str]:
        """How one registry will fare, as a whole sentence, and its tag."""
        if not self.patch:
            return _("has a registry (patching is off)"), "on"
        o = self.outcome
        if o is not None:
            patched = next((p for p in o.patched if p.rel == rel), None)
            if patched:
                placed = _fmt(", %(scenes)s placed", scenes=_scenes(len(patched.placed))) if patched.placed else ""
                return _fmt("patched: +%(added)d -%(removed)d in %(scenes)s%(placed)s",
                            added=patched.added, removed=patched.removed,
                            scenes=_scenes(len(patched.scenes)), placed=placed), "on"
            if rel in o.left_alone_registries:
                return _("left alone"), "off"
            return _("up to date"), "on"
        return _("has a registry: patched with the logs"), "on"

    def _pack_status(self, row: PackRow) -> tuple[str, str]:
        if not self._pack_on(row.key):
            return _("left alone"), "off"
        found, o = self.scanned, self.outcome
        if row.json_index is None:
            return self._registry_status(found.registries[row.reg_index].winner.rel)
        item = found.slal[row.json_index]
        name = item.winner.path.name.lower()
        produced = next((p for p in o.produced if p.json_name.lower() == name), None) if o else None
        left = self._left_out(item)
        left_text = _fmt(", %(animations)s left out", animations=_fmt(
            _n("%(n)d animation", "%(n)d animations", left), n=left)) if left else ""
        reconverting = self.convert and item.covered and (name in self.reconvert or left > 0)
        if self.convert and item.animations and left == len(item.animations):
            if item.covered:
                return _("every animation left out: its registry stays as it is"), "warn"
            return _("every animation left out: not converted"), "off"
        if reconverting:
            drops = next((d for j, _, d in o.reconvert_drops if j.lower() == name), []) if o else []
            if drops:
                # Scenes the old registry has and the installed SLAL json does not: the user should know.
                left_text += _fmt("; drops %(scenes)s not in the SLAL json", scenes=_scenes(len(drops)))
                tag = "warn"
            else:
                tag = "reconvert"
            if produced:
                return _fmt("re-converted: %(scenes)s%(left)s, replaces its registry",
                            scenes=_scenes(len(produced.scenes)), left=left_text), tag
            return _fmt("re-convert: replaces its registry%(left)s", left=left_text), tag
        if not item.covered:
            if not item.animations:
                return _("no animations"), "off"
            if not self.convert:
                return _("no registry (converting is off)"), "warn"
            if produced:
                return _fmt("converted: %(scenes)s%(left)s",
                            scenes=_scenes(len(produced.scenes)), left=left_text), "convert"
            return _fmt("no registry: converted%(left)s", left=left_text), "convert"
        text, tag = self._registry_status(found.registries[item.main_registry()].winner.rel)
        partial = next((p for p in o.partial if p.json_name.lower() == name), None) if o else None
        # Animations left out on purpose are not missing (the preview leaves them out of `partial`).
        missing = len(partial.missing) if partial else (0 if o else len(item.animations) - item.covered)
        if missing:
            # The registry's own sentence arrives already translated, so the missing count
            # cannot be glued on as a second half: one msgid holds the whole line instead,
            # with the status passed in as a placeholder.
            text = _fmt(_n("%(status)s; %(n)d animation in no registry",
                           "%(status)s; %(n)d animations in no registry", missing),
                        status=text, n=missing)
            tag = "warn" if tag == "on" else tag
        return text, tag

    def _log_status(self, row: LogRow) -> tuple[str, str]:
        if row.key in self.skip_logs:
            return _("left out"), "off"
        o = self.outcome
        if o is not None:
            changes = [c for p in o.patched for c in p.changes if c.log == row.name]
            if changes:
                added = sum(c.added for c in changes)
                return _fmt("applied: +%(added)d -%(removed)d", added=added, removed=len(changes) - added), "on"
            return _("no changes (already in the registries, or scenes not installed)"), "on"
        return _("applied when patching"), "on"

    @staticmethod
    def _clear(tree) -> tuple:
        """Empty a tree, returning what it takes to put the view and the selection back."""
        state = tree.yview()[0], tree.selection()
        tree.delete(*tree.get_children())
        return state

    @staticmethod
    def _restore(tree, state) -> None:
        top, selected = state
        tree.yview_moveto(top)
        for iid in selected:
            if tree.exists(iid):
                tree.selection_set(iid)

    def _fill_lists(self) -> None:
        needle = self.search_var.get().strip().lower()
        tree = self.packs_tree
        state = self._clear(tree)
        shown = 0
        for row in self.rows:
            status, tag = self._pack_status(row)
            if needle and needle not in f"{row.name} {row.mod} {status}".lower():
                continue
            shown += 1
            on = self._pack_on(row.key)
            count = row.count
            if row.json_index is not None and (left := self._left_out(self.scanned.slal[row.json_index])):
                count = f"{int(row.count) - left} of {row.count}"
            tree.insert("", "end", iid=row.key, tags=(tag if on else "off",),
                        values=(CHECKED if on else UNCHECKED, shown, row.name, row.mod, count, status))
        self._restore(tree, state)
        self._heading_tick(tree, self._pack_on)
        on_count = sum(self._pack_on(r.key) for r in self.rows)
        self.packs_label.configure(text=_fmt("%(what)s  (%(on)d of %(total)d ticked)",
                                             what=_("SLAL packs and registries"),
                                             on=on_count, total=len(self.rows)))

        tree = self.logs_tree
        state = self._clear(tree)
        shown = 0
        for index, row in enumerate(self.log_rows):
            status, tag = self._log_status(row)
            if needle and needle not in f"{row.name} {row.source} {status}".lower():
                continue
            shown += 1
            on = row.key not in self.skip_logs
            tree.insert("", "end", iid=f"{index}:{row.key}", tags=(tag if on else "off",),
                        values=(CHECKED if on else UNCHECKED, shown, row.name, row.source, row.lines, status))
        self._restore(tree, state)
        self._heading_tick(tree, self._log_on)
        on_count = sum(r.key not in self.skip_logs for r in self.log_rows)
        self.logs_label.configure(text=_fmt("%(what)s  (%(on)d of %(total)d ticked)",
                                            what=_("SLATE action logs"),
                                            on=on_count, total=len(self.log_rows)))

    def _heading_tick(self, tree, is_on) -> None:
        keys = tree.get_children()
        states = {is_on(k) for k in keys}
        tree.heading("tick", text=CHECKED if states == {True} else UNCHECKED if states == {False} or not states else MIXED)

    def _refresh_caption(self) -> None:
        if not self.inputs:
            for caption in (self.caption, self.armor.caption):
                caption.configure(text=_("No load order: Menu > Options."))
            return
        parts = []
        for path in self.inputs:
            instance = gamedata.Mo2Instance.read(path)
            parts.append(_fmt("%(path)s (MO2, profile %(profile)s)", path=path,
                              profile=instance.selected_profile()) if instance else str(path))
        for caption in (self.caption, self.armor.caption):
            caption.configure(text=_fmt("Load order: %(inputs)s   →   output: %(out)s",
                                        inputs=_("; ").join(parts), out=self.out))

    # ------------------------------------------------------------------ report

    def _report_of(self, page: str) -> tk.Text:
        return self.armor.report_text if page == "armor" else self.report_text

    def _set_report(self, text: str, page: str = "scenes") -> None:
        report = self._report_of(page)
        report.configure(state="normal")
        report.delete("1.0", "end")
        report.insert("1.0", text)
        report.configure(state="disabled")

    def _append_report(self, text: str, page: str = "scenes") -> None:
        report = self._report_of(page)
        report.configure(state="normal")
        report.insert("end", text + "\n")
        report.see("end")
        report.configure(state="disabled")

    def _fill_changes(self, outcome: engine.Outcome) -> None:
        tree = self.changes_tree
        tree.delete(*tree.get_children())
        if outcome.patched:
            changes = [c for p in outcome.patched for c in p.changes]
            added = sum(c.added for c in changes)
            top = tree.insert("", "end", open=True,
                              text=_fmt("Patched registries (%(patched)d of %(total)d)",
                                        patched=len(outcome.patched), total=outcome.registries),
                              values=(added, len(changes) - added,
                                      _scenes(sum(len(p.scenes) for p in outcome.patched))))
            for mod, items in engine.by_mod(outcome.patched):
                mod_node = tree.insert(top, "end", open=len(outcome.patched) <= 12, text=mod,
                                       values=(sum(p.added for p in items), sum(p.removed for p in items),
                                               _registries(len(items))))
                for p in items:
                    detail = _scenes(len(p.scenes)) + (_fmt(", %(n)d placed", n=len(p.placed)) if p.placed else "") \
                        + (_(", and its project") if p.project_rel else "")
                    reg = tree.insert(mod_node, "end", text=p.rel.rsplit("/", 1)[-1], values=(p.added, p.removed, detail))
                    if p.placed:
                        node = tree.insert(reg, "end", text=_("Placed as legacy SexLab did"),
                                           values=("", "", _scenes(len(p.placed))))
                        for scene in p.placed:
                            tree.insert(node, "end", text=scene.name, values=("", "", scene.what()))
                    by_scene: dict[str, list] = {}
                    for change in p.changes:
                        by_scene.setdefault(change.scene, []).append(change)
                    for scene, items_ in by_scene.items():
                        scene_node = tree.insert(reg, "end", text=scene, values=(
                            sum(c.added for c in items_), sum(not c.added for c in items_), ""))
                        for change in items_:
                            tree.insert(scene_node, "end", text=f"{'+' if change.added else '-'} {change.tag}",
                                        values=("", "", change.log))
            tags = tree.insert("", "end", text=_("Tags changed"),
                               values=("", "", _("how many scenes got the change")))
            for tag, count in engine.tag_counts(outcome.patched):
                tree.insert(tags, "end", text=tag, values=(count if tag.startswith("+") else "",
                                                           count if tag.startswith("-") else "", ""))
            logs = tree.insert("", "end", text=_("By action log"))
            for f in outcome.logs:
                items_ = [c for c in changes if c.log == f.path.name]
                tree.insert(logs, "end", text=f.path.name, values=(
                    sum(c.added for c in items_), sum(not c.added for c in items_),
                    "" if items_ else _("no changes: already in the registries, or scenes not installed")))
        elif outcome.options.patch:
            reason = (_("no action logs ticked") if not outcome.logs else
                      _("no registries in the load order") if not outcome.registries else
                      _("every ticked registry already matches the logs"))
            tree.insert("", "end", text=_("Nothing to patch"), values=("", "", reason))
        if outcome.produced:
            node = tree.insert("", "end", open=True,
                               text=_fmt("New conversions (%(n)d)", n=len(outcome.produced)),
                               values=("", "", _scenes(sum(len(p.scenes) for p in outcome.produced))))
            for p in outcome.produced:
                tree.insert(node, "end", text=f"{p.json_name}  ->  {p.slr_rel.rsplit('/', 1)[-1]}",
                            values=("", "", _fmt("%(scenes)s, %(module)s",
                                                 scenes=_scenes(len(p.scenes)), module=p.module)))
        if outcome.would_convert:
            node = tree.insert("", "end", open=True,
                               text=_fmt("Will convert (%(n)d)", n=len(outcome.would_convert)))
            for name, mod in outcome.would_convert:
                tree.insert(node, "end", text=name, values=("", "", mod))
        if outcome.left_alone_packs or outcome.left_alone_registries:
            node = tree.insert("", "end", text=_fmt(
                "Left alone, unticked (%(n)d)",
                n=len(outcome.left_alone_packs) + len(outcome.left_alone_registries)))
            for name in outcome.left_alone_packs + [r.rsplit("/", 1)[-1] for r in outcome.left_alone_registries]:
                tree.insert(node, "end", text=name)
        if outcome.partial:
            node = tree.insert("", "end", text=_fmt("Partly converted packs (%(n)d)", n=len(outcome.partial)),
                               values=("", "", _("right-click a pack: Re-convert adds the rest")))
            for p in outcome.partial:
                item = tree.insert(node, "end", text=p.json_name,
                                   values=("", "", _fmt("%(missing)d of %(total)d animations in no registry",
                                                        missing=len(p.missing), total=p.total)))
                for name in p.missing:
                    tree.insert(item, "end", text=name)
        if outcome.unmatched:
            node = tree.insert("", "end",
                               text=_fmt("Scenes in the logs that are not installed (%(n)d)", n=len(outcome.unmatched)))
            for name in outcome.unmatched:
                tree.insert(node, "end", text=name)
        if outcome.problems:
            node = tree.insert("", "end", open=True, text=_fmt("Problems (%(n)d)", n=len(outcome.problems)))
            for problem in outcome.problems:
                tree.insert(node, "end", text=problem)

    # ------------------------------------------------------------------ work

    def _options_for(self, dry_run: bool) -> engine.Options:
        return engine.Options(
            inputs=list(self.inputs), out=Path(self.out), logs=list(self.extra_logs), skip_logs=sorted(self.skip_logs),
            official_tags=self.official, patch=self.patch, placement=self.placement, convert=self.convert,
            reconvert=sorted(self.reconvert),
            update=list(self.update_dirs), author=self.author.strip() or None,
            scene_builder=self.scene_builder.strip() or None, zip=self.zip, dry_run=dry_run,
            skip_packs=sorted(self.skip_packs), skip_registries=sorted(self.skip_registries),
            skip_animations=list(self.skip_animations))

    def _scan_key(self, page: str) -> tuple:
        inputs = tuple(str(p) for p in self.inputs)
        return (inputs,) if page == "armor" else (inputs, tuple(str(p) for p in self.extra_logs))

    def _stale(self) -> None:
        """A tick or an option changed: preview again shortly."""
        if self._preview_job:
            self.root.after_cancel(self._preview_job)
        self._preview_job = self.root.after(500, lambda page=self.page: self._start("preview", page=page))

    def _start(self, kind: str, rescan: bool = False, page: str = "") -> None:
        """Preview or run a page (the one shown, unless named) in the background."""
        page = page or self.page
        if self._preview_job:  # a preview that was still waiting is this one now
            self.root.after_cancel(self._preview_job)
        self._preview_job = None
        if self.busy:
            self.pending[page] = "run" if "run" in (kind, self.pending.get(page)) else kind
            return
        if not self.inputs:
            self._say(page, _("Menu > Options to add your load order."))
            return
        if kind == "run":
            refusal = engine.out_refusal(Path(self.out))
            if refusal:
                messagebox.showerror("slsbPatcher", _fmt("%(refusal)s.\n\nChange the output folder in Menu > Options.",
                                                        refusal=refusal))
                return
        self._remember()
        self.old.discard(page)
        options = self.armor.options(kind == "preview") if page == "armor" else self._options_for(kind == "preview")
        key = self._scan_key(page)
        scanned, scan_key = (self.armor.scanned, self.armor.scan_key) if page == "armor" else (self.scanned, self.scan_key)
        reuse = None if rescan or scan_key != key else scanned
        self.busy, self.job = True, page
        self.run_button.configure(text=_("Working..."), state="disabled")
        if kind == "run":
            self._set_report("", page)
            self.status_var.set(_("Writing keywords...") if page == "armor" else _("Patching and converting..."))
        else:
            self.status_var.set(_("Reading the load order...") if reuse is None else _("Previewing..."))
        threading.Thread(target=self._work, args=(page, kind, options, key, reuse), daemon=True).start()

    def _work(self, page: str, kind: str, options, key: tuple, found) -> None:
        try:
            if found is None:
                found = armor.scan(options.inputs) if page == "armor" else engine.scan(options.inputs, options.logs)
                self.messages.put(("scan", page, found, key))
            execute = armor.execute if page == "armor" else engine.execute
            self.messages.put(("outcome", page, execute(options, found), kind))
        except Exception as error:
            self.messages.put(("error", page, error, traceback.format_exc()))
        finally:
            self.messages.put(("idle", page))

    def _poll(self) -> None:
        try:
            while True:
                self._take(*self.messages.get_nowait())
        except queue.Empty:
            pass
        self._poll_job = self.root.after(100, self._poll)

    def _take(self, kind: str, page: str, *message) -> None:
        """One message of the worker thread."""
        if kind == "log":  # logging does not know the page; one job runs at a time, so it is that job's
            text = page
            if self.busy:
                self._append_report(text, self.job)
            self.status_var.set(text[:140])
        elif kind == "scan":
            found, key = message
            if page == "armor":
                self.armor.take_scan(found, key)
            else:
                self.scanned, self.scan_key = found, key
                self._rows_from_scan()
                self._fill_lists()
            self._refresh_caption()
        elif kind == "outcome":
            outcome, asked = message
            runlog.write(outcome.report)
            self._set_report("\n".join(outcome.report), page)
            if page == "armor":
                self.armor.take_outcome(outcome)
                self._say(page, *(self.armor.after_run if asked == "run" else self.armor.after_preview)(outcome))
            else:
                self.outcome = outcome
                self._fill_changes(outcome)
                self._fill_lists()
                (self._after_run if asked == "run" else self._after_preview)(outcome)
        elif kind == "error":
            error, details = message
            runlog.write([details])  # the report pane is gone once the window closes
            self._append_report(details, page)
            self._say(page, _fmt("Failed: %(error)s", error=error), _("Run"))
            messagebox.showerror("slsbPatcher", i18n.shown(error))
        elif kind == "idle":
            self.busy = False
            self.run_button.configure(state="normal")
            self._say(self.page)
            if self.pending:  # the page shown first
                page = self.page if self.page in self.pending else next(iter(self.pending))
                self._start(self.pending.pop(page), page=page)

    def _after_preview(self, o: engine.Outcome) -> None:
        parts = []
        # The noun is already inflected by the helpers, so these are one form in both numbers.
        if o.patched:
            parts.append(_fmt("%(count)s to patch", count=_registries(len(o.patched))))
        if o.would_convert:
            parts.append(_fmt("%(count)s to convert", count=_packs(len(o.would_convert))))
        left = len(o.left_alone_packs) + len(o.left_alone_registries)
        if left:
            parts.append(_fmt("%(n)d left alone", n=left))
        sentences = [_fmt("Preview: %(parts)s. Tick or untick, then press Run.",
                          parts=_joined(parts) if parts else _("nothing to do"))]
        if o.problems:
            sentences.append(_fmt("%(problems)s in the report.", problems=_problems(len(o.problems))))
        self._say("scenes", _sentences(sentences),
                  _("Run") if o.patched or o.would_convert else _("Run (nothing to write)"))

    def _after_run(self, o: engine.Outcome) -> None:
        # Each sentence below is one msgid; they are set one after another, never cut in two.
        instance = install.mo2()
        parts = []
        as_mod = bool(o.out and instance and o.out.parent == instance.mods.resolve())
        if as_mod:
            parts.append(_fmt("Wrote %(files)s to the mod \"%(mod)s\". Close slsbPatcher so MO2 picks it up.",
                              files=_files(o.written), mod=o.out.name))
        elif o.out:
            parts.append(_fmt("Wrote %(files)s to %(out)s. Install that folder as a mod with the highest priority.",
                              files=_files(o.written), out=o.out))
        else:
            parts.append(_("Nothing to write."))
        if o.converted:
            parts.append(_("Then run Pandora."))
        if as_mod:
            parts.append(_("Keep your conversion mods enabled: the output holds only the files that changed."))
        if o.problems:
            parts.append(_fmt("%(problems)s in the report.", problems=_problems(len(o.problems))))
        self._say("scenes", _sentences(parts), _("Done. Run again"))

    # ------------------------------------------------------------------ settings

    def _remember(self) -> None:
        self.settings.update({
            "theme": self.theme, "geometry": self.root.geometry(),
            "inputs": [str(p) for p in self.inputs], "logs": [str(p) for p in self.extra_logs],
            "skip_logs": sorted(self.skip_logs), "skip_packs": sorted(self.skip_packs),
            "skip_registries": sorted(self.skip_registries), "reconvert": sorted(self.reconvert),
            "skip_animations": list(self.skip_animations),
            "update": [str(p) for p in self.update_dirs], "out": "" if self.out == str(install.default_out()) else self.out, "zip": self.zip, "patch": self.patch,
            "placement": self.placement, "convert": self.convert, "official_tags": self.official,
            "author": self.author, "scene_builder": self.scene_builder, "page": self.page, **self.armor.remember()})
        self.settings.pop("stricter_futa", None)  # an option before 0.3.0
        _save_settings(self.settings)

    def _close(self) -> None:
        self._remember()
        for job in (self._poll_job, self._preview_job):  # a preview still waiting to start has no window to start in
            if job:
                self.root.after_cancel(job)
        self.root.destroy()


class OptionsDialog(tk.Toplevel):
    """Load order, extra logs, what to do, converter settings, output. OK applies them."""

    def __init__(self, app: App):
        super().__init__(app.root, bg=app.colors["bg"])
        self.app = app
        self.result: str | None = None
        self.title(_("Options"))
        self.transient(app.root)
        self.resizable(True, True)
        self.inputs = list(app.inputs)
        self.logs = list(app.extra_logs)
        self.update_dirs = list(app.update_dirs)
        self.patch_var = tk.BooleanVar(value=app.patch)
        self.placement_var = tk.BooleanVar(value=app.placement)
        self.convert_var = tk.BooleanVar(value=app.convert)
        self.official_var = tk.BooleanVar(value=app.official)
        self.zip_var = tk.BooleanVar(value=app.zip)
        self.language = app.language
        self.author_var = tk.StringVar(value=app.author)
        self.sb_var = tk.StringVar(value=app.scene_builder)
        self.out_var = tk.StringVar(value=app.out)
        codes = i18n.available()
        if self.language and self.language not in codes:
            codes.append(self.language)  # its file is gone: still the choice until another is picked
        self.languages = {_("Same as Windows"): "", **{self._language_label(code): code for code in codes}}
        self.language_var = tk.StringVar(
            value=next(label for label, code in self.languages.items() if code == self.language))
        self._build()
        self.update_idletasks()
        # As tall as its content, but never taller than the screen: the body scrolls instead.
        width = self.body.winfo_reqwidth() + 40
        height = min(self.body.winfo_reqheight() + self.footer.winfo_reqheight() + 24, self.winfo_screenheight() - 140)
        x = app.root.winfo_rootx() + (app.root.winfo_width() - width) // 2
        y = max(app.root.winfo_rooty() + 40, 20)
        if y + height > self.winfo_screenheight() - 60:
            y = max(20, self.winfo_screenheight() - 60 - height)
        self.minsize(640, 360)
        self.geometry(f"{width}x{height}+{max(x, 0)}+{y}")
        self.wait_visibility()  # a grab on a window that is not mapped yet fails
        if app.page == "armor":  # its options are further down than a small screen shows
            self.update_idletasks()
            self.canvas.yview_moveto(self.keywords.master.winfo_y() / max(self.body.winfo_reqheight(), 1))
        self.grab_set()
        self.wait_window()

    def _start_dir(self, *candidates) -> str | None:
        """The first existing folder among the candidates, for a file dialog to open in."""
        for candidate in candidates:
            if candidate and Path(candidate).is_dir():
                return str(candidate)
        return None

    def _listbox(self, parent, height):
        c = self.app.colors
        box = tk.Listbox(parent, height=height, bg=c["field"], fg=c["text"], selectbackground=c["select"],
                         selectforeground=c["text"], relief="flat", bd=0, highlightthickness=1,
                         highlightbackground=c["border"], highlightcolor=c["accent"], font=ui_fonts()[0],
                         activestyle="none")
        return box

    @staticmethod
    def _language_label(code: str) -> str:
        """A language's own name for itself, with its code."""
        names = {"en": "English", "zh_CN": "简体中文", "zh_TW": "繁體中文"}
        return names.get(code, code) + " " + code

    def _language_code(self) -> str:
        """The code of the language picked in the box, "" for the language of Windows."""
        return self.languages.get(self.language_var.get(), self.language)

    def _language_changed(self, _event=None) -> None:
        if self._language_code() == self.language:
            return
        messagebox.showinfo("slsbPatcher", _("The language takes effect after slsbPatcher is restarted."),
                            parent=self)

    def _build(self) -> None:
        c = self.app.colors
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        canvas = self.canvas = tk.Canvas(self, bg=c["bg"], highlightthickness=0, bd=0)
        canvas.grid(row=0, column=0, sticky="nsew")
        bar = ttk.Scrollbar(self, orient="vertical", command=canvas.yview)
        bar.grid(row=0, column=1, sticky="ns")
        canvas.configure(yscrollcommand=bar.set)
        body = self.body = ttk.Frame(canvas, padding=14)
        body.columnconfigure(0, weight=1)
        window = canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window, width=e.width))
        # The wheel scrolls the body wherever the pointer is, except over a list, which scrolls itself.
        self.bind("<MouseWheel>", lambda e: None if isinstance(e.widget, (tk.Listbox, ttk.Treeview))
                  else canvas.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        self.footer = ttk.Frame(self, padding=(14, 8, 14, 12))
        self.footer.grid(row=1, column=0, columnspan=2, sticky="ew")

        frame = ttk.LabelFrame(body, text=_("Load order"), padding=8)
        frame.grid(row=0, column=0, sticky="ew")
        frame.columnconfigure(0, weight=1)
        self.inputs_box = self._listbox(frame, 4)
        self.inputs_box.grid(row=0, column=0, sticky="ew")
        buttons = ttk.Frame(frame)
        buttons.grid(row=0, column=1, sticky="n", padx=(8, 0))
        for text, command in ((_("Add folder..."), self._add_input), (_("Remove"), self._remove_input),
                              (_("Move up"), lambda: self._move_input(-1)), (_("Move down"), lambda: self._move_input(1))):
            ttk.Button(buttons, text=text, command=command, width=14).pack(fill="x", pady=(0, 3))
        ttk.Label(frame, style="Muted.TLabel", wraplength=700, justify="left", text=_(
            "An MO2 instance or profile folder (an instance follows the profile MO2 has selected), a Data folder, "
            "or a folder of extracted SLAL packs. A lower row wins over the rows above it.")).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))

        frame = ttk.LabelFrame(body, text=_("Extra action logs (besides the ones installed in the load order)"),
                               padding=8)
        frame.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        frame.columnconfigure(0, weight=1)
        self.logs_box = self._listbox(frame, 3)
        self.logs_box.grid(row=0, column=0, sticky="ew")
        buttons = ttk.Frame(frame)
        buttons.grid(row=0, column=1, sticky="n", padx=(8, 0))
        for text, command in ((_("Add file..."), self._add_log_file), (_("Add folder..."), self._add_log_folder),
                              (_("Remove"), self._remove_log)):
            ttk.Button(buttons, text=text, command=command, width=14).pack(fill="x", pady=(0, 3))

        frame = ttk.LabelFrame(body, text=_("What to do"), padding=8)
        frame.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        ttk.Checkbutton(frame, text=_("Patch existing conversions with the ticked action logs"),
                        variable=self.patch_var).pack(anchor="w")
        ttk.Checkbutton(frame, text=_("When patching, place scenes that still hold their SLAL pack's own offsets the way "
                                      "legacy SexLab did"), variable=self.placement_var).pack(anchor="w", pady=(3, 0))
        ttk.Label(frame, style="Muted.TLabel", wraplength=700, justify="left", text=_(
            "Older conversions copied SLAL offsets 1:1, without the centering and furniture markers those offsets "
            "were made for. Scenes placed any other way (by hand, or by a newer converter) are left as they are.")).pack(
            anchor="w", pady=(2, 0))
        ttk.Checkbutton(frame, text=_("Convert ticked SLAL packs that have no conversion yet"),
                        variable=self.convert_var).pack(anchor="w", pady=(3, 0))
        ttk.Checkbutton(frame, text=_("When patching, also apply lines naming P+ official tags (anal, leadin, oral ...) "
                                      "to every stage"), variable=self.official_var).pack(anchor="w", pady=(3, 0))
        ttk.Label(frame, style="Muted.TLabel", wraplength=700, justify="left", text=_(
            "Official tags are off by default, as in SLATE NG: P+ reads them per stage, so a scene-wide "
            "\"leadin\" makes every stage a lead-in.")).pack(anchor="w", pady=(2, 0))

        frame = ttk.LabelFrame(body, text=_("Converting"), padding=8)
        frame.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        frame.columnconfigure(1, weight=1)
        ttk.Label(frame, text=_("Pack author")).grid(row=0, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.author_var, width=30).grid(row=0, column=1, sticky="w", padx=(8, 0))
        ttk.Label(frame, text=_("Earlier conversions to keep the pack hash and ids from (folders of *.slsb.json; "
                                "installed ones are found by themselves):")).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(8, 2))
        self.update_box = self._listbox(frame, 2)
        self.update_box.grid(row=3, column=0, columnspan=2, sticky="ew")
        buttons = ttk.Frame(frame)
        buttons.grid(row=3, column=2, sticky="n", padx=(8, 0))
        ttk.Button(buttons, text=_("Add folder..."), command=self._add_update, width=14).pack(fill="x")
        ttk.Button(buttons, text=_("Remove"), command=self._remove_update, width=14).pack(fill="x", pady=(3, 0))
        ttk.Label(frame, text="scene_builder_cli.exe").grid(row=4, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(frame, textvariable=self.sb_var).grid(row=4, column=1, sticky="ew", padx=(8, 0), pady=(8, 0))
        ttk.Button(frame, text=_("Browse..."), command=self._browse_sb).grid(row=4, column=2, padx=(8, 0), pady=(8, 0))
        try:
            found = _fmt("the bundled one: %(path)s", path=scenebuilder.find())
        except scenebuilder.SceneBuilderError:
            found = _("none found; converting needs it")
        ttk.Label(frame, style="Muted.TLabel",
                  text=_fmt("Leave empty for %(what)s. Another one must be Scene Builder 3.1.2 or later.",
                            what=found)).grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(2, 0))

        frame = ttk.LabelFrame(body, text=_("Armor keywords to give out"), padding=8)
        frame.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        self.keywords = KeywordList(frame, self.app.armor)
        self.keywords.pack(fill="x")
        ttk.Label(frame, style="Muted.TLabel", wraplength=700, justify="left", text=_(
            "Only items without any keyword of that mod get them; what you or a KID file tagged stays as it is. "
            "Advanced Nudity Detection adds its keywords up: an outfit that gets one for the bottom but none for the top "
            "counts as topless. Keywords you picked for an item by right-click are written whatever is ticked here.")).pack(
            anchor="w", pady=(4, 0))

        frame = ttk.LabelFrame(body, text=_("Output"), padding=8)
        frame.grid(row=5, column=0, sticky="ew", pady=(10, 0))
        frame.columnconfigure(1, weight=1)
        ttk.Label(frame, text=_("Folder")).grid(row=0, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.out_var).grid(row=0, column=1, sticky="ew", padx=8)
        ttk.Button(frame, text=_("Browse..."), command=self._browse_out).grid(row=0, column=2)
        ttk.Checkbutton(frame, text=_("Also pack it into a .zip beside the folder"), variable=self.zip_var).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(6, 0))
        # The mod name is a real folder on disk, so it is filled in rather than translated.
        ttk.Label(frame, style="Muted.TLabel", wraplength=700, justify="left", text=_fmt(
            "Both pages write here, and a run replaces what its page wrote before. Installed in MO2, the default is "
            "the mod \"%(mod)s\" in MO2's mods folder, which MO2 lists once slsbPatcher closes.",
            mod=install.OUTPUT_MOD)).grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(2, 0))

        frame = ttk.LabelFrame(body, text=_("Interface"), padding=8)
        frame.grid(row=6, column=0, sticky="ew", pady=(10, 0))
        ttk.Label(frame, text=_("Language")).grid(row=0, column=0, sticky="w")
        self.language_box = ttk.Combobox(frame, textvariable=self.language_var, state="readonly", width=26,
                                        values=list(self.languages))
        self.language_box.grid(row=0, column=1, sticky="w", padx=(8, 0))
        self.language_box.bind("<<ComboboxSelected>>", self._language_changed)
        ttk.Label(frame, style="Muted.TLabel", wraplength=700, justify="left",
                  text=_("Restart slsbPatcher for a new language to take effect.")).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))

        ttk.Button(self.footer, text=_("Cancel"), command=self.destroy, width=12).pack(side="right")
        ttk.Button(self.footer, text=_("OK"), command=self._ok, width=12).pack(side="right", padx=(0, 6))
        self._fill()

    def _fill(self) -> None:
        self.inputs_box.delete(0, "end")
        for path in self.inputs:
            self.inputs_box.insert("end", f"{path}    [{_describe_input(path)}]")
        self.logs_box.delete(0, "end")
        for path in self.logs:
            self.logs_box.insert("end", str(path))
        self.update_box.delete(0, "end")
        for path in self.update_dirs:
            self.update_box.insert("end", str(path))

    def _selected(self, box) -> int | None:
        selection = box.curselection()
        return int(selection[0]) if selection else None

    def _add_input(self) -> None:
        instance = install.mo2()
        folder = filedialog.askdirectory(
            parent=self,
            title=_("An MO2 instance or profile folder, a Data folder, or a folder of SLAL packs"),
            initialdir=self._start_dir(instance.folder if instance else None,
                                       self.inputs[-1].parent if self.inputs else None))
        if folder:
            self.inputs.append(Path(folder))
            self._fill()

    def _remove_input(self) -> None:
        index = self._selected(self.inputs_box)
        if index is not None:
            del self.inputs[index]
            self._fill()

    def _move_input(self, delta: int) -> None:
        index = self._selected(self.inputs_box)
        if index is None or not 0 <= index + delta < len(self.inputs):
            return
        self.inputs[index], self.inputs[index + delta] = self.inputs[index + delta], self.inputs[index]
        self._fill()
        self.inputs_box.selection_set(index + delta)

    def _logs_dir(self) -> str | None:
        instance = install.mo2()
        return self._start_dir(self.logs[-1].parent if self.logs else None, instance.mods if instance else None,
                               self.inputs[-1] if self.inputs else None)

    def _add_log_file(self) -> None:
        for file in filedialog.askopenfilenames(parent=self, title=_("SLATE action logs"),
                                                filetypes=[(_("SLATE action log"), "*.json")],
                                                initialdir=self._logs_dir()):
            if Path(file) not in self.logs:
                self.logs.append(Path(file))
        self._fill()

    def _add_log_folder(self) -> None:
        folder = filedialog.askdirectory(parent=self, title=_("A folder of SLATE action logs"),
                                         initialdir=self._logs_dir())
        if not folder:
            return
        # not "found, _": that makes _ a local name, and the _() above would raise UnboundLocalError
        found, _problems = engine.read_extra_logs([Path(folder)])
        for f in found:
            if f.path not in self.logs:
                self.logs.append(f.path)
        if not found:
            messagebox.showinfo("slsbPatcher", _("That folder has no file with a slate.actionlog list."),
                                parent=self)
        self._fill()

    def _remove_log(self) -> None:
        index = self._selected(self.logs_box)
        if index is not None:
            del self.logs[index]
            self._fill()

    def _add_update(self) -> None:
        instance = install.mo2()
        folder = filedialog.askdirectory(
            parent=self, title=_("A folder of *.slsb.json from an earlier conversion"),
            initialdir=self._start_dir(self.update_dirs[-1] if self.update_dirs else None,
                                       instance.mods if instance else None))
        if folder:
            self.update_dirs.append(Path(folder))
            self._fill()

    def _remove_update(self) -> None:
        index = self._selected(self.update_box)
        if index is not None:
            del self.update_dirs[index]
            self._fill()

    def _browse_sb(self) -> None:
        file = filedialog.askopenfilename(
            parent=self, title="scene_builder_cli.exe",
            filetypes=[(_("Program"), "*.exe"), (_("All"), "*")],
            initialdir=self._start_dir(Path(self.sb_var.get()).parent if self.sb_var.get() else None,
                                       install.tool_folder()))
        if file:
            self.sb_var.set(file)

    def _browse_out(self) -> None:
        current = Path(self.out_var.get().strip()) if self.out_var.get().strip() else None
        folder = filedialog.askdirectory(
            parent=self, title=_("Output folder (replaced on every run)"), mustexist=False,
            initialdir=self._start_dir(current, current.parent if current else None, install.default_out().parent))
        if folder:
            self.out_var.set(folder)

    def _ok(self) -> None:
        app = self.app
        rescan = (self.inputs != app.inputs or self.logs != app.extra_logs)
        changed = rescan or (
            self.update_dirs != app.update_dirs or self.patch_var.get() != app.patch or self.convert_var.get() != app.convert
            or self.placement_var.get() != app.placement
            or self.official_var.get() != app.official
            or self.keywords.off != app.armor.withheld
            or self.zip_var.get() != app.zip or self.author_var.get() != app.author
            or self.sb_var.get() != app.scene_builder or self.out_var.get().strip() != app.out)
        app.inputs, app.extra_logs, app.update_dirs = self.inputs, self.logs, self.update_dirs
        app.patch, app.convert, app.official = self.patch_var.get(), self.convert_var.get(), self.official_var.get()
        app.placement = self.placement_var.get()
        app.armor.withheld = set(self.keywords.off)
        app.zip, app.author = self.zip_var.get(), self.author_var.get()
        app.scene_builder, app.out = self.sb_var.get(), self.out_var.get().strip() or str(install.default_out())
        chosen = self._language_code()
        if chosen != app.language:  # read back by i18n.resolve_language on the next start
            app.language = chosen
            app.settings.pop("language", None)  # without the key slsbPatcher follows Windows
            if chosen:
                app.settings["language"] = chosen
        app._remember()
        self.result = "scan" if rescan else ("preview" if changed else None)
        self.destroy()


class AnimationsDialog(tk.Toplevel):
    """The animations of one SLAL json: untick one to leave it out of the conversion."""

    def __init__(self, app: App, item: engine.SlalJson):
        super().__init__(app.root, bg=app.colors["bg"])
        self.app = app
        self.changed = False
        self.names = [name for name, _ in item.animations]
        self.left = {convert.animation_key(n) for n in self.names if convert.left_out(n, app.skip_animations)}
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._fill())
        self.title(_fmt("Animations of %(name)s", name=item.winner.path.name))
        self.transient(app.root)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)

        body = ttk.Frame(self, padding=(14, 12, 14, 4))
        body.grid(row=0, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(1, weight=1)
        top = ttk.Frame(body)
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        note = _("Untick an animation to leave it out of the conversion: it gets no scene, no FNIS entry and no behavior.")
        if item.covered and item.winner.path.name.lower() not in app.reconvert:
            note += _("\nThis pack already has a registry. Leaving any animation out re-converts it: a new registry "
                      "replaces that one, keeping its pack hash and scene ids when its project is installed with it.")
        ttk.Label(top, text=note, style="Muted.TLabel", justify="left", wraplength=600).pack(anchor="w")
        search = ttk.Frame(top)
        search.pack(anchor="w", pady=(8, 0))
        ttk.Entry(search, textvariable=self.search_var, width=40, font=app.ui).pack(side="left", ipady=2)
        ttk.Label(search, text=" ⌕", font=(app.ui[0], 12)).pack(side="left")
        self.tree = app._tree(body, (("tick", "", 34, False, "center"), ("name", _("Animation"), 480, True, "w")))
        c = app.colors
        self.tree.tag_configure("off", foreground=c["off"])
        self.tree.tag_configure("on", foreground=c["text"])
        self.tree.bind("<Button-1>", self._click)
        self.tree.bind("<space>", self._toggle_selected)

        footer = ttk.Frame(self, padding=(14, 8, 14, 12))
        footer.grid(row=1, column=0, sticky="ew")
        self.count = ttk.Label(footer, style="Muted.TLabel")
        self.count.pack(side="left")
        ttk.Button(footer, text=_("Cancel"), command=self.destroy, width=12).pack(side="right")
        ttk.Button(footer, text=_("OK"), command=self._ok, width=12).pack(side="right", padx=(0, 6))
        ttk.Button(footer, text=_("Untick shown"), command=lambda: self._set_shown(False), width=14).pack(
            side="right", padx=(0, 18))
        ttk.Button(footer, text=_("Tick shown"), command=lambda: self._set_shown(True), width=14).pack(
            side="right", padx=(0, 6))
        self._fill()
        self.minsize(520, 380)
        self.geometry(f"680x640+{app.root.winfo_rootx() + 80}+{max(app.root.winfo_rooty() + 40, 20)}")
        self.wait_visibility()  # a grab on a window that is not mapped yet fails
        self.grab_set()
        self.wait_window()

    def _on(self, index: int) -> bool:
        return convert.animation_key(self.names[index]) not in self.left

    def _set(self, index: int, on: bool) -> None:
        key = convert.animation_key(self.names[index])
        self.left.discard(key) if on else self.left.add(key)

    def _fill(self) -> None:
        needle = self.search_var.get().strip().lower()
        state = App._clear(self.tree)
        for index, name in enumerate(self.names):
            if needle and needle not in name.lower():
                continue
            on = self._on(index)
            self.tree.insert("", "end", iid=str(index), tags=("on" if on else "off",),
                             values=(CHECKED if on else UNCHECKED, name))
        App._restore(self.tree, state)
        shown = {self._on(int(iid)) for iid in self.tree.get_children()}
        self.tree.heading("tick", text=MIXED if len(shown) > 1 else (UNCHECKED if shown == {False} else CHECKED))
        left = sum(not self._on(i) for i in range(len(self.names)))
        self.count.configure(text=_fmt("%(done)d of %(total)d converted, %(left)d left out",
                                       done=len(self.names) - left, total=len(self.names), left=left))

    def _click(self, event):
        if self.tree.identify_column(event.x) != "#1":
            return None
        region = self.tree.identify_region(event.x, event.y)
        if region == "heading":
            shown = [int(iid) for iid in self.tree.get_children()]
            on = not all(self._on(i) for i in shown)
            for index in shown:
                self._set(index, on)
        elif region == "cell" and self.tree.identify_row(event.y):
            index = int(self.tree.identify_row(event.y))
            self._set(index, not self._on(index))
        else:
            return None
        self._fill()
        return "break"

    def _toggle_selected(self, _event=None):
        for iid in self.tree.selection():
            self._set(int(iid), not self._on(int(iid)))
        self._fill()
        return "break"

    def _set_shown(self, on: bool) -> None:
        """Every animation the search shows (all of them without a search)."""
        for iid in self.tree.get_children():
            self._set(int(iid), on)
        self._fill()

    def _ok(self) -> None:
        app = self.app
        mine = {convert.animation_key(name) for name in self.names}
        # This json's names are written again; other packs' names and any * pattern stay as they are.
        kept = [p for p in app.skip_animations if "*" in p or convert.animation_key(p) not in mine]
        kept += sorted({name for name in self.names if convert.animation_key(name) in self.left
                        and not convert.left_out(name, kept)}, key=str.lower)
        self.changed = kept != app.skip_animations
        app.skip_animations = kept
        self.destroy()


def launch(inputs: list[Path] | None = None, language: str | None = None) -> int:
    if sys.stdout is None:  # a windowed exe has no console to print to
        sys.stdout = sys.stderr = open(os.devnull, "w")
    # Before tk.Tk(): a widget takes its text when it is built, so the catalog has to be in
    # place first. resolve_language() reads --lang, the setting and Windows itself.
    try:
        i18n.install_locale(i18n.resolve_language(language))
    except Exception as error:  # a broken catalog must never keep the window shut
        logging.getLogger(__name__).warning("no translations: %s", error)
    runlog.start("window")
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    App(root, list(inputs or []))
    root.mainloop()
    return 0
