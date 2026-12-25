"""Measures how much of the female body an outfit's mesh hides.

From points on the installed body's skin, rays go outwards; the outfit's own shapes stop them or
do not. A region is as covered as the share of its rays that were stopped. Everything is in the
skeleton's rest pose, so cloth that hangs, swings or is moved by physics counts as it is modelled.

Not seen: holes and lace that only exist in a texture. Cloth a shader makes see-through counts as
no cover.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

import numpy as np

from .nif import Nif, NifError, Shape

REGIONS = ("chest", "breasts", "belly", "back", "groin", "butt", "thighs")
POINTS = 40         # per region
REACH = 25.0        # how far from the skin cloth still counts (a skirt), in game units
SKIN_NEAR = 3.0     # an outfit's own skin this close to a point of the body is that point's skin
BARE_BELOW = 0.5    # a region less covered than this is bare
CHUNK = 1500        # triangles tested at once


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


def _rays(origins: np.ndarray, directions: np.ndarray) -> Rays:
    start, way = origins.astype(np.float32), directions.astype(np.float32)
    end = start + REACH * way
    return Rays(start, way, np.minimum(start, end).min(axis=0), np.maximum(start, end).max(axis=0))


def _mens_rays() -> Rays:
    """The groin of a man: ahead from where the genitals are attached, a little up and a little down.
    Not from the skin, as a man's body mesh has a hole there."""
    across, up = np.meshgrid(np.linspace(-1.5, 1.5, 5), np.linspace(62.5, 68, 8))
    points = np.stack([across.ravel(), np.full(across.size, 4.7), up.ravel()], axis=1)
    ways = np.array([(0, 1, 0), (0, 0.94, -0.34), (0, 0.98, 0.2)])
    return _rays(np.tile(points, (len(ways), 1)), np.repeat(ways, len(points), axis=0))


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
        self.rays = {name: self._rays(name, points, body.positions, _normals(body.positions, body.triangles))
                     for name, points in _regions(body, shapes, self.tips).items()}

    @staticmethod
    def _rays(name: str, points: np.ndarray, positions: np.ndarray, normals: np.ndarray) -> Rays:
        if not len(points):
            raise NifError(f"the body mesh has no {name} where a female body has it")
        ahead = np.array([0.0, -1.0 if name in ("butt", "back") else 1.0, 0.0])
        origins, directions = [], []
        for straight in (0.0, 0.5, 1.0):  # along the skin's normal, straight ahead, and between
            way = (1 - straight) * normals[points] + straight * ahead
            way /= np.maximum(np.linalg.norm(way, axis=1, keepdims=True), 1e-6)
            origins.append(positions[points] - 0.3 * way)  # from just under the skin: tight cloth touches it
            directions.append(way)
        return _rays(np.concatenate(origins), np.concatenate(directions))


def _tips(p: np.ndarray) -> list[np.ndarray]:
    x, y, z = p.T
    side, tips = np.abs(x), []
    for sign in (-1, 1):  # the nipple is what sticks out most
        half = np.where((np.sign(x) == sign) & (z > 90) & (z < 103) & (side > 3) & (side < 12))[0]
        if not len(half):
            raise NifError("the body mesh has no chest where a female body has it")
        tips.append(p[half[y[half].argmax()]])
    return tips


