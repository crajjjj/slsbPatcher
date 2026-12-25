"""Command line for slsbPatcher; the work itself is in engine.py."""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from . import __version__, armor, engine, install, kid, runlog, scenebuilder


def _withheld(text: str) -> list[str]:
    """One keyword, or all of a mod."""
    families = dict(zip(("and", "sla", "tng", "sos", "caekd", "orf"), armor.FAMILIES))
    names = [name for family, keywords in armor.MEASURED.items() for name, _ in keywords
             if text.lower() == name.lower() or families.get(text.lower()) == family]
    if not names:
        raise argparse.ArgumentTypeError(f"{text!r} is not a keyword that is given out by measuring")
    return names


def _by_hand(text: str) -> tuple[str, list[str]]:
    """0x800~Plugin.esp=KEYWORD,KEYWORD; a plugin's name may hold a = itself."""
    item, _, keywords = text.rpartition("=")
    names = [name.strip() for name in keywords.split(",") if name.strip()]
    key = kid.form_key(item)
    if not key or not names:
        raise argparse.ArgumentTypeError(f"{text!r} is not written like 0x800~Plugin.esp=KEYWORD")
    return f"0x{key[0]:x}~{key[1]}", names


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="slsbpatcher",
        description="Patch existing SexLab P+ scene registries with SLATE action logs, and convert SLAL packs "
                    "that have no SLSB conversion yet; or, with --armor, give outfits that show skin the keywords "
                    "that Advanced Nudity Detection, SexLab Aroused, The New Gentleman, Schlongs of Skyrim, Clothing "
                    "and Armor Exposure (CAEKD) and Outfit Recognition Framework go by. Without arguments it opens "
                    "its window.")
    parser.add_argument("inputs", nargs="*", type=Path, metavar="INPUT",
                        help="an MO2 profile or instance folder, a Data folder, or a folder of extracted packs. "
                             "Several are layered, the last one winning. Installed as a mod in MO2, the default "
                             "is that MO2 with its selected profile.")
    parser.add_argument("-o", "--out", type=Path,
                        help="output folder, installed as a mod (default: the mod \"slsbPatcher Output\" when installed "
                             "in MO2, else \"slsbPatcher Output\" in the current folder)")
    parser.add_argument("--zip", action="store_true", help="also pack the output folder into a .zip beside it")
    parser.add_argument("-n", "--dry-run", action="store_true", help="report what would change, write nothing")
    parser.add_argument("-s", "--summary", action="store_true", help="print only the summary, not the details")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--version", action="version", version=f"slsbPatcher {__version__}")

    group = parser.add_argument_group("armor keywords")
    group.add_argument("--armor", action="store_true",
                       help="write armor keywords instead: measure how much skin each female outfit covers and give the "
                            "ones that show skin the keywords they miss, in one KID file")
    group.add_argument("--without", type=_withheld, action="append", default=[], metavar="KEYWORD",
                       help="do not give out this keyword, or any of AND, SLA, TNG, SOS, CAEKD or ORF; repeatable. Without this "
                            "option all are given out: " + ", ".join(name for names in armor.MEASURED.values() for name, _ in names))
    group.add_argument("--give", type=_by_hand, action="append", default=[], metavar="ID=KEYWORD",
                       help="give this item a keyword whatever was measured; several with commas "
                            "(0x800~Plugin.esp=EroticArmor,SLA_ThongT); repeatable")
    group.add_argument("--withhold", type=_by_hand, action="append", default=[], metavar="ID=KEYWORD",
                       help="do not give this item a keyword it would get; written like --give; repeatable")
    group.add_argument("--skip-armor", action="append", default=[], metavar="ID",
                       help="leave this item alone, named as the report does (0x800~Plugin.esp); repeatable")
    group.add_argument("--skip-plugin", action="append", default=[], metavar="NAME",
                       help="leave every item of this plugin alone; repeatable")

    scenes = parser.add_argument_group("scenes")
    scenes.add_argument("-l", "--logs", type=Path, action="append", default=[], metavar="PATH",
                        help="extra SLATE action log file or folder (e.g. Hentairim tag logs); repeatable. "
                             "Logs installed under SKSE/Plugins/SLATE are always read.")
    scenes.add_argument("--no-installed-logs", action="store_true", help="ignore action logs found in the inputs")
    scenes.add_argument("--skip-log", action="append", default=[], metavar="NAME",
                        help="ignore the action log with this file name (e.g. \"SLATE_ActionLog - OsmelMC.json\"); "
                             "repeatable")
    scenes.add_argument("--official-tags", action="store_true",
                        help="when patching, also apply lines naming one of P+'s 55 official tags (skipped by default, "
                             "as SLATE NG does: P+ reads those per stage)")
    scenes.add_argument("--no-convert", action="store_true", help="only patch existing registries")
    scenes.add_argument("--no-patch", action="store_true", help="only convert SLAL packs that have no registry")
    scenes.add_argument("--keep-offsets", action="store_true",
                        help="when patching, leave every registry's offsets and furniture as they are. By default a "
                             "scene that still holds its SLAL pack's own offsets (an older 1:1 conversion) is placed "
                             "the way legacy SexLab placed it")
    scenes.add_argument("--skip-pack", action="append", default=[], metavar="NAME",
                        help="leave this SLAL json (file name or stem) alone: not converted, and the registry made "
                             "from it not patched; repeatable")
    scenes.add_argument("--skip-registry", action="append", default=[], metavar="NAME",
                        help="leave this registry (.slr file name or path) alone; repeatable")
    scenes.add_argument("--skip-anim", action="append", default=[], metavar="NAME",
                        help="leave this animation (its SLAL name; * matches any text) out of conversions: no scene, "
                             "no FNIS entry, no behavior. Repeatable")
    scenes.add_argument("--reconvert", action="append", default=[], metavar="NAME",
                        help="convert this SLAL json (file name or stem), pack or mod name even though a registry "
                             "covers it, reusing that registry's hash and ids; the new registry replaces it. Repeatable.")
    scenes.add_argument("-u", "--update", type=Path, action="append", default=[], metavar="DIR",
                        help="folder of *.slsb.json from an earlier conversion, to keep its pack hash and scene ids")
    scenes.add_argument("--author", help="pack author written into new conversions")
    scenes.add_argument("--scene-builder", metavar="EXE", help="path to scene_builder_cli.exe")
    args = parser.parse_args(argv)
    unused = scenes if args.armor else group
    for action in unused._group_actions:
        if action.dest != "armor" and getattr(args, action.dest) != action.default:
            parser.error(f"{action.option_strings[-1]} does nothing {'with' if args.armor else 'without'} --armor")
    return args


