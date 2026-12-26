"""Tests for the translation layer: parsing, lookup order, fallbacks. No window needed.

Run: py -m unittest discover -s tests
"""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

from slsbpatcher import i18n

BS = chr(92)  # one backslash: .po escapes are written with it


def po(*parts: str) -> bytes:
    """A .po file from lines, with real newlines (a quoted text cannot hold them)."""
    return "".join(part + "\n" for part in parts).encode("utf-8")


class CatalogTests(unittest.TestCase):
    """The .po parser, through the public lookups."""

    def setUp(self):
        self._saved = (dict(i18n._catalog), i18n._plural, i18n._lang)
        i18n._catalog.clear()
        i18n._plural = None
        i18n._lang = "en"

    def tearDown(self):
        i18n._catalog.clear()
        i18n._catalog.update(self._saved[0])
        i18n._plural = self._saved[1]
        i18n._lang = self._saved[2]

    def test_english_survives_when_nothing_is_loaded(self):
        self.assertEqual(i18n._("Patched 1 of 1 registry."), "Patched 1 of 1 registry.")
        self.assertEqual(i18n._n("%(n)d tag", "%(n)d tags", 1), "%(n)d tag")
        self.assertEqual(i18n._n("%(n)d tag", "%(n)d tags", 4), "%(n)d tags")

    def test_single_entry(self):
        i18n._merge(po('msgid "Hello"', 'msgstr "Bonjour"'))
        self.assertEqual(i18n._("Hello"), "Bonjour")

    def test_empty_translation_falls_back_to_english(self):
        i18n._merge(po('msgid "Hello"', 'msgstr ""'))
        self.assertEqual(i18n._("Hello"), "Hello")

    def test_fuzzy_is_skipped_and_does_not_leak_to_the_next_entry(self):
        i18n._merge(po("#, fuzzy", 'msgid "Old"', 'msgstr "stale"', "",
                       'msgid "Next"', 'msgstr "fresh"'))
        self.assertEqual(i18n._("Old"), "Old")
        self.assertEqual(i18n._("Next"), "fresh")

    def test_extracted_msgid_after_a_fuzzy_flag_keeps_it_fuzzy(self):
        """A re-extracted entry has "#, fuzzy" then "#| msgid": the second line used to clear it."""
        i18n._merge(po("#, fuzzy", '#| msgid "Old"', 'msgid "New"', 'msgstr "stale"', "",
                       'msgid "Next"', 'msgstr "fresh"'))
        self.assertEqual(i18n._("New"), "New")
        self.assertEqual(i18n._("Next"), "fresh")

    def test_a_later_file_overrides_single_entries(self):
        i18n._merge(po('msgid "A"', 'msgstr "builtin-A"', "", 'msgid "B"', 'msgstr "builtin-B"'))
        i18n._merge(po('msgid "A"', 'msgstr "user-A"'))
        self.assertEqual(i18n._("A"), "user-A")
        self.assertEqual(i18n._("B"), "builtin-B")

    def test_continuation_lines_are_joined(self):
        i18n._merge(po('msgid "multi"', 'msgstr ""',
                       '"one' + BS + 'n"', '"two ' + BS + '"q' + BS + '""'))
        self.assertEqual(i18n._("multi"), 'one\ntwo "q"')

    def test_plural_forms_come_from_the_header(self):
        i18n._merge(po('msgid ""', 'msgstr ""', '"Plural-Forms: nplurals=1; plural=0;' + BS + 'n"', "",
                       'msgid "%(n)d tag"', 'msgid_plural "%(n)d tags"', 'msgstr[0] "%(n)d 个标签"'))
        self.assertEqual(i18n._n("%(n)d tag", "%(n)d tags", 1), "%(n)d 个标签")
        self.assertEqual(i18n._n("%(n)d tag", "%(n)d tags", 9), "%(n)d 个标签")

    def test_two_plural_forms(self):
        i18n._merge(po('msgid ""', 'msgstr ""', '"Plural-Forms: nplurals=2; plural=(n != 1);' + BS + 'n"', "",
                       'msgid "%(n)d tag"', 'msgid_plural "%(n)d tags"',
                       'msgstr[0] "%(n)d Tag"', 'msgstr[1] "%(n)d Tags"'))
        self.assertEqual(i18n._n("%(n)d tag", "%(n)d tags", 1), "%(n)d Tag")
        self.assertEqual(i18n._n("%(n)d tag", "%(n)d tags", 2), "%(n)d Tags")

    def test_a_broken_file_never_raises(self):
        for data in (b"", b"@@@ not a po @@@\n", bytes(range(256)), b'msgid "T"\nmsgstr "un'):
            i18n._merge(data)
        self.assertEqual(i18n._("T"), "T")

    def test_gbk_and_bom_are_accepted(self):
        i18n._merge(("msgid \"gbk\"\nmsgstr \"中文\"\n").encode("gbk"))
        self.assertEqual(i18n._("gbk"), "中文")
        i18n._catalog.clear()
        i18n._merge(("msgid \"bom\"\nmsgstr \"bom text\"\n").encode("utf-8-sig"))
        self.assertEqual(i18n._("bom"), "bom text")


