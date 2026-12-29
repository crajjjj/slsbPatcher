"""Measures how much of the female body an outfit's mesh hides.

From points on the installed body's skin, rays go outwards; the outfit's own shapes stop them or
do not. A region is as covered as the share of its rays that were stopped. Everything is in the
skeleton's rest pose, so cloth that hangs, swings or is moved by physics counts as it is modelled.

The groin is also looked at from below, on women and men (`groin`). It is all that is measured of
what men wear. A skirt is followed down the thighs (`skirt`), to tell a short one from a long one.

Where hair grows, at the pubis and under the arms, the question is another one: not what shows,
but whether cloth lies on that skin, as far out as the hair goes (`Measured.hair`).

Not seen: holes and lace that only exist in a texture. Cloth a shader makes see-through counts as
no cover.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

import numpy as np

from .i18n import N_
from .nif import Nif, NifError, Shape

# The names are also what reports print and, translated, what the window shows.
REGIONS = (N_("chest"), N_("cleavage"), N_("breasts"), N_("belly"), N_("waist"), N_("back"), N_("groin"),
           N_("butt"), N_("thighs"), N_("armpits"))
# A body may go without these: it is still a body, and they count as covered on it.
OPTIONAL = frozenset(("armpits",))
# Where hair grows, how far the fullest of it stands off the skin, and how much of that skin cloth
# may lie on before the hair sticks out through it. Measured on Skyrim Pubic Hair's largest styles.
HAIRS = ("pubis", "armpits")
LONG = (2.5, 1.2)
IN_HAIR = 0.25
POINTS = 40         # per region
REACH = 25.0        # how far from the skin cloth still counts (a skirt), in game units
HAIR = 2.5          # cloth this close to the skin under the arm lies on it: about twice as far as hair stands off
SLEEVE = 9.0        # a sleeve, however loose, closes the gap between arm and ribs no further below the armpit
SKIN_NEAR = 3.0     # an outfit's own skin this close to a point of the body is that point's skin
BARE_BELOW = 0.5    # a region less covered than this is bare
CHUNK = 1500        # triangles tested at once
GENITAL_SLOT = 52
HANGS = 0.05        # below the crotch a skirt stops more of the rays than this, however open it is; a leotard none
ROOM = (0.2, 0.02)  # how much may stick out in front of a skirt, hanging a little forward and straight down
DEPTH = 32          # how far below the crotch a skirt is followed, unit by unit: about down to the knees
INSIDE = 1.5        # between the legs the rays start this far behind the front of the thighs, and before their back
NEAR = 3.0          # cloth closer to the crotch than this is worn on it, like panties
START = 2           # a skirt starts no lower below the crotch than this
BELOW_HEM = 5       # the thighs are looked at down to this far below a skirt's hem


def _normals(positions: np.ndarray, triangles: np.ndarray) -> np.ndarray:
    """Vertex normals from the faces: many body meshes store none."""
    corners = positions[triangles]
    faces = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    out = np.zeros_like(positions)
    for i in range(3):
        np.add.at(out, triangles[:, i], faces)
    length = np.linalg.norm(out, axis=1, keepdims=True)
    return out / np.where(length == 0, 1, length)


@dataclass
class Rays:
    origins: np.ndarray
    directions: np.ndarray
    low: np.ndarray   # the box all of them stay in
    high: np.ndarray
    reach: float | np.ndarray = REACH  # how far they go: one number for all, or one for each


def _rays(origins: np.ndarray, directions: np.ndarray, reach: float | np.ndarray = REACH) -> Rays:
    start, way = origins.astype(np.float32), directions.astype(np.float32)
    end = start + np.reshape(reach, (-1, 1)) * way
    return Rays(start, way, np.minimum(start, end).min(axis=0), np.maximum(start, end).max(axis=0), reach)


def _cast(points: np.ndarray, *ways: tuple) -> Rays:
    """Rays from every point in every direction."""
    return _rays(np.tile(points, (len(ways), 1)), np.repeat(np.array(ways, float), len(points), axis=0))


def _mens_rays() -> Rays:
    """The groin of a man: ahead from where the genitals are attached, a little up and a little down.
    Not from the skin, as a man's body mesh has a hole there."""
    across, up = np.meshgrid(np.linspace(-1.5, 1.5, 5), np.linspace(62.5, 68, 8))
    points = np.stack([across.ravel(), np.full(across.size, 4.7), up.ravel()], axis=1)
    return _cast(points, (0, 1, 0), (0, 0.94, -0.34), (0, 0.98, 0.2))