def main(argv=None, explorer: bool = False) -> int:
    args = _parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(message)s")
    runlog.start("command line")
    args.inputs = args.inputs or install.default_inputs()
    if not args.inputs:
        print("Name your load order: an MO2 profile folder, a Data folder or a folder of SLAL packs (see --help).")
        return 2
    # Started from Explorer, the working folder is wherever Windows put it.
    if args.out:
        out = args.out
    elif install.mo2() or explorer:
        out = install.default_out()
    else:
        out = Path.cwd() / install.OUTPUT_MOD
    refusal = None if args.dry_run else engine.out_refusal(out)
    if refusal:
        print(refusal)
        return 2
    if args.armor:
        return _armor(args, out)
    options = engine.Options(
        inputs=args.inputs, out=out, logs=args.logs, installed_logs=not args.no_installed_logs,
        skip_logs=args.skip_log, official_tags=args.official_tags, patch=not args.no_patch,
        placement=not args.keep_offsets,
        convert=not args.no_convert, reconvert=args.reconvert, update=args.update, author=args.author,
        scene_builder=args.scene_builder, zip=args.zip, dry_run=args.dry_run,
        skip_packs=args.skip_pack, skip_registries=args.skip_registry, skip_animations=args.skip_anim)
    try:
        outcome = engine.execute(options)
    except scenebuilder.SceneBuilderError as error:
        runlog.write([str(error)])
        print(error)
        return 2
    runlog.write(outcome.report)
    print("\n".join(outcome.summary if args.summary else outcome.report))
    return outcome.code


def _armor(args, out: Path) -> int:
    by_hand: dict[str, dict[str, bool]] = {}
    for picked, on in ((args.give, True), (args.withhold, False)):
        for item, names in picked:
            by_hand.setdefault(item, {}).update(dict.fromkeys(names, on))
    options = armor.Options(
        inputs=args.inputs, out=out, withheld=[name for names in args.without for name in names], by_hand=by_hand,
        skip_outfits=[name.lower() for name in args.skip_armor],
        skip_plugins=[name.lower() for name in args.skip_plugin], zip=args.zip, dry_run=args.dry_run)
    outcome = armor.execute(options)
    runlog.write(outcome.report)
    print("\n".join(outcome.summary if args.summary else outcome.report))
    matched = {outfit.key for outfit in outcome.left_alone} | {outfit.armor.key[1] for outfit in outcome.left_alone}
    for name in args.skip_armor + args.skip_plugin:
        if name.lower() not in matched:
            print(f"Nothing to leave alone for {name}: no item of that name would get keywords.")
    return outcome.code


if __name__ == "__main__":
    sys.exit(main())
