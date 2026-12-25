"""Draws an outfit the way the armor page measured it, for the window's Preview tab.

A plain figure: the skin is one flat color with no detail on it, the cloth is shaded and takes a
color per part of the mesh, and dots mark where the coverage was measured. Textures are not drawn;
the measurement does not see them either. Everything is numpy: there is no 3D library to ship.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np

from . import coverage

LOW, HIGH = 0.0, 122.0         # what of the figure is in the picture, feet to neck, in game units
DETAIL = re.compile(r"vagina|anus|anal|canal|labia|genital", re.I)  # body parts the figure goes without
CLOTH = ((124, 142, 196), (190, 150, 108), (116, 170, 150), (178, 124, 152), (160, 160, 116), (128, 164, 190))
COVERED, BARE = (88, 200, 120), (240, 84, 84)
STEPS = (1, 2, 4, 8, 16, 32, 64, 128)  # triangles are filled in groups of about the same size, in pixels


@dataclass
class Picture:
    """One outfit, ready to be drawn from any side."""
    corners: np.ndarray                 # triangles x 3 corners x 3
    colors: np.ndarray                  # triangle -> color, 0 the skin, then the parts of the cloth
    look: coverage.Look
    dots: dict[str, tuple] = field(default_factory=dict)  # region -> (positions, directions, covered)


def make(body: coverage.Body, meshes: list[bytes], piece: bool) -> Picture:
    look = coverage.look(body, meshes)
    # A separate piece is worn over the body; an outfit brings the skin it shows, or shows none.
    skin = [body.shape] if piece else [s for s in look.skin if not DETAIL.search(s.name)]
    corners = [_plain(shape.positions, body.tips)[shape.triangles] for shape in skin]
    colors = [np.zeros(len(c), np.uint8) for c in corners]
    for i, shape in enumerate(look.cloth):
        corners.append(shape.positions[shape.triangles])
        colors.append(np.full(len(shape.triangles), 1 + i % len(CLOTH), np.uint8))
    dots = {}
    for name, rays in body.rays.items():
        hit = look.cloth_hit[name] if piece else look.hidden[name]
        ways = hit.reshape(3, -1)  # every point has three rays; the first goes along the skin's normal
        dots[name] = rays.origins[:ways.shape[1]], rays.directions[:ways.shape[1]], ways.mean(axis=0) >= 0.5
    empty = np.zeros((0, 3, 3), np.float32)
    return Picture(np.concatenate([empty, *corners]).astype(np.float32),
                   np.concatenate([np.zeros(0, np.uint8), *colors]), look, dots)


def _plain(positions: np.ndarray, tips: list[np.ndarray]) -> np.ndarray:
    """The figure's skin with the chest rounded off."""
    out = positions.copy()
    for tip in tips:
        near = np.linalg.norm(positions - tip, axis=1) < 2.5
        out[near, 1] = np.minimum(out[near, 1], tip[1] - 1.2)
    return out


def draw(picture: Picture, turn: float, width: int, height: int, background, skin, tilt: float = 0) -> np.ndarray:
    """The picture seen from `turn` degrees (0 the front, 90 her right side) and `tilt` degrees (90
    straight above her, -90 straight below), height x width x RGB."""
    turn, tilt = np.radians(turn), np.radians(tilt)
    level = np.array([np.sin(turn), np.cos(turn), 0], np.float32)
    ahead = level * np.cos(tilt) + np.array([0, 0, np.sin(tilt)], np.float32)   # from the figure to the viewer
    upright = np.array([0, 0, np.cos(tilt)], np.float32) - level * np.sin(tilt)
    right = np.array([-np.cos(turn), np.sin(turn), 0], np.float32)   # facing her, her left is on the right
    scale = height / (HIGH - LOW)
    middle = np.array([0, 0, (LOW + HIGH) / 2], np.float32)

    def place(points):
        points = points - middle
        return width / 2 + points @ right * scale, height / 2 - points @ upright * scale, points @ ahead

    x, y, near = place(picture.corners)
    a, b = picture.corners[:, 1] - picture.corners[:, 0], picture.corners[:, 2] - picture.corners[:, 0]
    normal = np.cross(a, b)
    facing = np.abs(normal @ ahead) / np.maximum(np.linalg.norm(normal, axis=1), 1e-9)
    light = np.where(picture.colors == 0, 255, 90 + 165 * facing).astype(np.uint32)
    # Nearest wins: the depth sits above the color and the light in one number, so the largest is on top.
    paint = picture.colors.astype(np.uint32) << 8 | light
    top = np.zeros(width * height, np.uint32)
    left, up = x.min(axis=1), y.min(axis=1)
    size = np.maximum(x.max(axis=1) - left, y.max(axis=1) - up)
    seen = (left < width) & (x.max(axis=1) >= 0) & (up < height) & (y.max(axis=1) >= 0)
    smallest = 0
    for step in STEPS:
        group = np.where(seen & (size >= smallest) & (size < step))[0]
        smallest = step
        if len(group):
            _fill(top, x[group], y[group], near[group], paint[group], step, width, height)

    colors = np.array([skin, *CLOTH], np.float32)
    shade = (top & 255).astype(np.float32)[:, None] / 255
    out = np.where(top[:, None] > 0, colors[np.minimum(top >> 8 & 255, len(CLOTH))] * shade,
                   np.array(background, np.float32)).astype(np.uint8).reshape(height, width, 3)
    for positions, directions, covered in picture.dots.values():
        shown = directions @ ahead > 0.15
        px, py, _ = place(positions[shown])
        for at, color in ((covered[shown], COVERED), (~covered[shown], BARE)):
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    out[np.clip(py[at].astype(int) + dy, 0, height - 1), np.clip(px[at].astype(int) + dx, 0, width - 1)] = color
    return out


def _fill(top, x, y, near, paint, size: int, width: int, height: int) -> None:
    """Fill triangles up to `size` pixels large: points spread over each, close enough to leave no gap."""
    grid = np.linspace(0, 1, size + 1, dtype=np.float32)
    v, w = (part.ravel() for part in np.meshgrid(grid, grid))
    inside = v + w <= 1.001
    corners = np.stack((1 - v[inside] - w[inside], v[inside], w[inside]))
    at_x, at_y = (x @ corners).astype(np.int32), (y @ corners).astype(np.int32)
    depth = ((near @ corners + 200) * 160).astype(np.uint32)  # 16 bits hold 400 units
    ok = (at_x >= 0) & (at_x < width) & (at_y >= 0) & (at_y < height)
    value = depth << 16 | paint[:, None]
    np.maximum.at(top, (at_y * width + at_x)[ok], value[ok])


def ppm(pixels: np.ndarray) -> bytes:
    """The picture as a PPM file, which Tk reads."""
    return b"P6 %d %d 255\n" % (pixels.shape[1], pixels.shape[0]) + pixels.tobytes()