def _from_below(points: np.ndarray) -> Rays:
    """Down between the legs, straight and a little to the front and the back."""
    return _cast(points, (0, 0, -1), (0, 0.34, -0.94), (0, -0.34, -0.94))


def _mens_hole() -> np.ndarray:
    """Points just under that hole."""
    across, ahead = np.meshgrid(np.linspace(-1.2, 1.2, 4), np.linspace(2.5, 6, 5))
    return np.stack([across.ravel(), ahead.ravel(), np.full(across.size, 62.5)], axis=1)


def _between_thighs(positions: np.ndarray) -> np.ndarray:
    """Points just under a woman's body, between her legs: on the thighs, if those come close to each other."""
    x, y, z = positions.T
    middle = positions[(abs(x) < 1.5) & (y > -2) & (y < 5) & (z > 55) & (z < 75)]
    if not len(middle):
        return _mens_hole()
    lowest = middle[middle[:, 2] < middle[:, 2].min() + 3]
    return lowest[np.linspace(0, len(lowest) - 1, min(len(lowest), POINTS)).astype(int)] - (0, 0, 0.5)


def _crotch(positions: np.ndarray, normals: np.ndarray) -> np.ndarray:
    """Points of a woman's body between her legs where the skin faces down, from just inside: what fits
    tightly ends there, above the points between her thighs."""
    x, y, z = positions.T
    down = (abs(y) < 5) & (z > 55) & (z < 75) & (normals[:, 2] < -0.5)
    found = next((points for side in (1, 2.5) if len(points := positions[down & (abs(x) < side)])), None)
    if found is None:
        return _mens_hole()
    return found[np.linspace(0, len(found) - 1, min(len(found), POINTS)).astype(int)] + (0, 0, 0.3)


def _needed(angle: float) -> np.ndarray:
    """The room genitals of middling size take, hanging `angle` degrees down from straight ahead."""
    around = np.linspace(0, 2 * np.pi, 12, endpoint=False)
    along, turn = (part.ravel() for part in np.meshgrid(np.linspace(0, 9.5, 12), around))
    down = np.radians(angle)
    side, front = 1.5 * np.cos(turn), 1.5 * np.sin(turn)
    hanging = np.stack([side, 6.2 + along * np.cos(down) + front * np.sin(down),
                        63.3 - along * np.sin(down) + front * np.cos(down)], axis=1)
    height, turn = (part.ravel() for part in np.meshgrid(np.linspace(-1, 1, 7), around))
    wide = np.sqrt(1 - height ** 2)
    below = np.stack([2.9 * wide * np.cos(turn), 5 + 2.4 * wide * np.sin(turn), 60 + 2.6 * height], axis=1)
    return np.concatenate([hanging, below])


