"""PyInstaller entry point for slsbPatcher.exe (the window, no console). Folders dropped on it fill the load order."""
import sys
from pathlib import Path

from slsbpatcher import i18n
from slsbpatcher.gui import launch

language, arguments = i18n.split_language(sys.argv[1:])
sys.exit(launch([Path(arg) for arg in arguments if Path(arg).is_dir()], language))
