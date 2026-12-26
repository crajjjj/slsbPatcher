"""Translations: one .po per language, read at run time, with no build step.

A translation lives in language/<lang>/slsbpatcher.po and is parsed by this
module; there is no .mo, so the file a translator edits is the file the program reads.

Three places are searched, later ones overriding single entries of earlier ones (so a user
can correct one line without restating the rest):

1. language/ inside the package (or in PyInstaller's _MEIPASS): the shipped text;
2. <folder of the exe>/language/: for a user who wants to change a few lines;
3. %APPDATA%/slsbPatcher/language/: the same.

With no file for the chosen language every call returns its English argument unchanged, so
the program behaves exactly as it did before translations existed.

Reports, slsbPatcher.log and the text of an error stay English in every language: they are
what a user sends along with a bug report. Text that goes into one of those and is also shown
in the window is made with lazy() or marked with N_(): as a str it is English, and shown()
gives the translation where the window puts it on screen.
"""
from __future__ import annotations

import gettext
import logging
import os
import re
import sys
from pathlib import Path

DOMAIN = "slsbpatcher"
DEFAULT = "en"

_catalog: dict[str, object] = {}
_plural = None  # compiled from the header's Plural-Forms, or None
_lang = DEFAULT

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}
_FIELD = re.compile(r'(msgid_plural|msgid|msgstr(?:\[(\d+)\])?)\s+"(.*)"$')
_PART = re.compile(r'"(.*)"$')


def _unescape(text: str) -> str:
    """Undo the four escapes a .po string uses; anything else is kept as written."""
    out, index = [], 0
    while len(text) > index:
        char = text[index]
        if char == "\\" and len(text) > index + 1:
            out.append(_ESCAPES.get(text[index + 1], text[index + 1]))
            index += 2
        else:
            out.append(char)
            index += 1
    return "".join(out)


def _records(text: str):
    """Yield (msgid, msgid_plural, {form: text}, fuzzy) for each entry in a .po file.

    A field may continue over several lines: the field line is followed by any number of
    quoted lines whose contents are joined without a separator. Comments belong to the entry
    that follows them, which is why they are only consumed once an entry exists.
    """
    entry, fuzzy, target = None, False, None

    def take():
        nonlocal entry, fuzzy, target
        if entry is None:
            return None
        done = (entry["msgid"], entry["plural"], entry["forms"], fuzzy)
        entry, fuzzy, target = None, False, None
        return done

    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#"):
            done = take()
            if done:
                yield done
            # Only a flag line marks the entry: "#| msgid" lines follow "#, fuzzy" in a
            # retranslated entry, and used to wipe the mark again, letting stale text through.
            if line.startswith("#,") and "fuzzy" in (flag.strip() for flag in line[1:].split(",")):
                fuzzy = True
            continue
        if not line:
            done = take()
            if done:
                yield done
            continue
        part = _PART.match(line)
        if part is not None and target is not None:
            value = _unescape(part.group(1))
            kind, slot = target
            if kind == "msgid":
                entry["msgid"] += value
            elif kind == "plural":
                entry["plural"] += value
            else:
                entry["forms"][slot] = entry["forms"].get(slot, "") + value
            continue
        found = _FIELD.match(line)
        if not found:
            continue  # a line this parser does not know is skipped, never fatal
        field, index, value = found.group(1), found.group(2), _unescape(found.group(3))
        if field == "msgid":
            done = take()
            if done:
                yield done
            entry = {"msgid": value, "plural": None, "forms": {}}
            target = ("msgid", None)
        elif entry is None:
            continue  # a msgstr before its msgid: an entry cannot be built from it
        elif field == "msgid_plural":
            entry["plural"] = value
            target = ("plural", None)
        else:
            slot = int(index) if index else 0
            entry["forms"][slot] = value
            target = ("msgstr", slot)
    done = take()
    if done:
        yield done


def _merge(data: bytes) -> None:
    """Add one .po file to the catalog, an entry at a time (a later file wins per entry)."""
    global _plural
    text = None
    for encoding in ("utf-8-sig", "gbk", "latin-1"):  # utf-8-sig also eats a BOM
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return
    for msgid, plural_msgid, forms, fuzzy in _records(text):
        if fuzzy:
            continue  # marked as "the source changed, this text is stale"
        if not msgid:  # the header: only Plural-Forms is of use here
            found = re.search(r"plural\s*=\s*([^;]+)", forms.get(0) or "")
            if found:
                try:
                    _plural = gettext.c2py(found.group(1).strip())
                except (ValueError, SyntaxError):
                    _plural = None
            continue
        if plural_msgid is None:
            _catalog[msgid] = forms.get(0) or ""
        else:
            _catalog[msgid] = (tuple(forms[i] for i in sorted(forms)),)


