"""The window's armor page: outfits that show skin, the keywords they get, and the ones to pick by hand.

Laid out like the scenes page: tick lists on the left, Report and Changes on the right, and a
Preview of the outfit clicked. The window (gui.App) owns the search box, the status line, the Run button and the worker thread.
"""
from __future__ import annotations

import copy
import os
import re
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from . import armor, coverage, i18n, install, preview
from .widgets import CHECKED, UNCHECKED, open_folder

_ = i18n._
_n = i18n._n
_fmt = i18n._fmt

FOUND_MAX = 300   # items with nothing to do that a search lists, and keywords
MENU_ROWS = 26    # keywords below each other in a menu
# AND has two hundred keywords; the menu leaves out the variants: for men, see-through, in parts, by risk.
VARIANT = re.compile(r"^AND_.*(_Male|Part|FlashRisk|T(_High|_Low)?$)")


class ArmorPage:
    def __init__(self, app, parent):
        self.app = app
        s = app.settings
        self.withheld = {str(name) for name in s.get("armor_keywords_off", [])}
        hand = s.get("armor_by_hand", {})
        self.menu: tk.Menu | None = None
        self.by_hand: dict[str, dict[str, bool]] = {
            key: dict(names) for key, names in (hand.items() if isinstance(hand, dict) else ()) if isinstance(names, dict)}
        self.skip_outfits = set(s.get("armor_skip_outfits", []))
        self.skip_plugins = set(s.get("armor_skip_plugins", []))
        self.scanned: armor.Scan | None = None
        self.scan_key: tuple | None = None
        self.outcome: armor.Outcome | None = None
        self.rows: dict[str, tuple[armor.Outfit, list[str]]] = {}  # what a run can tag, by outfit key
        self.plugins: dict[str, list[str]] = {}                    # plugin, lower case -> outfit keys of `rows`
        self._build(parent)

    def _build(self, parent) -> None:
        app = self.app
        self.panes = ttk.Panedwindow(parent, orient="horizontal")
        left, right = ttk.Frame(self.panes), ttk.Frame(self.panes)
        self.panes.add(left, weight=3)
        self.panes.add(right, weight=2)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        self.caption = ttk.Label(left, style="Muted.TLabel")
        self.caption.grid(row=0, column=0, sticky="w", pady=(0, 4))
        lists = ttk.Panedwindow(left, orient="vertical")
        lists.grid(row=1, column=0, sticky="nsew")

        self.outfits_label, self.outfits_tree = self._list(lists, 3, (
            ("tick", "", 34, False, "center"), ("num", "", 40, False, "e"), ("name", _("Item"), 180, True, "w"),
            ("plugin", _("Plugin"), 160, True, "w"), ("shows", _("Measured"), 150, True, "w"),
            ("status", _("Keywords it gets"), 300, True, "w")), self.outfit_on, self.set_outfit)
        self.outfits_tree.bind("<Button-3>", self._outfit_menu)
        self.plugins_label, self.plugins_tree = self._list(lists, 1, (
            ("tick", "", 34, False, "center"), ("num", "", 40, False, "e"), ("name", _("Plugin"), 250, True, "w"),
            ("mod", _("Mod"), 250, True, "w"), ("status", _("What happens"), 200, True, "w")), self.plugin_on, self.set_plugin)

        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)
        self.tabs, self.report_text, self.changes_tree = app._result_tabs(right, (
            ("#0", _("What"), 330, "w"), ("count", _("Items"), 60, "e"), ("detail", _("Details"), 300, "w")))
        self.preview = PreviewTab(self, self.tabs)
        self.outfits_tree.bind("<<TreeviewSelect>>", self.preview.selected)
        self.outfits_tree.bind("<ButtonRelease-1>", self.preview.clicked)

    def _list(self, parent, weight: int, columns, is_on, set_on) -> tuple[ttk.Label, ttk.Treeview]:
        app = self.app
        frame = ttk.Frame(parent)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        label = ttk.Label(frame, style="Title.TLabel")
        label.grid(row=0, column=0, sticky="w", pady=(6 if weight == 1 else 0, 2))
        tree = app._tree(frame, columns)
        tree.bind("<Button-1>", lambda event: app._on_click(event, tree, is_on, set_on))
        tree.bind("<space>", lambda event: app._toggle_selected(tree, is_on, set_on))
        parent.add(frame, weight=weight)
        return label, tree

    # ------------------------------------------------------------------ ticks

    def outfit_on(self, key: str) -> bool:
        if key not in self.rows:
            return True
        return key not in self.skip_outfits and self.rows[key][0].armor.key[1] not in self.skip_plugins

    def set_outfit(self, key: str, on: bool) -> None:
        if key not in self.rows:  # a search shows it, but there is nothing to tag
            return
        plugin = self.rows[key][0].armor.key[1]
        if on and plugin in self.skip_plugins:  # one outfit of an unticked plugin: the others stay unticked
            self.skip_plugins.discard(plugin)
            self.skip_outfits |= set(self.plugins[plugin])
        self.skip_outfits.discard(key) if on else self.skip_outfits.add(key)

    def plugin_on(self, plugin: str) -> bool:
        return plugin not in self.skip_plugins and any(key not in self.skip_outfits for key in self.plugins.get(plugin, ()))

    def set_plugin(self, plugin: str, on: bool) -> None:
        self.skip_plugins.discard(plugin) if on else self.skip_plugins.add(plugin)
        if on:
            self.skip_outfits -= set(self.plugins.get(plugin, ()))

    def _outfit_menu(self, event) -> None:
        tree = self.outfits_tree
        key = tree.identify_row(event.y)
        outfit = self.outfit(key)
        if not outfit:
            return
        tree.selection_set(key)
        menu = self.new_menu()
        if not outfit.minor:
            menu.add_cascade(label=_("Keywords"), menu=self.keyword_menu(outfit, menu))
            menu.add_separator()
        sources = self.scanned.files.sources(outfit.meshes) if self.scanned.files else []
        for source, name in sources:
            label = _("Open mesh") if len(sources) == 1 else _fmt("Open mesh %(name)s", name=Path(name).name)
            if isinstance(source, Path):
                menu.add_command(label=label, command=lambda path=source: self._open_mesh(path))
            else:
                menu.add_command(label=_fmt("%(label)s (packed in %(archive)s)", label=label, archive=source.path.name),
                                 state="disabled")
        menu.add_command(label=_fmt("Copy %(id)s", id=outfit.armor.form_id),
                         command=lambda: self._copy(outfit.armor.form_id))
        if key in self.rows:
            menu.add_command(label=_fmt("Leave all of %(plugin)s alone", plugin=outfit.armor.plugin), command=lambda: (
                self.set_plugin(outfit.armor.key[1], False), self.app._changed()))
        menu.tk_popup(event.x_root, event.y_root)

    def new_menu(self) -> tk.Menu:
        """A menu for a right click; the one before goes, with its hundred keywords."""
        if self.menu:
            self.menu.destroy()
        self.menu = self.app._menu()
        return self.menu

    def keyword_menu(self, outfit: armor.Outfit, parent: tk.Misc | None = None) -> tk.Menu:
        """Every mod's keywords with a tick each: the ones the item has already, gets, or could get."""
        found = self.scanned
        gets = armor.decide(outfit, found, self.options(True))
        menu = self.app._menu(parent) if parent else self.new_menu()
        menu.ticks = []  # Tk forgets a variable nobody holds
        for family in armor.FAMILIES:
            names = [name for name in found.offered(family) if found.has(family) and (
                not VARIANT.search(name) or name in gets or outfit.has(name.lower()))]
            if not names:
                continue
            inner = self.app._menu(menu)
            for row, name in enumerate(names):
                has = outfit.has(name.lower())
                tick = tk.BooleanVar(value=has or name in gets)
                menu.ticks.append(tick)
                inner.add_checkbutton(
                    label=_fmt("%(keyword)s  (has it)", keyword=name) if has else name, variable=tick,
                    state="disabled" if has else "normal",
                    columnbreak=bool(row) and row % MENU_ROWS == 0, selectcolor=self.app.colors["text"],
                    command=lambda n=name, t=tick: self.pick(outfit.key, n, t.get()))
            menu.add_cascade(label=family, menu=inner)
        menu.add_command(label=_("All keywords..."), command=lambda: KeywordsDialog(self, outfit))
        menu.add_separator()
        menu.add_command(label=_("Back to what was measured"), state="normal" if outfit.key in self.by_hand else "disabled",
                         command=lambda: self.set_by_hand(outfit.key, None))
        return menu

    def pick(self, key: str, keyword: str, on: bool) -> None:
        options = self.options(True)
        armor.pick(self.outfit(key), self.scanned, options, keyword, on)
        self.set_by_hand(key, options.by_hand.get(key))

    def set_by_hand(self, key: str, keywords: dict[str, bool] | None) -> None:
        """What somebody picked for an item, or None to leave it to the measurement."""
        self.by_hand.pop(key, None)
        if keywords:
            self.by_hand[key] = keywords
        self.take_rows()
        if keywords and any(keywords.values()):  # asking for a keyword is asking for the item
            self.set_outfit(key, True)
        self.app._changed()

    def _open_mesh(self, path: Path) -> None:
        try:
            os.startfile(path)
        except (OSError, AttributeError):  # nothing is set to open .nif files
            open_folder(path)
            self.app.status_var.set(_fmt("No program is set to open .nif files, so here is the folder of %(name)s. "
                                         "Set one (NifSkope, for example) in Windows with Open with.", name=path.name))

    def _copy(self, text: str) -> None:
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append(text)

    # ------------------------------------------------------------------ lists

    def _all(self) -> list[armor.Outfit]:
        return self.scanned.all() if self.scanned else []

    def outfit(self, key: str) -> armor.Outfit | None:
        return self.rows[key][0] if key in self.rows else next((o for o in self._all() if o.key == key), None)

    def gets(self, key: str) -> str:
        """The keywords of a row, in words."""
        keywords = ", ".join(self.rows[key][1]) or _("none")
        return _fmt("%(keywords)s  (set by hand)", keywords=keywords) if key in self.by_hand else keywords

    def options(self, dry_run: bool) -> armor.Options:
        app = self.app
        return armor.Options(inputs=list(app.inputs), out=Path(app.out), withheld=sorted(self.withheld),
                             by_hand=copy.deepcopy(self.by_hand),
                             skip_outfits=sorted(self.skip_outfits), skip_plugins=sorted(self.skip_plugins),
                             zip=app.zip, dry_run=dry_run)

    def forget(self) -> None:
        """The load order changed."""
        self.scanned = self.scan_key = self.outcome = None
        self.preview.forget()
        self.take_rows()

    def take_rows(self) -> None:
        self.rows, self.plugins = {}, {}
        options = self.options(True)
        for outfit in self._all():
            keywords = armor.decide(outfit, self.scanned, options)
            if keywords or outfit.key in self.by_hand and not outfit.minor:
                self.rows[outfit.key] = outfit, keywords
                self.plugins.setdefault(outfit.armor.key[1], []).append(outfit.key)
        self.fill()

    def fill(self) -> None:
        app = self.app
        needle = app.search_var.get().strip().lower()

        def wanted(*texts: str) -> bool:
            return not needle or needle in " ".join(texts).lower()

        tree = self.outfits_tree
        state = app._clear(tree)
        shown, theirs = 0, set()
        for key, (outfit, keywords) in self.rows.items():
            measured, status = armor.shows(outfit, _fmt), self.gets(key)
            if not wanted(outfit.name, outfit.armor.plugin, measured, status):
                continue
            shown += 1
            theirs.add(outfit.armor.key[1])
            on = self.outfit_on(key)
            tree.insert("", "end", iid=key, tags=("on" if on else "off",), values=(
                CHECKED if on else UNCHECKED, shown, outfit.name, outfit.armor.plugin, measured,
                status if on else _("left alone")))
        if needle:  # a search also answers "why does this one get nothing?"
            for outfit in self._all():
                if outfit.key in self.rows or not wanted(outfit.name, outfit.armor.plugin):
                    continue
                shown += 1
                if shown > len(self.rows) + FOUND_MAX:
                    break
                tree.insert("", "end", iid=outfit.key, tags=("off",), values=(
                    "", shown, outfit.name, outfit.armor.plugin, armor.shows(outfit, _fmt), self.why_not(outfit)))
        app._restore(tree, state)
        app._heading_tick(tree, self.outfit_on)
        ticked = sum(map(self.outfit_on, self.rows))
        self.outfits_label.configure(text=_fmt("Items that get keywords  (%(on)d of %(total)d ticked)",
                                               on=ticked, total=len(self.rows)))

        tree = self.plugins_tree
        state = app._clear(tree)
        shown = 0
        for plugin, keys in sorted(self.plugins.items()):
            outfit = self.rows[keys[0]][0]
            if plugin not in theirs and not wanted(outfit.armor.plugin, outfit.mod):
                continue
            shown += 1
            tagged = sum(map(self.outfit_on, keys))
            on = self.plugin_on(plugin)
            tree.insert("", "end", iid=plugin, tags=("on" if on else "off",), values=(
                CHECKED if on else UNCHECKED, shown, outfit.armor.plugin, outfit.mod,
                _fmt("%(tagged)d of %(items)s tagged", tagged=tagged,
                     items=_fmt(_n("%(n)d item", "%(n)d items", len(keys)), n=len(keys))) if on else _("left alone")))
        app._restore(tree, state)
        app._heading_tick(tree, self.plugin_on)
        ticked = sum(map(self.plugin_on, self.plugins))
        self.plugins_label.configure(text=_fmt("Their plugins  (%(on)d of %(total)d ticked)",
                                               on=ticked, total=len(self.plugins)))
        self.preview.refresh()

    def why_not(self, outfit: armor.Outfit) -> str:
        """Why an item gets nothing. The keywords it has only explain that where every installed mod
        has been told about it: the others still go by what was measured."""
        has = ", ".join(sorted(outfit.tags))
        if has and all(outfit.tagged(family) for family in armor.FAMILIES if self.scanned.has(family)):
            return _fmt("left as it is, has %(keywords)s", keywords=has)
        if outfit.note:
            why = _("nothing")
        elif outfit.loose:
            why = _("nothing; right-click to pick keywords")
        elif outfit.bare() or any(outfit.opens) or self.scanned.has(armor.SPH) and armor.sph_keywords(outfit):
            why = _("nothing more") if has else _("nothing, turned off in the options")
        else:
            why = _("nothing, a covering outfit needs none")
        return _fmt("%(why)s; has %(keywords)s", why=why, keywords=has) if has else why

    # ------------------------------------------------------------------ results

    def take_scan(self, found: armor.Scan, key: tuple) -> None:
        self.scanned, self.scan_key = found, key
        self.preview.forget()
        self.take_rows()

    def take_outcome(self, outcome: armor.Outcome) -> None:
        self.outcome = outcome
        self.take_rows()
        self._fill_changes(outcome)

    def _fill_changes(self, o: armor.Outcome) -> None:
        tree = self.changes_tree
        tree.delete(*tree.get_children())
        if o.decisions:
            top = tree.insert("", "end", open=True, text=_("By keyword"))
            for keyword, items in armor.by_keyword(o.decisions):
                node = tree.insert(top, "end", text=keyword, values=(len(items), ""))
                for d in items:
                    tree.insert(node, "end", text=d.outfit.name, values=("", d.outfit.armor.plugin))
            top = tree.insert("", "end", open=True, text=_("By plugin"))
            for plugin, items in armor.by_plugin(o.decisions):
                node = tree.insert(top, "end", text=plugin, values=(len(items), items[0].outfit.mod))
                for d in items:
                    outfit = d.outfit
                    item = tree.insert(node, "end", text=outfit.name, values=("", ", ".join(d.keywords)))
                    for region, share in (outfit.shares or {}).items():
                        tree.insert(item, "end", text=i18n.shown(region),
                                    values=("", _fmt("%(share).0f%% covered", share=share * 100)))
        else:
            tree.insert("", "end", text=_("Nothing to tag"),
                        values=("", _("every outfit that shows skin has its keywords")))
        if o.left_alone:
            node = tree.insert("", "end", text=_("Left alone, unticked"), values=(len(o.left_alone), ""))
            for outfit in o.left_alone:
                tree.insert(node, "end", text=outfit.name, values=("", outfit.armor.plugin))
        unmeasured = armor.not_measured(self.scanned) if self.scanned else {}
        if unmeasured:
            node = tree.insert("", "end", text=_("Not measured"), values=(sum(map(len, unmeasured.values())), ""))
            for note, outfits in sorted(unmeasured.items()):
                why = tree.insert(node, "end", text=i18n.shown(note), values=(len(outfits), ""))
                for outfit in outfits:
                    tree.insert(why, "end", text=outfit.name, values=("", outfit.armor.plugin))
        if o.problems:
            node = tree.insert("", "end", open=True, text=_("Problems"), values=(len(o.problems), ""))
            for problem in o.problems:
                tree.insert(node, "end", text=i18n.shown(problem))

    def after_preview(self, o: armor.Outcome) -> tuple[str, str]:
        """The status line and the Run button's text."""
        text = (_fmt("Preview: %(items)s to tag",
                     items=_fmt(_n("%(n)d item", "%(n)d items", len(o.decisions)), n=len(o.decisions)))
                if o.decisions else _("Preview: nothing to tag"))
        if o.left_alone:
            text += _fmt(", %(n)d left alone", n=len(o.left_alone))
        text += _(". Tick or untick, then press Run.")
        if o.problems:
            text += " " + _fmt("%(problems)s in the report.",
                               problems=_fmt(_n("%(n)d problem", "%(n)d problems", len(o.problems)), n=len(o.problems)))
        return text, _("Run") if o.decisions else _("Run (nothing to write)")

    def after_run(self, o: armor.Outcome) -> tuple[str, str]:
        instance = install.mo2()
        if not o.out:
            text = _("Nothing to write.")
        elif not o.written:
            text = _fmt("Nothing to tag: removed the earlier %(file)s from %(out)s.", file=armor.KID_FILE, out=o.out)
        elif instance and o.out.parent == instance.mods.resolve():
            text = _fmt("Tagged %(items)s in the mod \"%(mod)s\". Close slsbPatcher so MO2 picks it up; KID gives "
                        "out the keywords when the game starts.",
                        items=_fmt(_n("%(n)d item", "%(n)d items", len(o.decisions)), n=len(o.decisions)),
                        mod=o.out.name)
        else:
            text = _fmt("Wrote %(file)s to %(out)s. Install that folder as a mod; KID gives out the keywords when "
                        "the game starts.", file=armor.KID_FILE, out=o.out)
        if o.problems:
            text += " " + _fmt("%(problems)s in the report.",
                               problems=_fmt(_n("%(n)d problem", "%(n)d problems", len(o.problems)), n=len(o.problems)))
        return text, _("Done. Run again")

    def remember(self) -> dict:
        return {"armor_keywords_off": sorted(self.withheld), "armor_by_hand": self.by_hand,
                "armor_skip_outfits": sorted(self.skip_outfits), "armor_skip_plugins": sorted(self.skip_plugins)}


