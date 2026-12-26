"""Where slsbPatcher is installed, and the defaults that follow from it.

Installed as a mod in an MO2 instance (`<MO2>/mods/slsbPatcher/slsbPatcher.exe`), it reads that
instance's selected profile. Started from MO2, it writes its result into the mod MO2 sends the
executable's files to ("Create files in mod instead of overwrite"), or into overwrite, by real
path. Started outside MO2, it writes the mod `<MO2>/mods/slsbPatcher Output`. Anywhere else
nothing is chosen for you.
"""
from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path

from . import gamedata, i18n

_ = i18n._
_fmt = i18n._fmt

OUTPUT_MOD = "slsbPatcher Output"
SETTINGS = "slsbPatcher.settings.json"


@lru_cache(maxsize=1)
def tool_folder() -> Path | None:
    """The folder of slsbPatcher.exe; SLSBPATCHER_HOME stands in for it when run from source.

    Started from MO2, the exe sees itself in the game's Data folder, where anything written
    beside it would land in MO2's overwrite; its real folder is the mod that holds it.
    """
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        if gamedata.under_mo2_vfs():
            real = gamedata.real_mod_folder(exe, Path.cwd())
            if real:
                return real
        return exe.parent
    home = os.environ.get("SLSBPATCHER_HOME")
    return Path(home).resolve() if home else None


@lru_cache(maxsize=1)
def mo2() -> gamedata.Mo2Instance | None:
    folder = tool_folder()
    return gamedata.mo2_instance_of(folder) if folder else None


def default_inputs() -> list[Path]:
    """The MO2 instance itself: it is read with whatever profile MO2 has selected."""
    instance = mo2()
    return [instance.folder] if instance else []


def mo2_output() -> Path | None:
    """Started from MO2: the real folder MO2 sends this executable's files to (its output mod, or
    overwrite). Never the game's Data folder: a file written there that some mod already has
    changes that mod's own copy."""
    instance = mo2()
    folder = tool_folder()
    if not (instance and folder and gamedata.under_mo2_vfs()):
        return None
    return gamedata.mo2_output_folder(instance, folder / Path(sys.executable).name)


def default_out() -> Path:
    started = mo2_output()
    if started:
        return started
    instance = mo2()
    if instance:
        return instance.mods / OUTPUT_MOD
    return (tool_folder() or Path.cwd()) / OUTPUT_MOD


def settings_path() -> Path:
    """Beside the exe when installed (one settings file per install), else in %APPDATA%."""
    folder = tool_folder()
    if folder and os.access(folder, os.W_OK):
        return folder / SETTINGS
    return Path(os.environ.get("APPDATA") or Path.home()) / "slsbPatcher" / "settings.json"


def describe() -> str:
    """One line for the window: where it runs and where the result goes."""
    instance = mo2()
    if not instance:
        return ""
    vfs = _(" (started from MO2)") if gamedata.under_mo2_vfs() else ""
    head = _fmt("Installed in the MO2 instance %(folder)s%(vfs)s: it reads the selected profile (%(profile)s)",
                folder=instance.folder, vfs=vfs, profile=instance.selected_profile())
    started = mo2_output()
    if started:
        where = _("overwrite") if started == instance.overwrite else _fmt("the mod \"%(name)s\"", name=started.name)
        return _fmt("%(head)s and writes into %(where)s, where MO2 sends this executable's files (MO2: Executables, "
                    "\"Create files in mod instead of overwrite\"). After a run, close slsbPatcher.",
                    head=head, where=where)
    return _fmt("%(head)s and writes the mod \"%(mod)s\". After a run, close slsbPatcher; MO2 then lists that mod. "
                "Enable it and keep it at the bottom.", head=head, mod=OUTPUT_MOD)