def _regions(body, shapes, tips) -> dict[str, np.ndarray]:
    """Vertex indices of the body for every region, found by shape, so any female body works."""
    p, n = body.positions, _normals(body.positions, body.triangles)
    x, y, z = p.T
    side = np.abs(x)
    from_tip = np.min([np.linalg.norm(p - tip, axis=1) for tip in tips], axis=0)
    inner = next((s for s in shapes if "vagina" in s.name.lower()), None)
    middle = side < 1.0
    # Without a separate shape for it, the groin starts where the torso ends between the legs.
    low = inner.positions[:, 2].mean() - 1 if inner is not None else z[middle & (z > 55)].min() + 0.5
    masks = {
        "chest": from_tip < 1.0,
        "breasts": (from_tip > 1.5) & (from_tip < 4.5) & (n[:, 1] > 0.2),
        "belly": (n[:, 1] > 0.5) & (z > 78) & (z < 88) & (side < 4),
        "back": (n[:, 1] < -0.5) & (z > 84) & (z < 100) & (side < 7),
        "groin": (side < 1.3) & (z > low) & (z < low + 5.5) & (n[:, 1] > 0.1) & (y > 0),
        "butt": (n[:, 1] < -0.5) & (z > 64) & (z < 75) & (side > 2.5) & (side < 8),
        "thighs": (n[:, 1] > 0.5) & (z > 45) & (z < 58) & (side > 3) & (side < 12),
    }
    out = {}
    for name, mask in masks.items():
        found = np.where(mask)[0]
        random = np.random.default_rng(1)  # the same points every time
        out[name] = np.sort(random.choice(found, min(POINTS, len(found)), replace=False))
    return out


def _stopped(rays: Rays, corner: np.ndarray, edge1: np.ndarray, edge2: np.ndarray) -> np.ndarray:
    """Which rays hit one of the triangles (Moller-Trumbore), nearest `REACH`."""
    hit = np.zeros(len(rays.origins), bool)
    for at in range(0, len(corner), CHUNK):
        left = np.where(~hit)[0]
        if not len(left):
            break
        a, e1, e2 = corner[at:at + CHUNK], edge1[at:at + CHUNK], edge2[at:at + CHUNK]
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
        hit[left] = (~flat & (u >= -.01) & (v >= -.01) & (u + v <= 1.01) & (t > .02) & (t < REACH)).any(axis=1)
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


def groin_on_men(body: Body, meshes: list[bytes]) -> float:
    """The share of a man's groin that these meshes, the ones men wear, hide. Men and women share
    one skeleton, so the rest pose of the female body does."""
    return look(body, meshes, {"groin": MENS_RAYS}).measured.covered["groin"]


def look(body: Body, meshes: list[bytes], regions: dict[str, Rays] | None = None) -> Look:
    shapes = [shape for data in meshes for shape in Nif(data).shapes(body.rest)]
    skin = [s for s in shapes if s.skin]
    cloth = [s for s in shapes if not s.skin and not s.see_through and len(s.triangles)]
    corners = np.concatenate([np.zeros((0, 3, 3)), *(s.positions[s.triangles] for s in cloth)]).astype(np.float32)
    low, high = corners.min(axis=1), corners.max(axis=1)
    drawn = np.concatenate([np.zeros((0, 3)), *(s.positions for s in skin)]).astype(np.float32)
    hits, hidden = {}, {}
    for name, rays in (regions or body.rays).items():
        near = ((low <= rays.high) & (high >= rays.low)).all(axis=1)
        t = corners[near]
        hits[name] = _stopped(rays, t[:, 0], t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        hidden[name] = hits[name] | ~_skin_at(rays.origins, drawn)
    share, covered = ({name: round(float(rays.mean()), 2) for name, rays in found.items()} for found in (hits, hidden))
    return Look(Measured(share, covered, bool(skin)), skin, cloth, sum(s.see_through and not s.skin for s in shapes),
                hits, hidden)


def _skin_at(points: np.ndarray, skin: np.ndarray) -> np.ndarray:
    """Which points have a skin vertex of the outfit close by. An outfit hides the body it is worn
    over, so where it draws no skin of its own nothing is bare, whatever the cloth looks like."""
    near = skin[((skin >= points.min(axis=0) - SKIN_NEAR) & (skin <= points.max(axis=0) + SKIN_NEAR)).all(axis=1)]
    if not len(near):
        return np.zeros(len(points), bool)
    return (((points[:, None] - near[None]) ** 2).sum(axis=-1) < SKIN_NEAR ** 2).any(axis=1)


MENS_RAYS = _mens_rays()