class KeywordList(ttk.Frame):
    """The keywords that measuring gives out, with a tick each; a mod's row ticks all of its own.
    For the options window, which takes `off` when OK is clicked."""

    def __init__(self, parent, page: ArmorPage):
        super().__init__(parent)
        self.off = set(page.withheld)
        self.columnconfigure(0, weight=1)
        self.found = page.scanned
        self.items: dict[str, int] = {}
        if self.found:  # how many items each would go to
            options = page.options(True)
            options.withheld = []
            for outfit in self.found.all():
                for name in armor.decide(outfit, self.found, options):
                    self.items[name.lower()] = self.items.get(name.lower(), 0) + 1
        self.tree = page.app._tree(self, (
            ("tick", "", 34, False, "center"), ("name", _("Keyword"), 210, True, "w"),
            ("when", _("When"), 330, True, "w"), ("items", _("Items"), 130, False, "w")))
        self.tree.configure(height=12)
        self.tree.tag_configure("off", foreground=page.app.colors["off"])
        self.tree.tag_configure("on", foreground=page.app.colors["text"])
        self.tree.tag_configure("mod", font=("Segoe UI", 10, "bold"))
        self.tree.bind("<Button-1>", self._click)
        self.tree.bind("<space>", lambda _event: [self.toggle(row) for row in self.tree.selection()[:1]])
        self._fill()

    def _names(self, row: str) -> list[str]:
        return [name for name, _ in armor.MEASURED[row]] if row in armor.MEASURED else [row]

    def toggle(self, row: str) -> None:
        names = set(self._names(row))
        self.off = self.off - names if names <= self.off else self.off | names
        self._fill()

    def _click(self, event) -> None:
        row = self.tree.identify_row(event.y)
        if row and self.tree.identify_column(event.x) == "#1":
            self.toggle(row)

    def _fill(self) -> None:
        chosen, at = self.tree.selection(), self.tree.yview()[0]
        self.tree.delete(*self.tree.get_children())
        for family, keywords in armor.MEASURED.items():
            names = self._names(family)
            on = sum(name not in self.off for name in names)
            there = not self.found or self.found.has(family)
            self.tree.insert("", "end", iid=family, tags=("on" if on else "off", "mod"), values=(
                CHECKED if on else UNCHECKED, family,
                _fmt("%(on)d of %(keywords)s given out", on=on,
                     keywords=_fmt(_n("%(n)d keyword", "%(n)d keywords", len(names)), n=len(names))),
                "" if there else _("not installed")))
            for name, when in keywords:
                on = name not in self.off
                items = "" if not self.found or not there else (
                    _fmt(_n("%(n)d item", "%(n)d items", self.items.get(name.lower(), 0)),
                         n=self.items.get(name.lower(), 0))
                    if name.lower() in self.found.keywords else _("not installed"))
                self.tree.insert("", "end", iid=name, tags=("on" if on else "off",),
                                 values=(CHECKED if on else UNCHECKED, f"      {name}",
                                         i18n.shown(when), items))
        self.tree.selection_set(chosen)
        self.tree.yview_moveto(at)


