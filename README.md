<img src="https://raw.githubusercontent.com/crajjjj/slsbPatcher/main/slsbpatcher/icon.png" alt="" width="96" align="right">

# slsbPatcher

Two tools in one window, both of which read your whole load order and fill in what is missing:

* **Scenes** keeps your SexLab P+ scene registries in step with your SLAL animation packs and your
  SLATE action logs.
* **[Armor keywords](#armor-keywords)** measures how much skin each outfit shows and gives the ones
  nobody tagged the keywords that Advanced Nudity Detection, SexLab Aroused, The New Gentleman,
  Schlongs of Skyrim, Skyrim Pubic Hair, CAEKD and Outfit Recognition Framework go by. You can also
  pick the keywords of any item yourself.

Everything goes into one output folder, a mod of its own (installed in MO2, slsbPatcher makes it
for you). Your packs and your other mods are never changed.

SexLab P+ does not read SLAL packs or SLATE action logs. It reads scene registries
(`.slr` files) built by SexLab Scene Builder. So, for every SLAL pack in your load order:

* **the pack already has a conversion** (an automated SLSB conversion, or a registry the pack's
  author made): that registry is **patched** with your action logs. Scenes, the stage graph and
  scene and stage ids stay exactly as the registry's author made them, so saves keep their scene
  settings. Offsets stay too, except in scenes an older converter copied 1:1 from the SLAL pack:
  those are placed the way legacy SexLab placed them (see [Placement](#placement)).
* **the pack has no conversion yet**: it is **converted** by SexLab Scene Builder's own SLAL
  import, with your action logs; it writes the registry, the FNIS list and the behavior files.

## What you need

* For the scenes: SexLab P+ 2.17 or newer.
* Windows. The release zip holds `slsbPatcher.exe` (the window), `slsbPatcher-cli.exe` (the
  command line) and `scene_builder_cli.exe`; nothing else is needed (no FNIS for Modders, no
  hkxconv, no base game copy, no Python).
* Pandora or Nemesis, run after any slsbPatcher run that converted a pack.
* For the armor keywords: Keyword Item Distributor (KID), version 4 or 5, and any of Advanced
  Nudity Detection, SexLab Aroused, The New Gentleman, Schlongs of Skyrim, SPH - Skyrim Pubic
  Hair, Clothing and Armor Exposure Keyword Distribution (CAEKD) and Outfit Recognition Framework.
  That page needs neither SexLab P+ nor SLAL packs.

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
executable entry keeps working, and your ticks, the animations you left out, the armor keywords you
picked by hand and the log stay (`slsbPatcher.settings.json` and `slsbPatcher.log` live in the
`slsbPatcher` mod folder; *Replace* would delete them). To **undo** everything slsbPatcher did,
untick `slsbPatcher Output`. To **remove** it, delete the two mods and the executable entry.

**Save your settings before you update your modlist.** If slsbPatcher came with a modlist (one
installed with Wabbajack, for example), updating that list reinstalls its mods and resets the
`slsbPatcher` mod folder: your settings are gone, the ticks, the animations you left out and the
armor keywords you picked by hand among them. Copy `slsbPatcher.settings.json` out of
`<your MO2>\mods\slsbPatcher` before the update and put it back afterwards.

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
box; on the right, the report; at the bottom, one big **Run** button. The two tabs at the top,
**Scenes** and **Armor keywords**, are two tools in one window: **Run** runs the one you are looking
at. This is the Scenes page; the other one works the same way and is described
[below](#armor-keywords).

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
logs, patch, placement and convert on or off, P+ official tags, the converter settings, the armor
keywords to give out and the output folder. The window remembers everything, ticks included, in
`slsbPatcher.settings.json` beside the exe, so the next time it opens it previews at once and Run is
one click. **About** shows the version, the MO2 it reads and writes, and where the settings and the
log are.

An output folder chosen there wins over the MO2 setting. It must be empty (an MO2 mod holding
only its `meta.ini` counts) or an earlier slsbPatcher output, and under MO2 it may not be inside
the game's Data folder. Clear the field to follow MO2 again.

## Armor keywords

Advanced Nudity Detection (AND), SexLab Aroused (SLA), The New Gentleman (TNG) and Schlongs of
Skyrim (SOS) cannot see what an outfit looks like. They go by keywords on the item, and an outfit
without any counts as covering everything. Most lists have keywords for the well-known armors and
nothing for the rest, so a character in an untagged bikini counts as fully dressed. The same goes for
mods that read CAEKD's keywords, such as those that hide piercings under clothes, and for Outfit
Recognition Framework (ORF), whose people remark on what you wear. Skyrim Pubic Hair (SPH) works the
same way for its hair: under an untagged bikini there is none.

The **Armor keywords** page finds those outfits. It puts every female outfit of your load order on
the female body you have installed, measures how much of the chest, groin and butt its mesh covers,
and writes one KID file, `slsbPatcher_Armor_KID.ini`, into the output mod. KID gives out the
keywords at every game start: there is no plugin, nothing goes into your save, and unticking the
output mod undoes it.

Outfits made only for UBE are measured on the UBE body. An outfit with a version for both bodies is
measured in the normal one, and its keywords count for both: they sit on the item, not on the mesh.

KID 5 reads its files only from `Data\KeywordItemDistributor`, KID 4 only from the Data folder
itself. slsbPatcher looks at the version you have installed, writes its file where that one reads, and
tells you if other mods have theirs in the wrong place. **Run it again after you update KID from 4 to
5.**

* **Only gaps are filled.** An outfit that has any AND keyword, on the item itself or from an
  installed KID file, gets no others from AND; the same for the other mods. What you or a mod
  author tagged stays as it is. (For ORF only its words for how much an outfit shows count. One that
  is just tagged with its color still gets them. SPH has no keyword for an item that covers, so each
  of its two is given unless the item has that very one.)
* **Items that get keywords** (the upper list) shows what was measured and which keywords each item
  gets. **Their plugins** (the lower list) leaves a whole mod alone with one tick. To see why an
  outfit is not listed, type its name into the search box: it then shows up in grey, with the reason
  and the keywords it has already.
* **You choose which keywords are given out.** *Menu > Options* lists all of them under *Armor
  keywords to give out*, with what each one stands for and how many items it would go to. Untick a
  keyword, or a mod's name to turn off all of its keywords.
* **You can pick the keywords of an item yourself.** [See below](#keywords-by-hand).
* **Preview** shows the outfit you click: its mesh on a plain figure, from the front and the back,
  with a dot wherever the coverage was measured, green for covered and red for bare. Drag sideways to
  turn it, up or down to look at it from below or above; the arrow buttons do the same. Above it are
  the item's slots and what each is for (from 44 up that is a custom, which not every mod follows),
  and for a piece that gets nothing because of where it is worn, a sentence that says so. Around it
  are the shares for each part of the body, whether the groin is open from below on women and men, and a
  tick box to leave the outfit alone. It works for every outfit the search box finds, not just the ones that get
  keywords. Textures are not drawn: the measurement does not see them either.
* Right-click an item for **Open mesh**, which opens its mesh in the program you have set for
  `.nif` files (NifSkope, for example). A mesh packed in a BSA cannot be opened that way.
* **Changes** lists the result by keyword and by plugin, down to how much of each part of the body
  is covered.
* The first look at a load order measures every untagged outfit, which takes some seconds to a
  minute. After that only new or changed meshes are measured. The measurements are kept in
  `slsbPatcher.armor-cache.json` beside the settings; it can be deleted at any time.

### What an outfit gets

| It leaves bare | AND | SLA |
|---|---|---|
| nothing | none needed | none needed |
| nothing, under a short skirt | what covers the chest, `AND_Miniskirt`, `AND_PelvicFlashRisk`, `AND_AssFlashRisk`, and `AND_Underwear` if something is worn under the skirt | `SLA_MiniSkirt` |
| chest, groin and butt | `AND_EffectivelyNaked` (`AND_Bra_NoCover` and `AND_ArmorBottom_NoCover` for an open bra) | `EroticArmor` |
| chest and groin | `AND_ArmorTop_NoCover`, `AND_ArmorBottom_NoCover`, `AND_AssCurtain` | `EroticArmor` |
| chest | `AND_ArmorTop_NoCover` (`AND_Bra_NoCover` for an open bra) and what covers below | `SLA_ArmorHalfNaked` |
| groin | what covers the chest and `AND_ArmorBottom_NoCover`, with `AND_AssCurtain` if the butt is covered | `SLA_ArmorHalfNaked` |
| butt | what covers the chest and `AND_Thong` | `SLA_ArmorHalfNaked` |

"What covers" is `AND_ArmorTop` or `AND_Bra` above, and `AND_ArmorBottom`, `AND_Underwear` or
`AND_Thong` below, or the keywords of a short skirt. An outfit that covers the chest and leaves butt and belly bare gets
`SLA_ArmorHalfNakedBikini` instead of `SLA_ArmorHalfNaked`, and a leotard or bathing suit, which covers
chest, belly and groin but not the butt and the thighs, gets `SLA_ArmorLewdLeotard`. Bras, panties and
skirts in other slots get their AND keyword when they belong to such an outfit (same plugin), so a
bikini worn whole counts as covering what it covers. Only keywords that exist in your load order are
written.

A **short skirt** goes around both legs, ends on the upper half of the thighs, and leaves skin to see
below its hem. To AND a skirt is a curtain in front and one behind, which now and then show what is
under them, so the outfit also says how often: `AND_PelvicFlashRisk` and `AND_AssFlashRisk`, or
`AND_PelvicFlashRiskHigh` and `AND_AssFlashRiskHigh` for a skirt that ends right below the crotch.
Thigh-high boots and stockings do not change that. A skirt over leggings or trousers that hide the
legs up to its hem cannot be told from a tunic and gets nothing, and neither does a flap in front
and one behind. If you turn off `AND_Miniskirt`, these outfits count as covering.

And, for the kind of clothes and the two body mods:

| What | Keyword |
|---|---|
| shoes with high heels | `SLA_KillerHeels` |
| a separate thong, a separate bra (not restraints) | `SLA_ThongT`, `SLA_Brabikini` |
| the groin is bare on women and men | `TNG_Revealing`, `SOS_Revealing` |
| the groin is bare on women, and men get trousers or a loincloth | `TNG_RevealingOnlyWomen`, and `SOS_Revealing` if TNG is installed too |
| a skirt that is open from below, with nothing under it | `TNG_Revealing`, or `TNG_RevealingOnlyWomen` or `TNG_RevealingOnlyMen` if it is one only on women or men |
| a separate piece that covers the groin under such an outfit | `TNG_Covering` |

The three SLA keywords in that table, the one for leotards and the one for short skirts come from
Baka's version of SexLab Aroused, and are written only if yours has them; without it a leotard gets `SLA_ArmorHalfNaked`. SOS has one keyword for both sexes: without TNG's keyword beside it, it
would show a man through his trousers, so such an outfit gets it only together with TNG's.

A man's body has a hole where TNG attaches the genitals. Under an outfit that counts as covering, TNG
leaves them off, and a skirt shows that hole as soon as he sits down. That is why skirts that are open
from below are called revealing. On women it matters only for those TNG gives male genitals to. Only
skirts with room behind the cloth get the keyword, so that nothing sticks out while somebody stands.
Where there is too little room the preview says so, and you can still
[give the keyword by hand](#keywords-by-hand).

For SPH, which shows its hair only where everything worn in the way is called revealing for that
place:

| What | Keyword |
|---|---|
| the groin is bare, or open from below under a skirt with nothing worn there | `SPH_Revealing_Pubis` |
| an outfit without sleeves | `SPH_Revealing_Armpits` |
| a separate piece in slot 49, 52, 56 or 61 that leaves the groin bare: a garter belt, a bra | `SPH_Revealing_Pubis` |
| a separate piece in slot 59 that leaves the armpits bare: a bracelet, arm rings | `SPH_Revealing_Armpits` |
| any of these with cloth lying where that hair grows: a strap, a waistband, a high armhole | nothing |
| a separate piece in any other slot: a harness, a corset, stockings | nothing, SPH does not look there |

SPH takes the pubic hair off under whatever is worn on the body and the pelvis (slots 32, 49 and
52), and the armpit hair under a body outfit. An item in a slot the hair itself is worn in (56 and
61, and 59 for the armpits) keeps it away too, unless it is called revealing: then SPH moves the hair
to its spare slot. So panties and sleeves hide it, and a garter belt, a bra or a bracelet no longer
does. What is worn in any other slot never hides the hair, whatever it covers, so it needs no
keyword and gets none. The preview shows the slots of the piece you click and says which of these
is the case for it. Under the arms cloth counts when it lies on the skin or when a sleeve closes the gap between
arm and ribs: straps, wide armholes and cap sleeves are sleeveless, and so is a top that is cut close
around the arm. A skirt counts as open only if a woman without genitals from TNG or SOS wears nothing
under it: briefs an outfit keeps for slot 52 are drawn on her, and hide the hair. SPH also takes
`SOS_Revealing` for the pubic hair, with or without its own keyword.

The hair is not hidden behind such an item, so it must not grow through it either. The skin it
grows on is measured on its own, above the groin and in the hollow of the armpit, as far out as
SPH's fullest styles stand off. Where cloth lies on a quarter of that skin or more, the item gets no
keyword for that place, and for one that looks bare there the preview says why: "Cloth lies where
pubic hair grows", or the same for the armpits. A style that is cut shorter may fit under it: you can
still [give the keyword by hand](#keywords-by-hand).

For CAEKD and ORF:

| What | Keyword |
|---|---|
| a body outfit leaves the chest, belly, waist or groin bare | `ExposedNipples`, `ExposedNavel`, `ExposedWaist`, `ExposedGenitals` |
| a separate piece covers them (not restraints, not piercings) | `CoveredNipples`, `CoveredNavel`, `CoveredWaist`, `CoveredGenitals` |
| chest, groin or butt is bare | `ORF_Revealing` |
| chest and groin are bare, or butt, belly and thighs | `ORF_NearlyNaked`, beside `ORF_Revealing` |
| the chest is covered, but not between the breasts | `ORF_Cleavage` |
| a skirt that leaves the thighs bare | `ORF_ShortSkirt` |

Mods that read CAEKD's keywords take everything marked as a cuirass or as clothes for covering, so
such an outfit only has to say what it exposes. One without `ArmorCuirass`, `ClothingBody` or
`ClothingUnderwear` gets the `Covered` keywords too. CAEKD's keywords for men (`ExposedNavelM` and so
on) are not measured; you can give them by hand.

ORF counts every keyword with *Revealing* in its name, and so also TNG's keywords for skirts that are
only open from below, and SPH's for a top without sleeves or a garter belt. For those items the file
holds two keywords of its own, `slsbPatcher_OpenFromBelow` and `slsbPatcher_OnlyHairShows`, which
keep `ORF_Revealing` away from them.

### Keywords by hand

Right-click an item and open **Keywords**: every keyword of these mods is there with a tick, on
for what the item has or gets. Tick one to give it, untick one to keep it off. **All keywords...**
opens a list with a search box that looks through every keyword in your load order, whichever mod it
belongs to. The **Keywords** button of the Preview tab opens the same menu.

* What you pick counts for more than what was measured, stays with the item (the list says *set by
  hand*) and is written even if the keyword is turned off in the options.
* It works for every item women can wear. Type a name into the search box to find one that is not
  in the list: a covering robe, a necklace, a pair of gloves.
* Where an item can only be one thing (`EroticArmor` or `SLA_ArmorHalfNaked`, revealing or
  covering), the one you tick takes the place of the measured one.
* A keyword the item has from its own mod or another KID file shows as *has it* and cannot be taken
  away: KID only adds.
* **Back to what was measured** forgets your picks for that item.
* Your picks are kept in `slsbPatcher.settings.json`. The command line does not read them: it has
  `--give` and `--withhold` for that ([Options](#options)).

### Good to know

* The mesh is what counts. Lace, and holes that are only painted into a texture, count as cloth;
  cloth the game draws half transparent does not count.
* Keywords about style, color, material or kind (`SLA_ArmorPretty`, `ORF_Black`, `ORF_Dress` and so
  on) cannot be measured. Give them [by hand](#keywords-by-hand).
* AND adds up the keywords of everything worn. If you turn off single AND keywords, an outfit that
  gets one for the bottom but none for the top counts as topless.
* Items named for a child or a teenager are never tagged, not by hand either.
* Of what men wear only the groin is measured, for TNG and SOS. A keyword sits on the item, so a man
  wearing an item tagged for AND, SLA or ORF has that keyword too. If your women's robes are
  minidresses and your character is a man, turn off `ORF_ShortSkirt`: people would remark on his.
* TNG's own ini files, and what you chose for an outfit in TNG's menu, are read and respected. Once
  an outfit has its keyword from slsbPatcher, TNG no longer looks at its menu for it: change it here,
  or run slsbPatcher again after you changed it there.
* Run it again after you install outfits or build others in BodySlide. The file is written anew each
  time: put lines of your own into a KID file of your own, and slsbPatcher will respect them.

Each page replaces only the files it wrote itself, so the two can share the output mod.

## Command line

`slsbPatcher-cli.exe` does the same work without the window:

```
slsbPatcher-cli
slsbPatcher-cli "C:\Modding\MO2\profiles\Default"
slsbPatcher-cli "C:\Modding\MO2\profiles\Default" --logs "D:\Hentairim Tags" --skip-log "SLATE_ActionLog - OsmelMC.json"
slsbPatcher-cli "D:\Extracted SLAL Packs" --logs "D:\SLATE logs" --out "D:\My Conversion"
slsbPatcher-cli "C:\Games\Skyrim Special Edition\Data"
slsbPatcher-cli --armor "C:\Modding\MO2\profiles\Default"
slsbPatcher-cli --armor --without SOS --give "0x800~Dresses.esp=SLA_MiniSkirt,SLA_KillerHeels"
```

Without a folder it uses the MO2 it is installed in. Add `--dry-run` to see the report without
writing anything, and `--summary` to print only its summary. The report is also saved in the
output as `slsbPatcher/report.txt` (`slsbPatcher/armor-report.txt` with `--armor`).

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

Only loose files are read. A pack packed into a BSA is not seen. (The armor page reads the active
plugins, the `_KID.ini` files and the outfit meshes, and those from BSAs too.)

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

With `--armor`, which writes [armor keywords](#armor-keywords) instead of patching and converting
(`--out`, `--zip`, `--dry-run` and `--summary` work there too):

| Option | |
|---|---|
| `--armor` | measure the outfits and write `slsbPatcher_Armor_KID.ini` |
| `--without KEYWORD` | do not give out this keyword, or any of `AND`, `SLA`, `TNG`, `SOS`, `SPH`, `CAEKD` or `ORF`; repeatable |
| `--give ID=KEYWORD` | give this item a keyword whatever was measured; several with commas (`0x800~Plugin.esp=EroticArmor,SLA_MiniSkirt`); repeatable |
| `--withhold ID=KEYWORD` | do not give this item a keyword it would get; written like `--give`; repeatable |
| `--skip-armor ID` | leave this item alone, named as the report does (`0x800~Plugin.esp`); repeatable |
| `--skip-plugin NAME` | leave every item of this plugin alone; repeatable |

## Language

The window (both pages) and the command line follow the language of Windows; English is the fallback.
To use another one, pick it in **Menu > Options > Interface > Language**, pass `--lang zh_CN`, or set
`SLSBPATCHER_LANG=zh_CN`. A new language takes effect the next time slsbPatcher starts, and
**Same as Windows** in that list goes back to following Windows.

```
py -m slsbpatcher --lang zh_CN            # the window
slsbPatcher-cli.exe --lang zh_CN ...      # the command line
```

Reports and `slsbPatcher.log` stay English in every language, and so do the words of an error in
them: a bug report reads the same for everyone. The window shows the same error translated.

### Translating

To translate slsbPatcher into your language, take the template `slsbpatcher.pot` from the
translators' download `slsbPatcher-<version>-translation-template.zip` (its `README.txt` has these
steps), or from `slsbpatcher/language/` in the source. Copy it to
`language/<lang>/slsbpatcher.po` beside `slsbPatcher.exe`, where `<lang>` is the code Windows uses
for the language (`de`, `fr`, `pt_BR`, `zh_TW`), and translate it in Poedit or a text editor that
saves UTF-8. There is no build step: the file a translator edits is the file the program reads.

`msgid` is the English sentence and stays as it is; only `msgstr` is translated. `%(name)s` marks a
value that is filled in later: keep every placeholder, and feel free to reorder them to suit the
language. The header's `Plural-Forms` says how many `msgstr[N]` an entry with `msgid_plural` has
(Chinese declares `nplurals=1`, so one `msgstr[0]` covers every count). An empty `msgstr` shows the
English text.

In the source, a shipped translation is `slsbpatcher/language/<lang>/slsbpatcher.po`:

```
py scripts/i18n.py extract   # refresh slsbpatcher/language/slsbpatcher.pot from the source
py scripts/i18n.py update    # bring every .po in line with it: new texts appear with an empty msgstr
py scripts/i18n.py check     # fail on a missing entry, a fuzzy line, a changed placeholder...
py scripts/i18n.py stats     # how much of each language is done
```

A build runs `extract` and `update` itself and `check` as a warning: a new English text can ship
before its translation is written, and shows in English until then. `update` keeps the translation
of a text that left the source at the end of the file, as a `#~` comment, for when the English was
only reworded.

`check` rejects a translation when a placeholder is missing or renamed, when a line is more than
the console can show in a non-Unicode Windows code page, or when it is marked `#, fuzzy`
(that mark means the English changed and the text above it is stale).

### Changing a few lines without a new build

A `.po` file of your own overrides single lines of the built-in translation; the rest stays
as shipped. Put it in either place; the later one wins:

```
<folder of slsbPatcher.exe>/language/zh_CN/slsbpatcher.po
%APPDATA%/slsbPatcher/language/zh_CN/slsbpatcher.po
```

A file holding one entry changes one line:

```po
msgid "Open log file"
msgstr "打开日志"
```

This is safe to take from anyone: a `.po` cannot run code or read files. The worst it can
do is show the wrong words. If the English of an entry changes in a later version, that
entry falls back to English instead of showing an outdated translation.

## Building from source

```
git clone --recurse-submodules https://github.com/crajjjj/slsbPatcher
cd slsbPatcher
py -m pip install numpy lz4         # the armor page measures with numpy and reads BSAs with lz4
py scripts/build.py --no-exe        # builds bin/scene_builder_cli.exe (Rust 1.95+) and runs the tests
py -m slsbpatcher                   # the window (Python 3.10+ with tkinter)
py -m slsbpatcher --help            # the command line
```

`py scripts/build.py` also builds `slsbPatcher.exe` and `slsbPatcher-cli.exe` with PyInstaller (from a
`.venv` in the repo) and packs `Release/slsbPatcher-<version>.zip`, and beside it the translators'
`slsbPatcher-<version>-translation-template.zip` (`py scripts/build.py --template` makes only that one).
The icon is drawn by `scripts/icon.py`, which needs Pillow; its result is in the repo, so a build does
not run it.

## Credits and license

slsbPatcher is GPL-3.0. It contains:

* the patch rules of SLATE NG (GPL-3.0);
* `scene_builder_cli.exe`, built from SexLab Scene Builder by Scrab, I unpause, Miss Corruption and
  BabyImpala (Apache-2.0), from BabyImpala's fork;
* NumPy (BSD-3-Clause) and lz4 (BSD), for the armor keywords and the preview.

See `THIRD_PARTY_NOTICES.md`.