class FormatTests(unittest.TestCase):
    """_fmt must lose a translation rather than crash the window."""

    def setUp(self):
        self._saved = (dict(i18n._catalog), i18n._lang)

    def tearDown(self):
        i18n._catalog.clear()
        i18n._catalog.update(self._saved[0])
        i18n._lang = self._saved[1]

    def test_translated_formatting(self):
        i18n._merge(po('msgid "%(n)d scene"', 'msgstr "%(n)d 个场景"'))
        self.assertEqual(i18n._fmt("%(n)d scene", n=3), "3 个场景")

    def test_a_wrong_placeholder_name_falls_back_to_english(self):
        i18n._merge(po('msgid "%(n)d scene"', 'msgstr "%(count)d 个场景"'))
        self.assertEqual(i18n._fmt("%(n)d scene", n=3), "3 scene")

    def test_an_english_message_with_a_bare_percent_is_returned_as_it_is(self):
        self.assertEqual(i18n._fmt("100% done"), "100% done")


class LazyTests(unittest.TestCase):
    """Text for a report, the log or an error: English as a string, translated where it is shown."""

    def setUp(self):
        self._saved = (dict(i18n._catalog), i18n._plural, i18n._lang)
        i18n._catalog.clear()
        i18n._plural = None

    def tearDown(self):
        i18n._catalog.clear()
        i18n._catalog.update(self._saved[0])
        i18n._plural, i18n._lang = self._saved[1], self._saved[2]

    def test_as_a_string_it_is_english_whatever_the_language(self):
        i18n._merge(po('msgid "not a folder: %(path)s"', 'msgstr "kein Ordner: %(path)s"'))
        text = i18n.lazy("not a folder: %(path)s", path="X:/a")
        self.assertEqual(text, "not a folder: X:/a")
        self.assertEqual(f"scan failed, {text}", "scan failed, not a folder: X:/a")
        self.assertEqual(str(FileNotFoundError(text)), "not a folder: X:/a")
        self.assertEqual(i18n.shown(text), "kein Ordner: X:/a")

    def test_an_error_raised_with_it_is_shown_translated(self):
        i18n._merge(po('msgid "not a folder: %(path)s"', 'msgstr "kein Ordner: %(path)s"', "",
                       'msgid "Failed: %(error)s"', 'msgstr "Fehler: %(error)s"'))
        error = RuntimeError(i18n.lazy("not a folder: %(path)s", path="X:/a"))
        self.assertEqual(i18n.shown(error), "kein Ordner: X:/a")
        self.assertEqual(i18n._fmt("Failed: %(error)s", error=error), "Fehler: kein Ordner: X:/a")
        self.assertEqual(i18n.shown(OSError("disk full")), "disk full")  # an error of somebody else's

    def test_text_inside_text_is_translated_with_it(self):
        i18n._merge(po('msgid "its mesh is gone"', 'msgstr "Netz fehlt"', "",
                       'msgid "%(item)s: %(note)s"', 'msgstr "%(item)s - %(note)s"'))
        problem = i18n.lazy("%(item)s: %(note)s", item="Boots", note=i18n.lazy("its mesh is gone"))
        self.assertEqual(problem, "Boots: its mesh is gone")
        self.assertEqual(i18n.shown(problem), "Boots - Netz fehlt")

    def test_two_english_forms_and_the_plural_of_the_language(self):
        one = i18n.lazy_n("%(n)d file is missing", "%(n)d files are missing", 1, n=1)
        many = i18n.lazy_n("%(n)d file is missing", "%(n)d files are missing", 3, n=3)
        self.assertEqual((one, many), ("1 file is missing", "3 files are missing"))
        i18n._merge(po('msgid ""', 'msgstr ""', '"Plural-Forms: nplurals=1; plural=0;' + BS + 'n"', "",
                       'msgid "%(n)d file is missing"', 'msgid_plural "%(n)d files are missing"',
                       'msgstr[0] "%(n)d 个文件缺失"'))
        self.assertEqual((i18n.shown(one), i18n.shown(many)), ("1 个文件缺失", "3 个文件缺失"))

    def test_a_marked_table_entry_is_english_until_it_is_shown(self):
        entry = i18n.N_("covers the chest")
        self.assertIs(type(entry), str)
        i18n._merge(po('msgid "covers the chest"', 'msgstr "bedeckt die Brust"'))
        self.assertEqual(entry, "covers the chest")
        self.assertEqual(i18n.shown(entry), "bedeckt die Brust")
        self.assertEqual(i18n.shown("not a text of ours"), "not a text of ours")
        self.assertEqual(i18n.shown(3), "3")

    def test_a_broken_translation_falls_back_to_english(self):
        i18n._merge(po('msgid "not a folder: %(path)s"', 'msgstr "kein Ordner: %(pfad)s"'))
        self.assertEqual(i18n.shown(i18n.lazy("not a folder: %(path)s", path="X:/a")), "not a folder: X:/a")

    def test_an_error_is_kept_as_its_words(self):
        """The object would keep its traceback, and the frames of a scan, alive in a list of problems."""
        try:
            raise OSError("disk full")
        except OSError as error:
            text = i18n.lazy("cannot read %(name)s: %(error)s", name="a.ini", error=error)
        self.assertEqual(text, "cannot read a.ini: disk full")
        self.assertEqual(text.values["error"], "disk full")