class Body:
    """The installed female body: its rest pose, and the rays of each region."""

    def __init__(self, data: bytes, label: str = ""):
        self.label = label
        self.identity = hashlib.sha1(data).hexdigest()[:16]
        nif = Nif(data)
        self.rest = nif.bones()
        shapes = [s for s in nif.shapes(self.rest) if len(s.triangles)]
        if not shapes:
            raise NifError("the body mesh holds no skinned shape")
        body = self.shape = max(shapes, key=lambda s: len(s.positions))
        self.tips = _tips(body.positions)
        normals = _normals(body.positions, body.triangles)
        regions, hair = _regions(body, shapes, self.tips)
        self.rays = {name: self._rays(name, points, body.positions, normals)
                     for name, points in regions.items() if len(points) or name not in OPTIONAL}
        # Out of the skin where hair grows, as far as it goes. A body without that skin has none.
        self.hair = {name: _rays(body.positions[points] - 0.3 * normals[points], normals[points], reach)
                     for name, points, reach in zip(HAIRS, hair, LONG) if len(points)}
        crotch = _crotch(body.positions, normals)
        self.below = _from_below(_between_thighs(body.positions))
        self.crotch = _from_below(crotch)
        self.tight = _rays(self.crotch.origins, self.crotch.directions, NEAR)
        # Down the thighs, for skirts: rays[name] of the unit bands[name] below the crotch.
        self.hem, self.bands = _down_the_thighs(body.positions, normals, float(np.median(crotch[:, 2])))
        # All around, a little lower: a skirt hangs there, a leotard does not.
        turn = np.linspace(0, 2 * np.pi, 16, endpoint=False)
        self.around = _cast(np.array([(0, 0, np.median(crotch[:, 2]) - down) for down in (2, 3, 4)]),
                            *zip(np.cos(turn), np.sin(turn), np.zeros(16)))

    @staticmethod
    def _rays(name: str, points: np.ndarray, positions: np.ndarray, normals: np.ndarray) -> Rays:
        if not len(points):
            raise NifError(f"the body mesh has no {name} where a female body has it")
        ahead = np.array([0.0, -1.0 if name in ("butt", "back") else 1.0, 0.0])
        if name == "waist":  # goes all around: ahead is away from the spine
            ahead = positions[points] * (1, 1, 0)
            ahead = ahead / np.maximum(np.linalg.norm(ahead, axis=1, keepdims=True), 1e-6)
        if name == "armpits":
            return _under_the_arms(positions[points], normals[points])
        origins, directions = [], []
        for straight in (0.0, 0.5, 1.0):  # along the skin's normal, straight ahead, and between
            way = (1 - straight) * normals[points] + straight * ahead
            way /= np.maximum(np.linalg.norm(way, axis=1, keepdims=True), 1e-6)
            origins.append(positions[points] - 0.3 * way)  # from just under the skin: tight cloth touches it
            directions.append(way)
        return _rays(np.concatenate(origins), np.concatenate(directions))


def _under_the_arms(skin: np.ndarray, normals: np.ndarray) -> Rays:
    """Three rays from every point of the armpits. Along the skin's normal, as far as hair grows: cloth
    that lies on it. Down the gap between arm and ribs, a little outwards: a sleeve closes that gap,
    however loosely it hangs, and what is worn on the ribs alone leaves it open. And between the two.
    Half the points are on the arm, where only a sleeve is in the way: a top that is cut close around
    the armhole hides the other half at most, and stays just short of covering."""
    gap = np.stack([0.38 * np.sign(skin[:, 0]), np.zeros(len(skin)), np.full(len(skin), -0.92)], axis=1)
    between = normals + gap
    between /= np.maximum(np.linalg.norm(between, axis=1, keepdims=True), 1e-6)
    ways = np.concatenate([normals, between, gap])
    reach = np.repeat((HAIR, SLEEVE, SLEEVE), len(skin)).astype(np.float32)
    return _rays(np.tile(skin, (3, 1)) - 0.3 * ways, ways, reach)


def _down_the_thighs(p: np.ndarray, normals: np.ndarray, top: float) -> tuple[dict[str, Rays], dict[str, np.ndarray]]:
    """Rays for every unit of height from the crotch down: between the legs, ahead and back from a
    little inside the thighs, where only cloth that goes across from leg to leg is in the way, and
    outwards from the front of the thighs."""
    x, y, z = p.T
    side = np.abs(x)
    legs = (side > 1.5) & (side < 12)
    skin = legs & (normals[:, 1] > 0.5) & (side > 3)
    random = np.random.default_rng(1)  # the same points every time
    points, of, between, bands = [], [], {"front": [], "back": []}, []
    for band in range(DEPTH):
        middle = top - band - 0.5
        # A body with few vertices has none at some heights: then the nearest ones stand in.
        near = next((close for wide in (0.5, 1, 2, 4) if (skin & (close := np.abs(z - middle) <= wide)).any()), None)
        if near is None:
            continue  # the mesh ends above this height
        found = np.where(skin & near)[0]
        found = np.sort(random.choice(found, min(12, len(found)), replace=False))
        points.append(found)
        of.append(np.full(len(found), band))
        bands += [band] * 3
        for name, ahead in (("front", y[legs & near].max() - INSIDE), ("back", y[legs & near].min() + INSIDE)):
            between[name] += [(across, ahead, middle) for across in (-0.6, 0.0, 0.6)]
    if not points:
        raise NifError("the body mesh has no thighs where a female body has them")
    rays = {"front": _cast(np.array(between["front"]), (0, 1, 0)), "back": _cast(np.array(between["back"]), (0, -1, 0)),
            "legs": Body._rays("thighs", np.concatenate(points), p, normals)}
    return rays, {"front": np.array(bands), "back": np.array(bands), "legs": np.tile(np.concatenate(of), 3)}