def _localedirs() -> list[Path]:
    """The three places a .po can live, the ones that override last (see the module doc)."""
    from . import install

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:  # --add-data may put the folder at "language" or under the package name
        builtin = [Path(meipass) / "language", Path(meipass) / "slsbpatcher" / "language"]
    else:
        builtin = [Path(__file__).resolve().parent / "language"]
    here = install.tool_folder()
    # %APPDATA% is a place of its own: not only when the exe's folder is read-only.
    appdata = Path(os.environ.get("APPDATA") or Path.home()) / "slsbPatcher" / "language"
    candidates = [*builtin, (here / "language") if here else None, appdata]
    seen, kept = set(), []
    for path in candidates:
        if path is None:
            continue
        key = str(path).lower()
        if key not in seen:
            seen.add(key)
            kept.append(path)
    return kept


def _po_path(folder: Path, lang: str) -> Path:
    return folder / lang / (DOMAIN + ".po")


def normalize(lang: str | None) -> str:
    """zh-CN, zh-cn and zh_CN all become zh_CN; an empty value stays empty."""
    return (lang or "").strip().replace("-", "_")


def split_language(args: list[str]) -> tuple[str | None, list[str]]:
    """Take --lang CODE / --lang=CODE out of an entry point's arguments.

    The window needs the language before tkinter exists, while the command line's own
    parser still has to see the option itself. A missing value is left for argparse to
    report, so the window simply keeps its default in that case.
    """
    language, rest = None, []
    index = 0
    while index < len(args):
        argument = args[index]
        if argument == "--lang":
            if index + 1 == len(args):
                rest.append(argument)
                break
            language = args[index + 1]
            index += 1
        elif argument.startswith("--lang="):
            language = argument[len("--lang="):]
        else:
            rest.append(argument)
        index += 1
    return language, rest


def _system_language() -> str:
    """The language Windows is in, e.g. zh-CN, or "" when that cannot be asked."""
    if os.name != "nt":
        return ""
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        # GetUserDefaultLocaleName is the regional format ("English (United States)"),
        # which is not the language the interface is in. The UI language is a LANGID.
        language = kernel32.GetUserDefaultUILanguage()
        buffer = ctypes.create_unicode_buffer(85)  # LOCALE_NAME_MAX_LENGTH
        if kernel32.GetLocaleInfoW(language, 0x5C, buffer, len(buffer)):  # LOCALE_SNAME
            return buffer.value
    except (AttributeError, OSError):
        pass
    return ""


def available() -> list[str]:
    """Every language a .po is installed for, plus English, sorted."""
    found = {DEFAULT}
    for folder in _localedirs():
        try:
            children = list(folder.iterdir())
        except OSError:
            continue
        for child in children:
            if _po_path(folder, child.name).is_file():
                found.add(child.name)
    return sorted(found)