class KeywordsDialog(tk.Toplevel):
    """Every keyword of the load order, with a search box, to give to one item."""

    def __init__(self, page: ArmorPage, outfit: armor.Outfit):
        app = page.app
        super().__init__(app.root, bg=app.colors["bg"])
        self.page, self.outfit, self.found = page, outfit, page.scanned
        self.options = page.options(True)
        gets = armor.decide(outfit, self.found, self.options)
        ours = [name for family in armor.FAMILIES for name in self.found.offered(family)]
        # What it has or gets comes first; the many variants of AND's keywords last.
        ours.sort(key=lambda name: 0 if name in gets or outfit.has(name.lower()) else 2 if VARIANT.search(name) else 1)
        internal = {name for name in self.found.keywords if name.startswith("tng_")}  # TNG's own notes on what it has done
        rest = sorted((name for low, name in self.found.keywords.items() if not armor._family(name) and low not in internal),
                      key=str.lower)
        self.names, self.ours = ours + rest, len(ours)
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._fill())
        self.title(_fmt("Keywords of %(name)s", name=outfit.name))
        self.transient(app.root)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)

        body = ttk.Frame(self, padding=(14, 12, 14, 4))
        body.grid(row=0, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(1, weight=1)
        top = ttk.Frame(body)
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        ttk.Label(top, style="Muted.TLabel", justify="left", wraplength=600, text=_fmt(
            "%(id)s\nTick what this item should get. What it has from its own mod or another KID file "
            "cannot be taken away. A search looks through every keyword in the load order.",
            id=outfit.armor.form_id)).pack(anchor="w")
        search = ttk.Frame(top)
        search.pack(anchor="w", pady=(8, 0))
        entry = ttk.Entry(search, textvariable=self.search_var, width=40)
        entry.pack(side="left", ipady=2)
        ttk.Label(search, text=" ⌕", font=("Segoe UI", 12)).pack(side="left")
        self.tree = app._tree(body, (("tick", "", 34, False, "center"), ("name", _("Keyword"), 300, True, "w"),
                                     ("state", "", 260, True, "w")))
        self.tree.tag_configure("off", foreground=app.colors["off"])
        self.tree.tag_configure("on", foreground=app.colors["text"])
        self.tree.bind("<Button-1>", self._click)
        self.tree.bind("<space>", lambda _event: [self.toggle(name) for name in self.tree.selection()[:1]])

        footer = ttk.Frame(self, padding=(14, 8, 14, 12))
        footer.grid(row=1, column=0, sticky="ew")
        self.count = ttk.Label(footer, style="Muted.TLabel")
        self.count.pack(side="left")
        ttk.Button(footer, text=_("Cancel"), command=self.destroy, width=12).pack(side="right")
        ttk.Button(footer, text=_("OK"), command=self.ok, width=12).pack(side="right", padx=(0, 6))
        self._fill()
        self.minsize(520, 380)
        self.geometry(f"700x640+{app.root.winfo_rootx() + 80}+{max(app.root.winfo_rooty() + 40, 20)}")
        self.wait_visibility()  # a grab on a window that is not mapped yet fails
        self.grab_set()
        entry.focus_set()

    def _fill(self) -> None:
        needle = self.search_var.get().strip().lower()
        gets = set(armor.decide(self.outfit, self.found, self.options))
        hand = {name.lower() for name in self.options.by_hand.get(self.outfit.key, {})}
        sources = {name.lower(): source for name, source in self.outfit.tags.items()}
        at = self.tree.yview()[0]
        chosen = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        names = [name for name in (self.names if needle else self.names[:self.ours]) if needle in name.lower()]
        for name in names[:FOUND_MAX]:
            has, on, by_hand = name.lower() in sources, name in gets, name.lower() in hand
            state = (_fmt("has it, from %(source)s", source=sources[name.lower()]) if has else
                     (_("by hand") if on else _("taken off by hand")) if by_hand else _("measured") if on else "")
            self.tree.insert("", "end", iid=name, tags=("on" if on or has else "off",),
                             values=(CHECKED if on or has else UNCHECKED, name, state))
        self.tree.selection_set([name for name in chosen if self.tree.exists(name)])
        self.tree.yview_moveto(at)
        text = _fmt("Gets %(keywords)s", keywords=_fmt(_n("%(n)d keyword", "%(n)d keywords", len(gets)), n=len(gets)))
        if len(names) > FOUND_MAX:
            text += _fmt("; showing %(shown)d of %(total)d, search for more", shown=FOUND_MAX, total=len(names))
        self.count.configure(text=text)

    def _click(self, event) -> None:
        if self.tree.identify_column(event.x) == "#1" and self.tree.identify_region(event.x, event.y) == "cell":
            self.toggle(self.tree.identify_row(event.y))

    def toggle(self, name: str) -> None:
        if name and not self.outfit.has(name.lower()):
            on = name not in armor.decide(self.outfit, self.found, self.options)
            armor.pick(self.outfit, self.found, self.options, name, on)
            self._fill()

    def ok(self) -> None:
        self.destroy()
        self.page.set_by_hand(self.outfit.key, self.options.by_hand.get(self.outfit.key))


class PreviewTab:
    """The outfit clicked, on a plain figure from two opposite sides, with the spots measured on it."""

    EMPTY = "Click an outfit on the left to see it here."  # msgid; the text shown is translated

    def __init__(self, page: ArmorPage, tabs: ttk.Notebook):
        self.page, self.app, self.tabs = page, page.app, tabs
        self.key = ""                                   # the outfit shown
        self.picture: preview.Picture | str = _("Click an outfit on the left to see it here.")  # or why there is none
        self.turn = self.tilt = 0.0                      # degrees; tilt is up to 90 above, down to -90 below
        self.images: list[tk.PhotoImage] = []           # Tk shows an image only as long as somebody holds it
        self._load_job = self._draw_job = None
        self._drag: tuple[int, int, float, float] | None = None

        self.frame = frame = ttk.Frame(tabs, padding=(10, 8))
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(2, weight=1)
        self.title = ttk.Label(frame, style="Title.TLabel")
        self.title.grid(row=0, column=0, sticky="w")
        self.detail = ttk.Label(frame, style="Muted.TLabel", justify="left")
        self.detail.grid(row=1, column=0, sticky="ew", pady=(2, 6))
        self.canvas = tk.Canvas(frame, highlightthickness=0, bd=0, width=200, height=200, cursor="fleur")
        self.canvas.grid(row=2, column=0, sticky="nsew")
        self.canvas.bind("<Configure>", lambda _event: self.redraw())
        self.canvas.bind("<Button-1>", self._grab)
        self.canvas.bind("<B1-Motion>", self._pull)
        frame.bind("<Configure>", lambda event: self.detail.configure(wraplength=max(event.width - 24, 200)))

        shares = ttk.Frame(frame)
        shares.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        self.shares = {}
        for column, region in enumerate(coverage.REGIONS):
            shares.columnconfigure(column, weight=1, uniform="shares")
            ttk.Label(shares, text=i18n.shown(region), style="Muted.TLabel").grid(
                row=0, column=column)
            self.shares[region] = ttk.Label(shares)
            self.shares[region].grid(row=1, column=column)
        self.legend = ttk.Label(frame, style="Muted.TLabel")
        self.legend.grid(row=4, column=0, sticky="w", pady=(6, 0))

        buttons = ttk.Frame(frame)
        buttons.grid(row=5, column=0, sticky="ew", pady=(8, 0))
        for text, width, command in (("◀", 3, lambda: self.turn_to(self.turn - 30, self.tilt)),
                                     ("▶", 3, lambda: self.turn_to(self.turn + 30, self.tilt)),
                                     ("▲", 3, lambda: self.turn_to(self.turn, self.tilt + 30)),
                                     ("▼", 3, lambda: self.turn_to(self.turn, self.tilt - 30)),
                                     (_("Front and back"), 0, lambda: self.turn_to(0, 0)),
                                     (_("Sides"), 0, lambda: self.turn_to(90, 0))):
            button = ttk.Button(buttons, text=text, command=command)
            if width:
                button.configure(width=width)
            button.pack(side="left", padx=(0, 6))
        self.ticked = tk.BooleanVar()
        self.tick = ttk.Checkbutton(buttons, text=_("Give it these keywords"), variable=self.ticked, command=self._tick)
        self.tick.pack(side="right")
        self.pick = ttk.Button(buttons, text=_("Keywords ▾"), command=self._pick)
        self.pick.pack(side="right", padx=(0, 10))
        tabs.add(frame, text=_("Preview"))
        self.refresh()

    # ---- what is shown

    def clicked(self, event) -> None:
        tree = self.page.outfits_tree
        if tree.identify_region(event.x, event.y) == "cell" and tree.identify_column(event.x) != "#1":
            self.tabs.select(self.frame)

    def selected(self, _event=None) -> None:
        keys = self.page.outfits_tree.selection()
        if keys and keys[0] != self.key:  # filling the list empties the selection for a moment: keep showing it
            self.key = keys[0]
            self.refresh()
            if self._load_job:
                self.app.root.after_cancel(self._load_job)
            self._load_job = self.app.root.after(60, self._load)  # an arrow key held down skips the ones between

    def forget(self) -> None:
        """Another scan: the outfit shown may look different now, or be gone."""
        self.picture = _("Click an outfit on the left to see it here.")
        if self.page.outfit(self.key):
            self._load()
        else:
            self.key = ""
            self.redraw()

    def _load(self) -> None:
        self._load_job = None
        outfit = self.page.outfit(self.key)
        self.picture = armor.picture(outfit, self.page.scanned) if outfit else _("Click an outfit on the left to see it here.")
        self.refresh()
        self.redraw()

    def refresh(self) -> None:
        """The words around the picture: a tick or an option may have changed them."""
        outfit = self.page.outfit(self.key)
        drawn = isinstance(self.picture, preview.Picture)
        row = self.page.rows.get(self.key)
        self.title.configure(text=outfit.name if outfit else _("Preview"))
        sph = bool(outfit) and self.page.scanned.has(armor.SPH)
        given = row[1] if row and self.page.outfit_on(self.key) else ()  # by hand too: a sentence must not deny them
        self.detail.configure(text="" if not outfit else f"{outfit.armor.form_id}{_(', ')}{armor.slot_words(outfit, _fmt)}\n" + (
            f"{armor.shows(outfit, _fmt)}: {self.page.gets(self.key)}" if row else self.page.why_not(outfit))
            + "".join(f"\n{words}" for words in (armor.groin_words(outfit, _fmt), armor.skirt_words(outfit, _fmt),
                                                  not row and armor.away_words(outfit, self.page.scanned, _fmt),
                                                  sph and armor.hair_words(outfit, _fmt),
                                                  sph and armor.hidden_hair_words(outfit, _fmt, given),
                                                  sph and armor.sph_slot_words(outfit, _fmt)) if words))
        self.pick.configure(state="normal" if outfit and not outfit.minor else "disabled")
        self.ticked.set(bool(row) and self.page.outfit_on(self.key))
        self.tick.configure(state="normal" if row else "disabled")
        legend = ""
        if drawn:
            measured = self.picture.look.measured
            values = measured.cloth if outfit and outfit.loose else measured.covered
            legend = _("Dots: where it was measured. Green is covered, red is bare. Drag to turn and tilt.")
            hidden = self.picture.look.see_through
            if hidden:
                legend += " " + _fmt("%(parts)s not drawn.",
                                     parts=_fmt(_n("%(n)d see-through part", "%(n)d see-through parts", hidden),
                                                n=hidden))
        for region, label in self.shares.items():
            label.configure(text=f"{values[region]:.0%}" if drawn else "",
                            style="Warn.TLabel" if drawn and values[region] < coverage.BARE_BELOW else "TLabel")
        self.legend.configure(text=legend)

    def _pick(self) -> None:
        outfit = self.page.outfit(self.key)
        if outfit:
            self.page.keyword_menu(outfit).tk_popup(self.pick.winfo_rootx(), self.pick.winfo_rooty() + self.pick.winfo_height())

    def _tick(self) -> None:
        self.page.set_outfit(self.key, self.ticked.get())
        self.app._changed()

    # ---- the picture

    def turn_to(self, turn: float, tilt: float) -> None:
        self.turn, self.tilt = turn % 360, min(max(tilt, -90.0), 90.0)
        self.redraw()

    def _grab(self, event) -> None:
        self._drag = event.x, event.y, self.turn, self.tilt

    def _pull(self, event) -> None:
        if self._drag:
            x, y, turn, tilt = self._drag
            self.turn_to(turn + (x - event.x) * 0.7, tilt + (event.y - y) * 0.5)

    def _seen_from(self, turn: float) -> str:
        side = {0: _("front"), 90: _("right side"), 180: _("back"), 270: _("left side")}.get(round(turn) % 360, "")
        height = _("from above") if self.tilt >= 15 else _("from below") if self.tilt <= -15 else ""
        return ", ".join(word for word in (side, height) if word)

    def redraw(self) -> None:
        if not self._draw_job:  # several reasons at once, a resize or a drag, draw one picture
            self._draw_job = self.app.root.after_idle(self._draw)

    def _draw(self) -> None:
        self._draw_job = None
        canvas, colors = self.canvas, self.app.colors
        width, height = canvas.winfo_width() // 2, canvas.winfo_height() - 20
        canvas.delete("all")
        self.images = []
        if width < 40 or height < 60:  # not shown yet
            return
        if isinstance(self.picture, str):
            canvas.create_text(width, height // 2, text=self.picture, fill=colors["muted"], width=2 * width - 40)
            return
        for side in (0, 1):
            turn = (self.turn + 180 * side) % 360
            pixels = preview.draw(self.picture, turn, width, height, _rgb(colors["panel"]), _rgb(colors["off"]), self.tilt)
            image = tk.PhotoImage(master=canvas, data=preview.ppm(pixels), format="ppm")
            self.images.append(image)
            canvas.create_image(side * width, 0, image=image, anchor="nw")
            canvas.create_text(side * width + width // 2, height + 10, text=self._seen_from(turn), fill=colors["muted"])

    def themed(self) -> None:
        self.canvas.configure(bg=self.app.colors["panel"])
        self.redraw()


def _rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
