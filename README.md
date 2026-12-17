# slsbPatcher

Keeps your SexLab P+ scene registries in step with your SLAL animation packs and your
SLATE action logs.

SexLab P+ does not read SLAL packs or SLATE action logs. It reads scene registries
(`.slr` files) built by SexLab Scene Builder. slsbPatcher looks at your whole load order and,
for every SLAL pack:

* **the pack already has a conversion** (an automated SLSB conversion, or a registry the pack's
  author made): that registry is **patched** with your action logs. Scenes, the stage graph and
  scene and stage ids stay exactly as the registry's author made them, so saves keep their scene
  settings. Offsets stay too, except in scenes an older converter copied 1:1 from the SLAL pack:
  those are placed the way legacy SexLab placed them (see [Placement](#placement)).
* **the pack has no conversion yet**: it is **converted** by SexLab Scene Builder's own SLAL
  import, with your action logs; it writes the registry, the FNIS list and the behavior files.

Everything goes into one output folder, a mod of its own (installed in MO2, slsbPatcher makes it
for you). Your packs and your other mods are never changed.

## What you need

* SexLab P+ 2.17 or newer.
* Windows. The release zip holds `slsbPatcher.exe` (the window), `slsbPatcher-cli.exe` (the
  command line) and `scene_builder_cli.exe`; nothing else is needed (no FNIS for Modders, no
  hkxconv, no base game copy, no Python).
* Pandora or Nemesis, run after any slsbPatcher run that converted a pack.

## Install

Download `slsbPatcher-<version>.zip` from the
[Releases page](https://github.com/crajjjj/slsbPatcher/releases). It holds three programs and
their licenses, no game files:

| File | |
|---|---|
| `slsbPatcher.exe` | the window |
| `slsbPatcher-cli.exe` | the same work from a command prompt |
| `scene_builder_cli.exe` | SexLab Scene Builder, used for conversions; keep it beside the other two |

### With Mod Organizer 2 (recommended)

Set it up like Pandora: a mod that holds the program, an executable entry that runs it, and an
empty mod that receives what it writes.

1. **Install the zip as a mod.** In MO2, *Install a new mod from an archive* (the disc icon,
   or drag the zip onto the left pane), and name it `slsbPatcher`. MO2 will say the archive
   does not look like a mod, because it has no game data: choose to install it anyway.
2. **Enable the mod.** Tick `slsbPatcher` in the left pane. MO2 only runs a program that sits
   inside a mod when that mod is enabled. Its position in the list does not matter.
3. **Make the output mod.** Right-click the left pane, *Create empty mod*, name it
   `slsbPatcher Output`, tick it and drag it to the bottom of the left pane (the highest
   priority), so its registries win over the originals.
4. **Add the executable.** Open *Tools > Executables* (the gear icon, or Ctrl+E), press the
   `+` and choose *Add from file*, then pick `<your MO2>\mods\slsbPatcher\slsbPatcher.exe`.
   The fields:
   * *Title*: `slsbPatcher`
   * *Binary*: the path you just picked
   * *Start in* and *Arguments*: leave empty
   * *Create files in mod instead of overwrite*: **on**, and pick `slsbPatcher Output`.

   Press *OK*. `slsbPatcher` now appears in the executables drop-down next to *Run*.
5. **Run it.** Pick `slsbPatcher` in the drop-down and press *Run*. The window opens, finds the
   MO2 it is installed in, reads the profile MO2 has selected, and previews at once. Look at
   the report, untick what you want left alone, press the big **Run** button, then **close
   slsbPatcher**. It reads step 4's setting and writes into `slsbPatcher Output` itself (into
   `overwrite` without the setting). It never writes through the game's Data folder: under MO2,
   writing a file there that a mod already has would change that mod's own copy. If the report
   says packs were converted, run Pandora (or Nemesis) afterwards.

**Keep your conversion mods and SLAL packs enabled.** The output holds only the files that
changed (the patched registries, new conversions) and lays them over the originals; with the
originals disabled, SexLab P+ has almost no scenes left and nothing starts.

From then on it is step 5. slsbPatcher always reads your original files, never its own earlier
output (the mod holding its `slsbPatcher\manifest.json`), so you can re-run after every new
action log or pack. On a re-run it replaces its files and deletes the ones the earlier run wrote
and this one does not, only from the mod holding that earlier output. Keep the SLAL packs
installed: conversions use their animation files.

To **update slsbPatcher**, install the new zip over the `slsbPatcher` mod and choose *Merge*. The
executable entry keeps working, and your ticks, the animations you left out and the log stay
(`slsbPatcher.settings.json` and `slsbPatcher.log` live in the `slsbPatcher` mod folder; *Replace*
would delete them). To **undo** everything slsbPatcher did, untick `slsbPatcher Output`. To
**remove** it, delete the two mods and the executable entry.

**Save your settings before you update your modlist.** If slsbPatcher came with a modlist (one
installed with Wabbajack, for example), updating that list reinstalls its mods and resets the
`slsbPatcher` mod folder: your settings are gone, the ticks and the animations you left out
among them. Copy `slsbPatcher.settings.json` out of `<your MO2>\mods\slsbPatcher` before the
update and put it back afterwards.

Started outside MO2 (the exe double-clicked in its mod folder), it writes the mod
`slsbPatcher Output` itself, replacing it whole.

If you prefer the command line, add `slsbPatcher-cli.exe` as an executable the same way.
Started with no arguments it does a full run on the selected profile and waits for Enter
before its window closes.

### With Vortex, or without a mod manager

Extract the zip anywhere outside the game folder, for example `D:\Tools\slsbPatcher`, and start
`slsbPatcher.exe`. It asks for a load order under *Menu > Options*: add your mod manager's
staging folder of extracted packs, or the game's `Data` folder, or just drop such a folder onto
`slsbPatcher.exe`. After **Run**, install the output folder (`slsbPatcher Output`, next to the
exe unless you chose another place) as a mod: zip it and install it with Vortex, giving it a
*load after* rule over your animation packs, or copy its contents into `Data`. Run Pandora
afterwards if packs were converted. Run slsbPatcher again whenever a log or a pack changes,
and replace the installed output with the new one.

## The window

It is laid out like Pandora. On the left, everything the run can touch, each row with a tick
box; on the right, the report; at the bottom, one big **Run** button.

* **SLAL packs and registries**: every SLAL json in the load order (and every registry that no
  installed SLAL json is the source of, such as a hand-made or carried-over conversion), with
  its mod, its number of animations, and what the run does with it: *patched*, *up to date*,
  *no registry: converted*, *left alone*. Untick a row to leave that pack alone: it is not
  converted, and the registry made from it is not patched. Right-click a pack for
  **Re-convert** and **Choose animations** (see below); double-clicking a pack opens its
  animations too.
* **SLATE action logs**: the logs installed in the load order, with how many `AddTag` and
  `RemoveTag` lines they hold and what they change. Untick a log to leave it out. Add other
  logs (Hentairim tag logs, for example) under *Menu > Options*.
* The tick box in a column header ticks or unticks every row shown; the search box at the top
  filters both lists.
* **Report** shows the summary and then the details of what a run would do, refreshed after
  every tick. **Changes** opens the same up mod by mod, registry by registry and scene by
  scene, down to every tag added or removed and the action log it came from.
* **Run** writes the output. The status line under the lists says where it went and what to
  do next (install it, close slsbPatcher for MO2, run Pandora).

*Menu > Options* holds the load order (an MO2 instance or profile folder, a Data folder, or a
folder of extracted SLAL packs; or drop such a folder onto `slsbPatcher.exe`), extra action
logs, patch, placement and convert on or off, P+ official tags, the converter settings and the output
folder. The window remembers everything, ticks included, in `slsbPatcher.settings.json` beside
the exe, so the next time it opens it previews at once and Run is one click.

An output folder chosen there wins over the MO2 setting. It must be empty (an MO2 mod holding
only its `meta.ini` counts) or an earlier slsbPatcher output, and under MO2 it may not be inside
the game's Data folder. Clear the field to follow MO2 again.

## Command line

`slsbPatcher-cli.exe` does the same work without the window:

```
slsbPatcher-cli
slsbPatcher-cli "C:\Modding\MO2\profiles\Default"
slsbPatcher-cli "C:\Modding\MO2\profiles\Default" --logs "D:\Hentairim Tags" --skip-log "SLATE_ActionLog - OsmelMC.json"
slsbPatcher-cli "D:\Extracted SLAL Packs" --logs "D:\SLATE logs" --out "D:\My Conversion"
slsbPatcher-cli "C:\Games\Skyrim Special Edition\Data"
```

Without a folder it uses the MO2 it is installed in. Add `--dry-run` to see the report without
writing anything, and `--summary` to print only its summary. The report is also saved in the
output as `slsbPatcher/report.txt`.

## The report

It starts with a summary:

```
SUMMARY
  Read 2 action logs (3564 lines) and 69 registries from 2330 mods.
  Patched 9 of 69 registries: 4 tags added, 12 removed, in 16 scenes.
    By mod:
      [NoDelete][9810] Automated SLSB Conversions - Hentairim v1.3: 6 registries, +2 -11
      [NoDelete][9811] Automated SLSB Conversions - FB Milky Nibbles: 3 registries, +2 -1
    By action log:
      SLATE_ActionLog - Nymra.json: no changes (already in the registries, or for scenes not installed)
      SLATE_ActionLog - OsmelMC.json: +4 -12
    Tags: -furniture x8, +furniture x2, +vampire x2, -futa x2, -.behind x1, -femdom x1
  3 SLAL jsons are only partly converted (67 animations in no registry; re-convert to add them): ...
```

then the details: every registry with each tag change, its scene and its log, the conversions,
the scenes named in the logs that are not installed, and any problems.

## Inputs

An input is one of:

| Input | Read as |
|---|---|
| an MO2 profile folder, or an MO2 instance folder | the profile's enabled mods in priority order, with the game's Data folder below them and `overwrite` on top |
| a folder laid out like Data (it has `SLAnims`, `SKSE` or `meshes` in it) | one mod |
| any other folder | every folder in it that has `SLAnims` or `SKSE` is a mod; a name starting with `!` is left out |

Several inputs are layered, the last one winning. From those mods slsbPatcher reads, as the
game would see them:

* `SLAnims/json/*.json` and `SLAnims/source/*.txt` (the SLAL packs),
* the packs' FNIS lists, `meshes/actors/<race>/animations/<pack>/FNIS_*_List.txt`,
* `SKSE/SexLab/Registry/**/*.slr` and the Scene Builder projects beside them
  (`*.slsb.json`, usually in `Registry/Source`),
* the action logs in `SKSE/Plugins/SLATE/*.json`, plus any `--logs` you give it.

Only loose files are read. A pack packed into a BSA is not seen.

## When is a pack "already converted"?

When an installed registry plays one of its animation events. A SLAL json counts as converted
as soon as any of its animations is in a registry. If only some are, the report lists the rest
(not the ones you [left out](#leaving-animations-out)): that usually means the pack was updated
after the conversion was made. Re-convert (in the pack's menu in the window, `--reconvert <json>`
on the command line) converts it again, keeping the old registry's pack hash, scene ids and
stage ids, and writes the new registry over the old one.

Scene Builder 3.1.2 and later name a converted event after the animation's .hkx file instead of
its SLAL id. slsbPatcher reads which file each event plays from the pack's FNIS list. A registry
counts by file names only when it holds at least half of the json's animations, since another
pack can use the same file name.

A re-conversion takes its tags from the SLAL json and the action logs given in that run only.
Pass the logs the earlier conversion was made with, or the tags it got from them are gone.

## Patching rules

These are SLATE NG's rules:

* A log line `AddTag,<scene>,<tag>` finds scenes by name, ignoring case.
* `AddTag` does nothing when any stage of the scene already has the tag; otherwise the tag goes
  on every stage. A stage label (`2fv`, `3asvp`, the SexLab Anim Stage Labels, ASL and Hentairim
  codes) goes on the stage it names.
* `RemoveTag` takes the tag off every stage.
* Tags are stored the way Scene Builder compiles them: lower case, spaces removed (`Leg Up`
  becomes `legup`). Old spellings the converter fixes (`laying`, `agressive`, `invfurn` ...)
  count as the fixed ones.
* Lines naming one of P+'s 55 official tags (`anal`, `leadin`, `oral` ...) are skipped by
  default, because P+ reads those per stage: a scene-wide `leadin` turns every stage into a
  lead-in. The report counts them; `--official-tags` applies them to every stage.
* `Comment` and `Disable` lines are ignored.

When a registry's Scene Builder project is installed with it, the project gets the same edits,
so a later Scene Builder build reproduces the patch.

## Placement

SLAL authors placed their actors for legacy SexLab, which moved them once more before playing a
scene. P+ uses offsets as they are, so a conversion that copies them 1:1 plays a little off.
Scene Builder 3's own SLAL import applies three rules to make up for it, and slsbPatcher applies
the same three:

* In a stage with two or more actors, legacy SexLab shifted every actor by half the largest
  forward offset the other way, centering the group; the shift is written into the offsets.
* An InvisFurn scene (made for FurnitureMarkerSex) gets the furniture its tag or name points at
  when it has none. Older converters read only bed, chair, wall, table and counter, and only
  from the scene name, so they missed benches, thrones and crafting stations.
* An InvisFurn scene was aligned to a FurnitureMarkerSex marker, which sits off the furniture
  surface P+ anchors on; its furniture offset makes up the difference, for the furniture the
  scene ends up on (chairs and beds need none).

New conversions always get them. When patching, they go only into scenes that still hold their
SLAL pack's own offsets, every position of every stage, which is what the automated SLSB
conversions and other older 1:1 conversions hold. A scene placed any other way was placed by
hand or by a converter that already applies these rules, and keeps its offsets; so does a scene
whose SLAL pack is not installed. Running slsbPatcher again finds nothing more to do. Turn it
off with the placement tick box in *Menu > Options*, or `--keep-offsets`.

Positions you adjusted for a stage in P+ itself are saved by P+ and stay as you set them.

## Converting

A new conversion is Scene Builder's own: its SLAL import makes every decision, as
`scene_builder_cli convert` does with its tag passes on. That covers tag repair, the action logs
(Hentairim, ASL and Anim Stage Labels among them), position tags, futa, submissive, vampire and
scaling flags, furniture and [placement](#placement), anim objects and timers. Around it,
slsbPatcher:

* copies the packs to a temporary folder first, as the load order has them; nothing touches the
  installed pack;
* reads any json with a `slate.actionlog` list as an action log, whatever its file name (Scene
  Builder alone reads only files named `SLATE_ActionLog...` or `Hentairim...`);
* keeps the pack hash, scene ids and stage ids of an earlier conversion (installed, or given with
  `--update`): P+ saves the scenes you switched off and the offsets you adjusted by those ids;
* puts a re-converted registry in the place of the one it replaces;
* leaves out the animations you unticked ([see below](#leaving-animations-out)).

Before 0.3.0, slsbPatcher tagged new conversions with the community `slsb-convert.py` instead.
Scene Builder's import carries a port of its rules with fixes, and lets fewer human positions
take a futa actor.

FNIS options other than `md`, `o`, `a` and `Tn` (Baka's `-Tsoundplay...` sound triggers, for
one) stay in the FNIS list, but Scene Builder 3's behavior generator does not act on them.

Only SLAL packs can be converted. **ZaZ Animation Pack** is not one: it registers its scenes with
its own script, which P+ does not run, so under P+ its scenes exist only when an SLSB conversion
of ZaZ is installed. The report says so when ZaZ is installed without one. Once a conversion is
installed, slsbPatcher patches it like any other registry.

## Leaving animations out

Animations you do not want can be left out of conversions: they get no scene in the registry,
no FNIS entry and no behavior, so Pandora registers fewer animations too. In the window,
double-click a pack (or right-click it, *Choose animations...*) and untick them. On the command
line, `--skip-anim NAME` takes an animation's name as its SLAL json has it, or a pattern where
`*` matches any text (`--skip-anim "Anubs*Bear*"`); repeatable. Case and extra spaces do not
matter.

A pack that already has a registry is **re-converted** as soon as one of its animations is left
out: the new registry takes the old one's place (same file, same pack hash, and the scene and
stage ids of every scene it still has, when the old conversion's project is installed with it),
and its FNIS lists and behaviors take the place of the old conversion's. A re-conversion is
built from the installed SLAL json, so scenes the old registry has and that json does not are
dropped; the report names them. That happens when an older copy of the pack wins in the load
order, or when the conversion's author added scenes by hand. A pack with every animation left
out is not converted, and a registry it already has stays as it is. P+ can also switch scenes
off in game, which keeps them in the registry.

## Options

| Option | |
|---|---|
| `-o`, `--out DIR` | output folder (default: the mod `slsbPatcher Output` when installed in MO2, else `slsbPatcher Output` in the current folder) |
| `-l`, `--logs PATH` | extra action log file or folder, e.g. Hentairim tag logs; repeatable |
| `--skip-log NAME` | ignore an installed action log by file name; repeatable |
| `--no-installed-logs` | ignore every action log found in the inputs |
| `--official-tags` | also patch lines naming P+ official tags |
| `--no-convert` | only patch existing registries |
| `--no-patch` | only convert packs that have no registry |
| `--keep-offsets` | when patching, leave every registry's offsets and furniture as they are (no [placement](#placement)) |
| `--skip-pack NAME` | leave this SLAL json alone: not converted, its registry not patched; repeatable |
| `--skip-registry NAME` | leave this registry (.slr name or path) alone; repeatable |
| `--skip-anim NAME` | leave an animation out of conversions: its SLAL name, or a pattern with `*`; repeatable (see [Leaving animations out](#leaving-animations-out)) |
| `--reconvert NAME` | convert a SLAL json (file name or stem), or a whole mod, even though a registry covers it |
| `-u`, `--update DIR` | folder of `*.slsb.json` from an earlier conversion, to keep its hash and ids |
| `--author NAME` | pack author written into new conversions |
| `--zip` | also pack the output into a zip beside it |
| `-n`, `--dry-run` | report only |
| `-s`, `--summary` | print only the summary of the report |
| `--scene-builder EXE` | a different `scene_builder_cli.exe` (Scene Builder 3.1.2 or later) |

## Building from source

```
git clone --recurse-submodules https://github.com/crajjjj/slsbPatcher
cd slsbPatcher
py scripts/build.py --no-exe        # builds bin/scene_builder_cli.exe (Rust 1.95+) and runs the tests
py -m slsbpatcher                   # the window (Python 3.10+ with tkinter)
py -m slsbpatcher --help            # the command line
```

`py scripts/build.py` also builds `slsbPatcher.exe` and `slsbPatcher-cli.exe` with PyInstaller (from a `.venv` in the repo)
and packs `Release/slsbPatcher-<version>.zip`.

## Credits and license

slsbPatcher is GPL-3.0. It contains:

* the patch rules of SLATE NG (GPL-3.0);
* `scene_builder_cli.exe`, built from SexLab Scene Builder by Scrab, I unpause, Miss Corruption and
  BabyImpala (Apache-2.0), from BabyImpala's fork.

See `THIRD_PARTY_NOTICES.md`.
