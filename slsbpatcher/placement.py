"""Legacy SexLab placement, which SLAL positions were authored for and SexLab P+ does not apply.

Three rules, Scene Builder 3's (package/slal/offsets.rs):

* Legacy SexLab moves every actor of a multi-actor stage by minus half the largest forward
  offset (sslBaseAnimation.CalcCenterAdjuster). P+ uses offsets as they are.
* An InvisFurn scene (made for FurnitureMarkerSex) belongs on the furniture its tag or name
  points at, benches, thrones and crafting stations included.
* Such a scene was aligned to a FurnitureMarkerSex marker, whose origin sits off the surface
  P+ anchors furniture scenes on; the scene's furniture offset makes up the difference.

Fresh conversions apply them to the Scene Builder project (`convert._legacy_offsets`).
Registries an older converter made are fixed with `place_registry`, but only scenes whose
every offset is still the SLAL json's own number: a scene placed any other way was placed by
hand or by a converter that already applies these rules, and is left as it is.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import slr

# P+ furniture types for an InvisFurn scene, from Scene Builder 3's invisfurn_furniture_types:
# its FurnitureMarkerSex tag first, else a word in its name, first match wins.
BEDS = ["BedRoll", "BedSingle", "BedDouble"]
WALLS = ["Wall", "Railing"]
THRONES = ["Throne", "ThroneRiften", "ThroneNordic"]
CHAIRS = ["Chair", "ChairCommon", "ChairWood", "ChairBar", "ChairNoble", "ChairMisc", *THRONES]
BENCHES = ["Bench", "BenchNoble"]
_FURNITURE_TAGS = [
    (("counter",), ["TableCounter"]), (("table",), ["Table"]), (("wall", "wallbaseboard"), WALLS),
    (("alchemywb",), ["CraftAlchemy"]), (("enchantingwb",), ["CraftEnchanting"]),
    (("workbench",), ["CraftWorkbench"]), (("throne", "throneriften", "thronenordic"), THRONES),
    (("bench", "benchcommon", "benchnoble4"), BENCHES),
    (("chair", "chairgeneric", "chairlowback", "chairbackless", "chairnoble"), CHAIRS),
    (("bed", "doublebed", "doublebeds"), BEDS),
]
_FURNITURE_WORDS = [("counter", ["TableCounter"]), ("alchemy", ["CraftAlchemy"]), ("enchant", ["CraftEnchanting"]),
                    ("workbench", ["CraftWorkbench"]), ("table", ["Table"]), ("wall", WALLS),
                    ("throne", THRONES), ("bench", BENCHES), ("chair", CHAIRS), ("bed", BEDS)]

# FurnitureMarkerSex marker origins relative to P+'s furniture anchor, by the furniture they
# stand on, from Scene Builder 3 (package/slal/offsets.rs, measured on FurnitureMarkerSex's
# marker*.nif meshes). Chairs and beds have mixed conventions and get none.
MARKERS = {
    "TableCounter": (0.0, -22.1, 0.0, 0.0), "Table": (0.0, -22.9, 0.0, 0.0),
    **dict.fromkeys(WALLS, (0.0, -28.5, 0.0, 0.0)),
    "CraftAlchemy": (0.0, -18.3, 0.0, 0.0), "CraftEnchanting": (0.0, -16.7, 0.0, 0.0),
    "CraftWorkbench": (0.0, -22.9, 0.0, 0.0),
    **dict.fromkeys(BENCHES, (0.0, 36.0, 0.0, 180.0)), **dict.fromkeys(THRONES, (0.0, 49.0, 0.0, 180.0)),
}

# The registry stores furniture types as these bits (Scene Builder 3, definitions/furniture_flags.rs).
# BenchMisc shares Bench's bit, so the bit reads back as Bench.
FURNITURE_BITS = {
    "BedRoll": 1 << 0, "BedSingle": 1 << 1, "BedDouble": 1 << 2, "Wall": 1 << 3, "Railing": 1 << 4,
    "CraftCookingPot": 1 << 5, "CraftAlchemy": 1 << 6, "CraftEnchanting": 1 << 7, "CraftSmithing": 1 << 8,
    "CraftAnvil": 1 << 9, "CraftWorkbench": 1 << 10, "CraftGrindstone": 1 << 11, "Table": 1 << 12,
    "TableCounter": 1 << 13, "Chair": 1 << 14, "ChairCommon": 1 << 15, "ChairWood": 1 << 16, "ChairBar": 1 << 17,
    "ChairNoble": 1 << 18, "ChairMisc": 1 << 19, "Bench": 1 << 20, "BenchNoble": 1 << 21, "Throne": 1 << 22,
    "ThroneRiften": 1 << 23, "ThroneNordic": 1 << 24, "XCross": 1 << 25, "Pillory": 1 << 26, "Pole": 1 << 27,
    "Wheel": 1 << 28,
}
TOLERANCE = 0.0015  # the registry keeps 3 decimals


def is_invisfurn(pack_names: tuple[str, ...], scene_name: str, slal_tags: list[str]) -> bool:
    """Scene Builder 3's test, on the SLAL tags: slsb-convert.py's own (`inv` anywhere) is wider."""
    return bool({tag.lower() for tag in slal_tags} & {"invisfurn", "invfurn", "invisible obj"}
                or any("invis" in name.lower() for name in (*pack_names, scene_name)))


def furniture_types(scene_name: str, slal_tags: list[str]) -> list[str] | None:
    """The P+ furniture an InvisFurn scene belongs on (Scene Builder 3's invisfurn_furniture_types)."""
    tags_lower = {tag.lower() for tag in slal_tags}
    found = next((types for names, types in _FURNITURE_TAGS if tags_lower.intersection(names)), None)
    if found is None:
        name = scene_name.lower()
        found = next((types for word, types in _FURNITURE_WORDS if word in name), None)
    return list(found) if found else None


def marker_offset(furni_types: list[str]) -> slr.Coordinate | None:
    """The marker an InvisFurn scene on this furniture was aligned to, or None.

    Taken from the furniture the scene ends up with, so the two always agree. Scene Builder 3
    picks them separately, which gives a chair scene tagged "bench" the bench marker.
    """
    markers = {MARKERS.get(kind) for kind in furni_types}
    if len(markers) != 1 or None in markers:
        return None
    return markers.pop()


def furniture_bits(names: list[str]) -> int:
    bits = 0
    for name in names:
        bits |= FURNITURE_BITS.get(name, 0)
    return bits


def furniture_names(bits: int) -> list[str]:
    return [name for name, bit in FURNITURE_BITS.items() if bits & bit]


def center_shift(forwards: list[float]) -> float:
    """sslBaseAnimation.CalcCenterAdjuster: what every actor of a stage moves forward by.

    `forwards` in actor order. The first strictly largest |forward|, counting down from the
    last actor, decides; a solo stage does not move.
    """
    if len(forwards) <= 1:
        return 0.0
    adjuster = 0.0
    for forward in reversed(forwards):
        if abs(forward) > abs(adjuster):
            adjuster = forward
    return adjuster * -0.5 + 0.0  # + 0.0: no -0.0


def slal_tags(animation: dict) -> list[str]:
    """SLAL tags as the raw import reads them: lower case, split on commas, trimmed."""
    return [tag.strip() for tag in str(animation.get("tags") or "").lower().split(",") if tag.strip()]


@dataclass
class SlalAnimation:
    name: str
    tags: list[str]
    actors: int
    pack: str  # the SLAL json's "name"


@dataclass
class SlalPosition:
    animation: SlalAnimation
    actor: int
    stage: int
    offset: slr.Coordinate  # side, forward, up, rotate


def slal_positions(slal: dict) -> dict[str, SlalPosition]:
    """Every actor stage of a parsed SLAL json, by its animation event in lower case."""
    pack = str(slal.get("name", ""))
    found: dict[str, SlalPosition] = {}
    for animation in slal.get("animations", []) or []:
        actors = animation.get("actors", []) or []
        info = SlalAnimation(str(animation.get("name", "")), slal_tags(animation), len(actors), pack)
        for actor_index, actor in enumerate(actors):
            for stage_index, stage in enumerate(actor.get("stages", []) or []):
                event = str(stage.get("id", "")).lower()
                if not event:
                    continue
                try:
                    offset = tuple(float(stage.get(key) or 0) for key in ("side", "forward", "up", "rotate"))
                except (TypeError, ValueError):
                    continue
                found.setdefault(event, SlalPosition(info, actor_index, stage_index, offset))
    return found


@dataclass
class PlacedScene:
    name: str
    scene_id: str
    stages_centered: int = 0
    furniture_before: list[str] = field(default_factory=list)
    furniture_after: list[str] | None = None   # set when the scene was given furniture
    marker: slr.Coordinate | None = None        # set when it moved to its marker
    offsets: dict[tuple[str, int], slr.Coordinate] = field(default_factory=dict)  # (stage id, position) -> new offset

    def __str__(self) -> str:
        return f"{self.name}: {self.what()}"

    def what(self) -> str:
        parts = []
        if self.stages_centered:
            parts.append(f"{self.stages_centered} stage{'s' if self.stages_centered != 1 else ''} centered")
        if self.furniture_after is not None:
            parts.append(f"put on {'/'.join(self.furniture_after)}")
        if self.marker is not None:
            parts.append("moved to its marker")
        return ", ".join(parts)


def _same(a: slr.Coordinate, b: slr.Coordinate) -> bool:
    return all(abs(p - q) <= TOLERANCE for p, q in zip(a, b))


def _scene_sources(scene: slr.SlrScene, sources: dict[str, SlalPosition]) -> list[list[SlalPosition]] | None:
    """Each stage's positions as their SLAL actor stages, when the scene is one SLAL animation."""
    animation = None
    found = []
    for stage in scene.stages:
        stage_sources = [sources.get(position.event.lower()) for position in stage.positions]
        if not stage_sources or any(source is None for source in stage_sources):
            return None
        if animation is None:
            animation = stage_sources[0].animation
        if any(source.animation is not animation or source.stage != stage_sources[0].stage for source in stage_sources):
            return None
        if sorted(source.actor for source in stage_sources) != list(range(animation.actors)):
            return None
        found.append(stage_sources)
    return found or None


def place_registry(data: bytes, parsed: slr.SlrFile, sources: dict[str, SlalPosition]) -> tuple[dict[int, bytes], list[PlacedScene]]:
    """The legacy placement for every scene of a registry that is still a 1:1 copy of its SLAL json.

    A scene qualifies when it is one SLAL animation and every position's offset is that
    animation's own offset for the stage. Returns the bytes to overwrite in place (for
    `slr.build_slr`) and what each placed scene got.
    """
    fixed: dict[int, bytes] = {}
    placed = []

    def put(at: int, value: bytes) -> bool:
        if data[at:at + len(value)] == value:
            return False
        fixed[at] = value
        return True

    for scene in parsed.scenes:
        stage_sources = _scene_sources(scene, sources)
        if stage_sources is None:
            continue
        if not all(_same(position.offset, source.offset)
                   for stage, srcs in zip(scene.stages, stage_sources) for position, source in zip(stage.positions, srcs)):
            continue
        result = PlacedScene(scene.name, scene.id, furniture_before=furniture_names(scene.furniture))
        for stage, srcs in zip(scene.stages, stage_sources):
            shift = center_shift([source.offset[1] for source in sorted(srcs, key=lambda s: s.actor)])
            moved = False
            for index, (position, source) in enumerate(zip(stage.positions, srcs)):
                new = (source.offset[0], source.offset[1] + shift, source.offset[2], source.offset[3])
                if shift and put(position.offset_at, slr.encode_coordinate(new)):
                    result.offsets[(stage.id, index)] = new
                    moved = True
            result.stages_centered += moved
        animation = stage_sources[0][0].animation
        if is_invisfurn((animation.pack, parsed.name), scene.name, animation.tags):
            bits = scene.furniture
            if bits == 0:
                types = furniture_types(scene.name, animation.tags)
                if types and put(scene.furniture_at, furniture_bits(types).to_bytes(4, "big")):
                    bits = furniture_bits(types)
                    result.furniture_after = furniture_names(bits)
            marker = marker_offset(furniture_names(bits))
            if marker and _same(scene.furniture_offset, (0.0, 0.0, 0.0, 0.0)) \
                    and put(slr.furniture_offset_at(scene), slr.encode_coordinate(marker)):
                result.marker = marker
        if result.stages_centered or result.furniture_after is not None or result.marker is not None:
            placed.append(result)
    return fixed, placed


def place_project(project: dict, placed: list[PlacedScene]) -> bool:
    """Mirror `place_registry`'s edits into the registry's Scene Builder project; True when it changed."""
    changed = False
    scenes = {scene.get("id", key): scene for key, scene in project.get("scenes", {}).items()}
    for item in placed:
        scene = scenes.get(item.scene_id)
        if scene is None:
            continue
        stages = {stage.get("id"): stage for stage in scene.get("stages", [])}
        for (stage_id, index), (x, y, z, r) in item.offsets.items():
            positions = stages.get(stage_id, {}).get("positions", [])
            if index < len(positions):
                positions[index]["offset"] = {"x": x, "y": y, "z": z, "r": r}
                changed = True
        furniture = scene.setdefault("furniture", {})
        if item.furniture_after is not None:
            furniture["furni_types"] = list(item.furniture_after)
            changed = True
        if item.marker is not None:
            furniture["offset"] = dict(zip("xyzr", item.marker))
            changed = True
    return changed