def _tips(p: np.ndarray) -> list[np.ndarray]:
    x, y, z = p.T
    side, tips = np.abs(x), []
    for sign in (-1, 1):  # the nipple is what sticks out most
        half = np.where((np.sign(x) == sign) & (z > 90) & (z < 103) & (side > 3) & (side < 12))[0]
        if not len(half):
            raise NifError("the body mesh has no chest where a female body has it")
        tips.append(p[half[y[half].argmax()]])
    return tips


def _regions(body, shapes, tips) -> tuple[dict[str, np.ndarray], list[np.ndarray]]:
    """Vertex indices of the body for every region, found by shape, so any female body works. And
    the same for the skin of each of the HAIRS."""
    p, n = body.positions, _normals(body.positions, body.triangles)
    x, y, z = p.T
    side = np.abs(x)
    from_tip = np.min([np.linalg.norm(p - tip, axis=1) for tip in tips], axis=0)
    inner = next((s for s in shapes if "vagina" in s.name.lower()), None)
    across, high = np.mean([abs(tip[0]) for tip in tips]), np.mean([tip[2] for tip in tips])
    middle = side < 1.0
    # Without a separate shape for it, the groin starts where the torso ends between the legs.
    low = inner.positions[:, 2].mean() - 1 if inner is not None else z[middle & (z > 55)].min() + 0.5
    masks = {
        "chest": from_tip < 1.0,
        "cleavage": (side < across - 1.5) & (z > high - 1) & (z < high + 6) & (n[:, 1] > 0.1),
        "breasts": (from_tip > 1.5) & (from_tip < 4.5) & (n[:, 1] > 0.2),
        "belly": (n[:, 1] > 0.5) & (z > 78) & (z < 88) & (side < 4),
        "waist": (side < 12) & (z > 74) & (z < 84),  # all around; the arms hang further out
        "back": (n[:, 1] < -0.5) & (z > 84) & (z < 100) & (side < 7),
        "groin": (side < 1.3) & (z > low) & (z < low + 5.5) & (n[:, 1] > 0.1) & (y > 0),
        "butt": (n[:, 1] < -0.5) & (z > 64) & (z < 75) & (side > 2.5) & (side < 8),
        "thighs": (n[:, 1] > 0.5) & (z > 45) & (z < 58) & (side > 3) & (side < 12),
    }

    def some(mask: np.ndarray, count: int = POINTS) -> np.ndarray:
        found = np.where(mask)[0]
        random = np.random.default_rng(1)  # the same points every time
        return np.sort(random.choice(found, min(count, len(found)), replace=False))

    out = {name: some(mask) for name, mask in masks.items()}
    # The armpits: the hollow under each shoulder, where hair grows, and the underside of the arm
    # beside it, where a sleeve begins. Half the points each; a body that lacks either has none.
    hollow = (side > 8.5) & (side < 13) & (y > -7) & (y < 0.5) & (z > 97.5) & (z < 101.7) & (n[:, 2] < 0.2)
    arm = (side > 11.5) & (side < 14.5) & (y > -6.5) & (y < 1) & (z > 92) & (z < 101.7) & (n[:, 2] < -0.5) & ~hollow
    halves = [some(mask, POINTS // 2) for mask in (hollow, arm)]
    out["armpits"] = np.concatenate(halves if all(map(len, halves)) else [halves[0][:0]])
    # Hair grows above the groin, wider than it, and in that hollow of a body that has armpits.
    pubis = (side < 3.5) & (z > low + 1) & (z < low + 6.5) & (n[:, 1] > 0.3) & (y > 0)
    return out, [some(pubis, 2 * POINTS), some(hollow & bool(len(out["armpits"])), 2 * POINTS)]


def _stopped(rays: Rays, corner: np.ndarray, edge1: np.ndarray, edge2: np.ndarray) -> np.ndarray:
    """Which rays hit one of the triangles (Moller-Trumbore), within their reach."""
    hit = np.zeros(len(rays.origins), bool)
    reach = np.reshape(rays.reach, (-1, 1))
    step = min(CHUNK, max(50, CHUNK * POINTS * 3 // max(len(rays.origins), 1)))  # many rays: fewer triangles at once
    for at in range(0, len(corner), step):
        left = np.where(~hit)[0]
        if not len(left):
            break
        a, e1, e2 = corner[at:at + step], edge1[at:at + step], edge2[at:at + step]
        way, start = rays.directions[left][:, None], rays.origins[left][:, None]
        h = _cross(way, e2[None])
        det = _dot(e1[None], h)
        flat = np.abs(det) < 1e-9
        f = 1 / np.where(flat, 1, det)
        s = start - a[None]
        u = f * _dot(s, h)
        q = _cross(s, e1[None])
        v = f * _dot(way, q)
        t = f * _dot(e2[None], q)
        # A hair over the edge still counts, so a ray cannot slip between two triangles.
        hit[left] = (~flat & (u >= -.01) & (v >= -.01) & (u + v <= 1.01) & (t > .02)
                     & (t < (reach if len(reach) == 1 else reach[left]))).any(axis=1)
    return hit


def _dot(a, b):
    return a[..., 0] * b[..., 0] + a[..., 1] * b[..., 1] + a[..., 2] * b[..., 2]


def _cross(a, b):
    return np.stack((a[..., 1] * b[..., 2] - a[..., 2] * b[..., 1],
                     a[..., 2] * b[..., 0] - a[..., 0] * b[..., 2],
                     a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]), axis=-1)


@dataclass
class Measured:
    """What one or more meshes worn together hide, region by region, 0 to 1."""
    cloth: dict[str, float]    # the share of rays stopped by cloth
    covered: dict[str, float]  # the same, and where the outfit draws no skin there is none to see
    skin: bool                 # the outfit draws skin at all
    hair: dict[str, float] = field(default_factory=dict)  # of the skin hair grows on, the share cloth lies on


@dataclass
class Look:
    """The measurement ray by ray, and the shapes it was made on."""
    measured: Measured
    skin: list[Shape]
    cloth: list[Shape]
    see_through: int                    # parts that count as no cover
    cloth_hit: dict[str, np.ndarray]    # region -> which rays cloth stops
    hidden: dict[str, np.ndarray]       # the same, and the rays that start where the outfit draws no skin


def measure(body: Body, meshes: list[bytes]) -> Measured:
    return look(body, meshes).measured


def groin(body: Body, meshes: list[bytes], man: bool, taken: int = GENITAL_SLOT) -> str:
    """What the meshes a man or a woman wears do with the groin:

    bare      it shows from the front
    skirt     it does not, but it is open from below, with room for the genitals behind the cloth
    tight     the same without the room: they would stick out in front
    lined     something like a skirt, with something under it that covers (women only)
    covered   nothing shows, or no body is drawn there

    Men and women share one skeleton, so the rest pose of the female body does. This is about people
    TNG gives genitals to, men and some women. Slot 52 is taken on them, by the genitals or by what
    TNG hides them with, so parts marked for it are not drawn: the briefs many outfits have under a
    skirt. On a woman without them nothing is `taken`, and she wears those briefs.
    """
    rays = {"groin": MENS_RAYS, "below": MENS_BELOW} if man else {
        "groin": body.rays["groin"], "below": body.below, "crotch": body.crotch, "around": body.around}
    seen = look(body, meshes, rays, taken)
    if seen.measured.covered["groin"] < BARE_BELOW:
        return "bare"
    if seen.measured.covered["below"] >= BARE_BELOW:
        return "covered"
    if not man and seen.measured.covered["crotch"] >= BARE_BELOW:
        return "lined" if seen.measured.cloth["around"] > HANGS else "covered"
    corners = np.concatenate([s.positions[s.triangles] for s in seen.cloth]).astype(np.float32)
    box = corners.min(axis=1), corners.max(axis=1)
    for (ahead, behind), room in zip(HANGING, ROOM):
        if (_hits(behind, corners, *box) & ~_hits(ahead, corners, *box)).mean() > room:
            return "tight"
    return "skirt"


@dataclass
class Skirt:
    """What hangs around the legs below the crotch."""
    length: int   # how many units below the crotch it ends; 0 if nothing hangs there
    legs: int     # how many of the BELOW_HEM units of thigh under its hem show skin
    lined: bool   # something is worn on the crotch under it


def skirt(body: Body, meshes: list[bytes]) -> Skirt:
    """How long a skirt is, and whether the legs show below it. A skirt goes across from leg to leg,
    in front and behind, and hides the thighs as far as it reaches. Leggings and boots do not go
    across, and a flap in front and one behind leave the thighs to see: neither is a skirt."""
    seen = look(body, meshes, {**body.hem, "tight": body.tight})

    def share(found: dict[str, np.ndarray], name: str) -> np.ndarray:
        """Of the rays of every unit of height, how many were stopped. Not a number where the body
        mesh has no legs, which is neither a skirt nor bare."""
        count = np.bincount(body.bands[name], minlength=DEPTH)
        return np.where(count, np.bincount(body.bands[name], found[name], DEPTH) / np.maximum(count, 1), np.nan)

    bare = share(seen.hidden, "legs") < BARE_BELOW
    around = (share(seen.cloth_hit, "front") >= BARE_BELOW) & (share(seen.cloth_hit, "back") >= BARE_BELOW) & ~bare
    length = 0
    if around[:START].any():
        length = int(np.argmax(around[:START]))
        while length < DEPTH and (around[length] or around[length + 1:length + 2].any()):  # a gap of one unit is none
            length += 1
    return Skirt(length, int(bare[length:length + BELOW_HEM].sum()) if length else 0,
                 bool(seen.measured.cloth["tight"] >= BARE_BELOW))


def look(body: Body, meshes: list[bytes], regions: dict[str, Rays] | None = None, taken: int = 0) -> Look:
    shapes = [shape for data in meshes for shape in Nif(data).shapes(body.rest, taken)]
    skin = [s for s in shapes if s.skin]
    cloth = [s for s in shapes if not s.skin and not s.see_through and len(s.triangles)]
    corners = np.concatenate([np.zeros((0, 3, 3)), *(s.positions[s.triangles] for s in cloth)]).astype(np.float32)
    box = corners.min(axis=1), corners.max(axis=1)
    drawn = np.concatenate([np.zeros((0, 3)), *(s.positions for s in skin if len(s.triangles))]).astype(np.float32)
    hits, hidden = {}, {}
    for name, rays in (regions or body.rays).items():
        hits[name] = _hits(rays, corners, *box)
        hidden[name] = hits[name] | ~_skin_at(rays.origins, drawn)
    share, covered = ({name: round(float(rays.mean()), 2) for name, rays in found.items()} for found in (hits, hidden))
    hair = {}
    if regions is None:
        for name in OPTIONAL - set(body.rays):  # a body without it: nothing to see there
            share[name] = covered[name] = 1.0
        hair = {name: round(float(_hits(body.hair[name], corners, *box).mean()), 2) if name in body.hair else 1.0
                for name in HAIRS}
    return Look(Measured(share, covered, bool(skin), hair), skin, cloth,
                sum(s.see_through and not s.skin for s in shapes), hits, hidden)


def _hits(rays: Rays, corners: np.ndarray, low: np.ndarray, high: np.ndarray) -> np.ndarray:
    """Which rays the triangles stop; `low` and `high` are the box around each triangle."""
    t = corners[((low <= rays.high) & (high >= rays.low)).all(axis=1)]
    return _stopped(rays, t[:, 0], t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])


def _skin_at(points: np.ndarray, skin: np.ndarray) -> np.ndarray:
    """Which points have a skin vertex of the outfit close by. An outfit hides the body it is worn
    over, so where it draws no skin of its own nothing is bare, whatever the cloth looks like."""
    near = skin[((skin >= points.min(axis=0) - SKIN_NEAR) & (skin <= points.max(axis=0) + SKIN_NEAR)).all(axis=1)]
    out = np.zeros(len(points), bool)
    for at in range(0, len(points) if len(near) else 0, POINTS * 3):  # a region's worth at once
        some = points[at:at + POINTS * 3]
        out[at:at + POINTS * 3] = (((some[:, None] - near[None]) ** 2).sum(axis=-1) < SKIN_NEAR ** 2).any(axis=1)
    return out


MENS_RAYS, MENS_BELOW = _mens_rays(), _from_below(_mens_hole())
HANGING = [(_cast(points, (0, 1, 0)), _cast(points, (0, -1, 0))) for points in map(_needed, (75, 90))]