class LayerTests(unittest.TestCase):
    """The three folders, and that the later ones win."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.saved = (i18n._localedirs, dict(i18n._catalog), i18n._lang)
        self.builtin = self.root / "builtin"
        self.tool = self.root / "tool"
        self.appdata = self.root / "appdata"
        i18n._localedirs = lambda: [self.builtin, self.tool, self.appdata]

    def tearDown(self):
        i18n._localedirs, catalog, lang = self.saved
        i18n._catalog.update(catalog)
        i18n._lang = lang
        self._tmp.cleanup()

    def write(self, folder: Path, lines: list[str], lang: str = "zh_CN") -> None:
        path = folder / lang / (i18n.DOMAIN + ".po")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(po(*lines))

    def test_later_folders_override_earlier_ones_per_entry(self):
        self.write(self.builtin, ['msgid "A"', 'msgstr "builtin-A"', "", 'msgid "B"', 'msgstr "builtin-B"'])
        self.write(self.tool, ['msgid "A"', 'msgstr "tool-A"'])
        self.write(self.appdata, ['msgid "C"', 'msgstr "appdata-C"'])
        self.assertEqual(i18n.install_locale("zh_CN"), "zh_CN")
        self.assertEqual(i18n._("A"), "tool-A")
        self.assertEqual(i18n._("B"), "builtin-B")
        self.assertEqual(i18n._("C"), "appdata-C")

    def test_a_language_without_files_is_english(self):
        i18n.install_locale("ja_JP")
        self.assertEqual(i18n._("Hello"), "Hello")
        self.assertEqual(i18n.current(), "ja_JP")

    def test_available_lists_the_installed_languages(self):
        self.write(self.builtin, ['msgid "A"', 'msgstr "a"'])
        self.write(self.appdata, ['msgid "A"', 'msgstr "a"'], lang="de_DE")
        self.assertEqual(i18n.available(), ["de_DE", "en", "zh_CN"])

    def test_frozen_build_reads_the_language_folder_beside_the_exe(self):
        """PyInstaller unpacks into sys._MEIPASS; the built-in folder must follow it."""
        saved_meipass = getattr(sys, "_MEIPASS", None)
        sys._MEIPASS = str(self.root / "meipass")
        try:
            from slsbpatcher import install

            real_localedirs = self.saved[0]  # the function before this class replaced it
            saved = install.tool_folder
            install.tool_folder = lambda: None
            old_appdata = os.environ.get("APPDATA")
            os.environ["APPDATA"] = str(self.root / "appdata")
            try:
                folders = real_localedirs()
            finally:
                install.tool_folder = saved
                if old_appdata is None:
                    os.environ.pop("APPDATA", None)
                else:
                    os.environ["APPDATA"] = old_appdata
        finally:
            if saved_meipass is None:
                del sys._MEIPASS
            else:
                sys._MEIPASS = saved_meipass
        self.assertEqual(folders[0], self.root / "meipass" / "language")
        # %APPDATA%/slsbPatcher/language is part of the search even when the exe folder is writable.
        self.assertIn(self.root / "appdata" / "slsbPatcher" / "language", folders)

    def test_build_puts_the_built_in_catalog_where_localedirs_finds_it(self):
        """The bug this guards: --add-data used slsbpatcher/language but _MEIPASS/language was read."""
        source = (Path(__file__).resolve().parent.parent / "scripts" / "build.py").read_text(encoding="utf-8")
        self.assertIn("{os.pathsep}language", source)
        self.assertNotIn("{os.pathsep}slsbpatcher/language", source)

    def test_both_exes_carry_the_translation_catalogs(self):
        """The window and the command line each need the .po files inside their own exe."""
        import importlib.util

        path = Path(__file__).resolve().parent.parent / "scripts" / "build.py"
        spec = importlib.util.spec_from_file_location("_build", path)
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        extras = {name: extra for name, _mode, _entry, extra in build.exe_builds()}
        for name in ("slsbPatcher", "slsbPatcher-cli"):
            extra = extras[name]
            destinations = [extra[index + 1] for index, arg in enumerate(extra) if arg == "--add-data"]
            self.assertTrue(any(path.endswith(f"{os.pathsep}language/zh_CN") for path in destinations))

    def test_the_translators_download_is_the_template_and_its_instructions(self):
        import importlib.util
        import zipfile

        path = Path(__file__).resolve().parent.parent / "scripts" / "build.py"
        spec = importlib.util.spec_from_file_location("_build", path)
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        with tempfile.TemporaryDirectory() as folder:
            archive = build.template_zip(Path(folder))
            self.assertEqual(archive.name, f"slsbPatcher-{build.__version__}-translation-template.zip")
            with zipfile.ZipFile(archive) as packed:
                self.assertEqual(sorted(packed.namelist()), ["README.txt", "slsbpatcher.pot"])
                template = path.parent.parent / "slsbpatcher" / "language" / "slsbpatcher.pot"
                self.assertEqual(packed.read("slsbpatcher.pot"), template.read_bytes())
                self.assertIn(b"language\\de\\slsbpatcher.po", packed.read("README.txt"))


class LanguageTests(unittest.TestCase):
    """Which language wins: --lang, the environment, the setting, Windows, English."""

    def setUp(self):
        self.saved = (i18n.available, i18n._settings_language, i18n._system_language,
                      os.environ.get("SLSBPATCHER_LANG"))
        i18n.available = lambda: ["en", "zh_CN"]
        i18n._settings_language = lambda: ""
        i18n._system_language = lambda: ""

    def tearDown(self):
        i18n.available, i18n._settings_language, i18n._system_language, saved = self.saved
        if saved is None:
            os.environ.pop("SLSBPATCHER_LANG", None)
        else:
            os.environ["SLSBPATCHER_LANG"] = saved

    def test_explicit_wins(self):
        os.environ["SLSBPATCHER_LANG"] = "zh_CN"
        self.assertEqual(i18n.resolve_language("en"), "en")

    def test_environment_beats_the_setting(self):
        os.environ["SLSBPATCHER_LANG"] = "zh_CN"
        i18n._settings_language = lambda: "en"
        self.assertEqual(i18n.resolve_language(), "zh_CN")

    def test_the_setting_is_used_when_the_environment_is_silent(self):
        os.environ.pop("SLSBPATCHER_LANG", None)
        i18n._settings_language = lambda: "zh_CN"
        self.assertEqual(i18n.resolve_language(), "zh_CN")

    def test_windows_uses_a_hyphen_and_still_matches(self):
        os.environ.pop("SLSBPATCHER_LANG", None)
        i18n._system_language = lambda: "zh-CN"
        self.assertEqual(i18n.resolve_language(), "zh_CN")

    def test_an_explicit_regional_variant_beats_the_chinese_system_language(self):
        """--lang en_US on a Chinese Windows must pick English, not the system zh_CN."""
        os.environ.pop("SLSBPATCHER_LANG", None)
        i18n._system_language = lambda: "zh-CN"
        self.assertEqual(i18n.resolve_language("en_US"), "en")

    def test_an_uninstalled_language_falls_back_to_english(self):
        os.environ.pop("SLSBPATCHER_LANG", None)
        i18n._system_language = lambda: "fr-FR"
        self.assertEqual(i18n.resolve_language(), "en")

    def test_lang_is_split_out_of_the_window_arguments(self):
        """The window takes --lang before tkinter exists; the command line still sees it too."""
        self.assertEqual(i18n.split_language(["--lang", "zh_CN", "D:/Mods"]), ("zh_CN", ["D:/Mods"]))
        self.assertEqual(i18n.split_language(["--lang=zh_CN", "--gui"]), ("zh_CN", ["--gui"]))
        self.assertEqual(i18n.split_language(["--lang"]), (None, ["--lang"]))


class ExtractTests(unittest.TestCase):
    """The extractor only sees what is wrapped, which is what keeps data out of the .po."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "_i18n_script", Path(__file__).resolve().parent.parent / "scripts" / "i18n.py")
        self.script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.script)

    def tearDown(self):
        import shutil

        shutil.rmtree(self.root, ignore_errors=True)

    def entries_of(self, source: str) -> list:
        path = self.root / "sample.py"
        path.write_text(source, encoding="utf-8")
        problems = []
        found = self.script.collect(path, problems)
        self.assertEqual(problems, [])
        return found

    def test_both_shapes_are_collected(self):
        found = self.entries_of('_("one")\n_n("%(n)d tag", "%(n)d tags", n)\n')
        self.assertEqual([(e.msgid, e.msgid_plural) for e in found],
                         [("one", None), ("%(n)d tag", "%(n)d tags")])

    def test_unwrapped_strings_are_invisible(self):
        """Pack names, action-log verbs and tags are plain strings, so they never appear."""
        found = self.entries_of('OFFICIAL_TAGS = {"anal", "leadin"}\nOUTPUT_MOD = "slsbPatcher Output"\n'
                                'log.info("converting %s: %s", a, b)\n')
        self.assertEqual(found, [])

    def test_a_variable_argument_is_reported_not_guessed(self):
        path = self.root / "sample.py"
        path.write_text('_(some_variable)\n', encoding="utf-8")
        problems = []
        self.script.collect(path, problems)
        self.assertEqual(len(problems), 1)
        self.assertIn("string literal", problems[0])

    def test_the_wrong_number_of_arguments_is_reported(self):
        path = self.root / "sample.py"
        path.write_text('_n("one", n)\n', encoding="utf-8")
        problems = []
        self.script.collect(path, problems)
        self.assertEqual(len(problems), 1)

    def test_fmt_is_collected_and_its_plural_argument_is_left_to_n(self):
        """_fmt() would be invisible without its own rule: its message is still a literal."""
        found = self.entries_of('_fmt("%(n)d pack", n=2)\n_fmt(_n("%(n)d tag", "%(n)d tags", n), n=n)\n')
        self.assertEqual([(e.msgid, e.msgid_plural) for e in found],
                         [("%(n)d pack", None), ("%(n)d tag", "%(n)d tags")])

    def test_text_that_stays_english_in_reports_is_collected_too(self):
        found = self.entries_of('_lazy("not a folder: %(path)s", path=folder)\n'
                                'WHEN = {"AND_Bra": N_("covers the chest")}\n'
                                '_lazy_n("%(n)d file", "%(n)d files", count, n=count)\n'
                                'i18n.lazy("spelled out")\n')
        self.assertEqual(sorted((e.msgid, e.msgid_plural) for e in found),
                         [("%(n)d file", "%(n)d files"), ("covers the chest", None),
                          ("not a folder: %(path)s", None), ("spelled out", None)])

    def test_update_keeps_translations_and_sets_aside_what_left_the_source(self):
        """A .po follows the template; nothing a translator wrote is thrown away."""
        import shutil

        package = self.root / "pkg"
        (package / "language" / "xx").mkdir(parents=True)
        (package / "__init__.py").write_text('__version__ = "9.9"\n', encoding="utf-8")
        shutil.copy(self.script.PACKAGE / "i18n.py", package / "i18n.py")  # read_po parses with it
        (package / "sample.py").write_text('_("Kept")\n_("New")\n_n("%(n)d tag", "%(n)d tags", n)\n', encoding="utf-8")
        target = package / "language" / "xx" / "slsbpatcher.po"
        plural = "nplurals=3; plural=(n==1 ? 0 : n%10>=2 && n%10<=4 ? 1 : 2);"
        target.write_bytes(po('msgid ""', 'msgstr ""', '"Project-Id-Version: slsbPatcher 0.1' + BS + 'n"',
                              '"Language: xx' + BS + 'n"', '"Plural-Forms: ' + plural + BS + 'n"', "",
                              'msgid "Gone"', 'msgstr "weg"', "", 'msgid "Kept"', 'msgstr "behalten"'))
        saved = {name: getattr(self.script, name) for name in ("ROOT", "PACKAGE", "LANGUAGE", "POT", "FRAMEWORK_MSGIDS")}
        self.script.ROOT, self.script.PACKAGE, self.script.LANGUAGE = self.root, package, package / "language"
        self.script.POT, self.script.FRAMEWORK_MSGIDS = package / "language" / "slsbpatcher.pot", []
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                for _round in range(2):  # a second run changes nothing
                    self.assertEqual(self.script.cmd_update(None), 0)
            entries = self.script.read_po(target)
            count = self.script._plural_count(target)
        finally:
            for name, value in saved.items():
                setattr(self.script, name, value)
        text = target.read_text(encoding="utf-8")
        self.assertIn("1 of 3 translated, 2 to translate", out.getvalue())
        self.assertEqual({key[0]: entry["forms"].get(0, "") for key, entry in entries.items()},
                         {"Kept": "behalten", "New": "", "%(n)d tag": ""})
        self.assertEqual(count, 3)  # the header is the translator's
        self.assertEqual([text.count(line) for line in ('"Language: xx', "slsbPatcher 9.9", 'msgstr[2] ""')], [1, 1, 1])
        self.assertEqual([text.count(line) for line in ('#~ msgid "Gone"', '#~ msgstr "weg"')], [1, 1])

    def test_framework_msgids_are_in_the_template(self):
        """argparse's own wording is not in our source, so gather() has to add it by hand."""
        for text in ("usage: ", "options", "positional arguments", "show this help message and exit"):
            self.assertIn(text, self.script.FRAMEWORK_MSGIDS)

    def test_the_plural_count_comes_from_the_po_header(self):
        """Russian and Polish need three forms; the check must not assume two."""
        path = self.root / "three.po"
        path.write_bytes(po('msgid ""', 'msgstr ""',
                            '"Plural-Forms: nplurals=3; plural=(n==1 ? 0 : n%10>=2 && n%10<=4 ? 1 : 2);' + BS + 'n"'))
        self.assertEqual(self.script._plural_count(path), 3)

    def test_the_console_check_uses_each_languages_own_code_page(self):
        self.assertEqual(self.script._console_encoding("zh_CN"), "gbk")
        self.assertEqual(self.script._console_encoding("de"), "cp1252")
        self.assertEqual(self.script._console_encoding("pl"), "cp1250")
        self.assertIsNone(self.script._console_encoding("xx"))


class SourceIsCleanTests(unittest.TestCase):
    """Phase 0 gate: on untouched code nothing is extracted, so nothing can be mistranslated."""

    def test_extract_over_the_package_matches_the_checked_in_template(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "_i18n_script", Path(__file__).resolve().parent.parent / "scripts" / "i18n.py")
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        entries, problems = script.gather()
        self.assertEqual(problems, [])
        if not script.POT.is_file():
            self.skipTest("no template yet; run py scripts/i18n.py extract")
        on_disk = script.read_po(script.POT)
        self.assertEqual(set(on_disk), set(entries),
                         "the template is out of date; run py scripts/i18n.py extract")


if __name__ == "__main__":
    unittest.main()
