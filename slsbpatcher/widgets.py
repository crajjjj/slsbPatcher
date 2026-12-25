"""What both pages of the window use."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

CHECKED, UNCHECKED, MIXED = "☑", "☐", "▣"


def count(number: int, one: str, many: str = "") -> str:
    return f"{number} {one if number == 1 else (many or one + 's')}"


def open_folder(path: Path) -> None:
    if path.is_file():
        subprocess.Popen(["explorer", "/select,", str(path)])
    elif path.is_dir() and hasattr(os, "startfile"):
        os.startfile(path)
