"""Locates and runs SexLab Scene Builder's headless CLI (scene_builder_cli, Scene Builder 3)."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import i18n

_lazy = i18n.lazy  # an error's words stay English in reports and the log

EXE = "scene_builder_cli.exe" if os.name == "nt" else "scene_builder_cli"

log = logging.getLogger("slsbpatcher")


class SceneBuilderError(RuntimeError):
    pass


def _base() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def find(explicit: str | None = None) -> Path:
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    if os.environ.get("SLSB_CLI"):
        candidates.append(Path(os.environ["SLSB_CLI"]))
    base = _base()
    candidates += [
        base / "bin" / EXE,
        base / EXE,
        base / "lib" / "SexLab-Scene-Builder" / "target" / "release" / EXE,
    ]
    on_path = shutil.which("scene_builder_cli")
    if on_path:
        candidates.append(Path(on_path))
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise SceneBuilderError(
        _lazy("%(exe)s not found. Put it in %(folder)s, pass --scene-builder, or set SLSB_CLI.",
              exe=EXE, folder=base / "bin"))


SHARED = "SLSB Conversions"  # the folder `convert --unified` writes every pack into
SOURCE = Path("SKSE", "SexLab", "Registry", "Source")


def _convert(exe: Path, source: Path, scratch: Path, *options: str) -> Path:
    """Run `convert` into an empty `scratch` folder and return the pack folder it wrote."""
    shutil.rmtree(scratch, ignore_errors=True)
    run(exe, "convert", source, "--out", scratch, "--unified", *options)
    return scratch / SHARED


def import_slal(exe: Path, slal_json: Path, target: Path, scratch: Path, slate_dir: Path | None = None) -> None:
    """Scene Builder's project for one SLAL json, written to `target`.

    The import makes every decision: tags (with the SLATE action logs in `slate_dir`),
    position flags, furniture, offsets, timers, events. `convert` writes a whole pack and
    names the project after the pack's animation folder, so it goes through `scratch` one
    json at a time.
    """
    options = ["--project-json"] + (["--slate-dir", str(slate_dir)] if slate_dir else [])
    root = _convert(exe, slal_json, scratch, *options)
    projects = list((root / SOURCE).glob("*.slsb.json"))
    if len(projects) != 1:
        raise SceneBuilderError(f"scene_builder_cli convert wrote {len(projects)} projects for {slal_json.name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(projects[0], target)
    shutil.rmtree(scratch, ignore_errors=True)


def build(exe: Path, project: Path, out: Path, scratch: Path) -> None:
    """Build an .slsb.json project into `out`: its .slr, FNIS lists and behaviors."""
    root = _convert(exe, project, scratch)
    shutil.copytree(root, out, dirs_exist_ok=True)
    shutil.rmtree(scratch, ignore_errors=True)


def run(exe: Path, *args: str | Path) -> str:
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0  # no console flashing up over the window
    # Logged before and after, so a log that stops mid-conversion shows which call never returned.
    log.debug("scene_builder_cli %s", " ".join(map(str, args)))
    result = subprocess.run([str(exe), *map(str, args)], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", creationflags=flags)
    output = (result.stdout + result.stderr).strip()
    log.debug("scene_builder_cli %s: exit code %d", args[0], result.returncode)
    if result.returncode != 0:
        raise SceneBuilderError(_lazy("scene_builder_cli %(command)s failed: %(output)s",
                                      command=args[0], output=output))
    return output
