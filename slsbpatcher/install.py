"""Where slsbPatcher is installed, and the defaults that follow from it.

Installed as a mod in an MO2 instance (`<MO2>/mods/slsbPatcher/slsbPatcher.exe`), it reads that
instance's selected profile. Started from MO2, it writes its result into the game's Data folder,
so MO2 puts it where every tool's files go: overwrite, or the mod the executable is set to create
files in. Started outside MO2, it writes the mod `<MO2>/mods/slsbPatcher Output`. Anywhere else
nothing is chosen for you.
"""
from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path

from . import gamedata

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


def mo2_data() -> Path | None:
    """The game's Data folder as MO2 shows it, when MO2 started this program."""
    instance = mo2()
    if not (instance and instance.game and instance.game.is_dir() and gamedata.under_mo2_vfs()):
        return None
    return next((p for p in instance.game.iterdir() if p.is_dir() and p.name.lower() == "data"), None)


def default_out() -> Path:
    data = mo2_data()
    if data:
        return data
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
    head = f"Installed in the MO2 instance {instance.folder}: it reads the selected profile ({instance.selected_profile()})"
    if mo2_data():
        return (f"{head} and, started from MO2, writes into the game's Data folder. MO2 puts the result in overwrite, "
                f"or in the mod this executable is set to create files in (MO2: Executables, \"Create files in mod "
                f"instead of overwrite\"). After a run, close slsbPatcher.")
    return (f"{head} and writes the mod \"{OUTPUT_MOD}\". After a run, close slsbPatcher; MO2 then lists that mod. "
            f"Enable it and keep it at the bottom.")