def _settings_language() -> str:
    """The language chosen in the window's Options, without building the window."""
    try:
        import json

        from . import install

        data = json.loads(Path(install.settings_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError, ImportError):
        return ""
    value = data.get("language") if isinstance(data, dict) else None
    return value if isinstance(value, str) else ""


def resolve_language(explicit: str | None = None) -> str:
    """Pick the language: --lang, SLSBPATCHER_LANG, the setting, Windows, then English."""
    codes = {code.lower(): code for code in available()}
    wanted = [normalize(explicit), normalize(os.environ.get("SLSBPATCHER_LANG")),
              normalize(_settings_language()), normalize(_system_language())]
    for candidate in wanted:
        if not candidate:
            continue
        if candidate.lower() in codes:  # zh_CN as installed
            return codes[candidate.lower()]
        # Windows says zh-CN where the folder is zh_CN. Tried per candidate, before the
        # next one: --lang en_US must win over a Chinese Windows, not be read as zh_CN.
        if candidate.split("_")[0].lower() in codes:
            return codes[candidate.split("_")[0].lower()]
    return DEFAULT


def install_locale(lang: str | None = None) -> str:
    """Load the translations of one language; anything unreadable means English."""
    global _catalog, _plural, _lang
    chosen = normalize(lang) or DEFAULT
    _catalog, _plural, _lang = {}, None, chosen
    for folder in _localedirs():
        path = _po_path(folder, chosen)
        if not path.is_file():
            continue
        try:
            with path.open("rb") as handle:
                _merge(handle.read())
        except OSError as error:  # a broken file must never stop the program
            logging.getLogger(__name__).warning("unreadable translation %s: %s", path, error)
    _hook_argparse()
    return chosen


def _hook_argparse() -> None:
    """Let argparse translate its own wording (usage:, options:, show this help...)."""
    try:
        import argparse
    except ImportError:
        return
    argparse._ = _  # the documented way to localize argparse
    argparse.ngettext = _n


def current() -> str:
    return _lang


def _(message: str) -> str:
    """The translation of one whole sentence, or the sentence itself."""
    entry = _catalog.get(message)
    if entry is None:
        return message
    if isinstance(entry, str):
        return entry or message
    forms = entry[0]
    return (forms[0] or message) if forms else message


def _n(singular: str, plural: str, n: int) -> str:
    """The translation of one of two English forms, chosen by n in this language."""
    entry = _catalog.get(singular)
    if entry is None:
        return singular if n == 1 else plural
    if isinstance(entry, str):
        return entry or (singular if n == 1 else plural)
    forms = entry[0]
    index = _plural(n) if _plural else (0 if n == 1 else 1)
    if forms:
        picked = forms[index] if index < len(forms) else forms[-1]
        return picked or (singular if n == 1 else plural)
    return singular if n == 1 else plural


def _fmt(message: str, **values) -> str:
    """Translate and fill in %(name)s placeholders, falling back rather than raising.

    A value that is a Text, or an error raised with one, goes in translated as well.
    """
    return _filled(_(message), message, {name: _for_window(value) for name, value in values.items()})


def _filled(translated: str, message: str, values: dict) -> str:
    try:
        return translated % values
    except (KeyError, ValueError, TypeError) as error:
        logging.getLogger(__name__).warning("bad translation for %r: %s", message, error)
    return _english(message, values)


def _english(message: str, values: dict) -> str:
    try:
        return message % values
    except (KeyError, ValueError, TypeError):  # the English text itself may hold a stray % (100% done)
        return message


class Text(str):
    """An English sentence that can also be said in the language in use.

    As a str it is the English sentence, filled in: a report line, a log line, an f-string or
    an exception made from it reads the same in every language. shown() says it in the
    language the window is in.
    """

    def __new__(cls, message: str, values: dict | None = None, many: tuple[str, int] | None = None):
        # An error is kept as its words: the object would hold its traceback, and with it the
        # frames of a whole scan, for as long as the line is listed.
        values = {name: _words(value) for name, value in (values or {}).items()}
        english = many[0] if many and many[1] != 1 else message
        self = super().__new__(cls, _english(english, values))
        self.message, self.values, self.many = message, values, many
        return self

    def shown(self) -> str:
        translated = _n(self.message, *self.many) if self.many else _(self.message)
        return _filled(translated, self.message, {name: _for_window(value) for name, value in self.values.items()})


def _words(value):
    """An error as the Text it was raised with, or as its message; anything else as it is."""
    if isinstance(value, BaseException):
        first = value.args[0] if value.args else None
        return first if isinstance(first, Text) else str(value)
    return value


def _for_window(value):
    value = _words(value)
    return value.shown() if isinstance(value, Text) else value


def lazy(message: str, /, **values) -> Text:
    """_fmt() for a sentence that also goes into a report, the log or an error: see Text."""
    return Text(message, values)


def lazy_n(singular: str, plural: str, n: int, /, **values) -> Text:
    """lazy() for a sentence with two English forms, chosen by n (a placeholder may be named n too)."""
    return Text(singular, values, (plural, n))


def N_(message: str) -> str:
    """Marks a sentence in a table for the translators and leaves it English.

    The table stays what reports and code read; the window shows an entry with shown().
    """
    return message


def shown(value) -> str:
    """A value as the window shows it.

    A Text, or an error raised with one, in the language in use. A plain string is looked up
    whole, which is how a table entry marked with N_() is translated. Anything else is str().
    """
    value = _words(value)
    if isinstance(value, Text):
        return value.shown()
    return _(value) if isinstance(value, str) else str(value)


def harden_console() -> None:
    """Never die over a character the console cannot encode: show ? instead."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="replace")
            except (OSError, ValueError):
                pass
