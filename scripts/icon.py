"""Draw slsbPatcher's icon, a tag with a tick sewn on like a patch: slsbpatcher/icon.ico and icon.png.

    py scripts/icon.py    only after a change here (needs Pillow); the files are in the repo
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

FOLDER = Path(__file__).resolve().parent.parent / "slsbpatcher"
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
SIMPLE = 32  # up to this size: no stitches, and a larger tag
FULL = 1024  # drawn at this size and scaled down
PATCH, STITCH, TAG, TICK = "#8b7cf6", "#c9c1ff", "#ffffff", "#5d4bd0"  # the window's accent color, and shades of it


def line(draw: ImageDraw.ImageDraw, points, width: int, color: str) -> None:
    """A line with round ends and corners."""
    draw.line(points, fill=color, width=width, joint="curve")
    for x, y in points:
        draw.ellipse((x - width / 2, y - width / 2, x + width / 2, y + width / 2), fill=color)


def stitches(draw: ImageDraw.ImageDraw, inset: int, radius: int, count: int, width: int) -> None:
    """Dashes along a square with round corners."""
    near, far = inset + radius, FULL - inset - radius
    path = [(x + radius * math.cos(math.radians(start + turn)), y + radius * math.sin(math.radians(start + turn)))
            for x, y, start in ((far, near, -90), (far, far, 0), (near, far, 90), (near, near, 180)) for turn in range(0, 91, 3)]
    path.append(path[0])
    along = [0.0]
    for a, b in zip(path, path[1:]):
        along.append(along[-1] + math.dist(a, b))

    def at(distance: float) -> tuple[float, float]:
        i = min(max(j for j, d in enumerate(along) if d <= distance), len(path) - 2)
        t = (distance - along[i]) / (along[i + 1] - along[i])
        return path[i][0] + (path[i + 1][0] - path[i][0]) * t, path[i][1] + (path[i + 1][1] - path[i][1]) * t

    step = along[-1] / count
    for i in range(count):
        line(draw, [at((i + part) * step) for part in (0.22, 0.5, 0.78)], width, STITCH)


def tag(width: int, hole: int, tick: int) -> Image.Image:
    """A label with its hole at the top left, and an upright tick."""
    image = Image.new("RGBA", (FULL, FULL), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    corners = [(230, 512), (400, 290), (840, 290), (840, 734), (400, 734)]
    draw.polygon(corners, fill=TAG)
    line(draw, corners + corners[:2], 124, TAG)
    draw.ellipse((385 - hole, 512 - hole, 385 + hole, 512 + hole), fill=(0, 0, 0, 0))
    image = image.rotate(-45, resample=Image.Resampling.BICUBIC)
    line(ImageDraw.Draw(image), [(445, 585), (545, 685), (725, 475)], tick, TICK)
    image = image.crop(image.getbbox())
    return image.resize((width, round(width * image.height / image.width)), Image.Resampling.LANCZOS)


def icon(size: int) -> Image.Image:
    image = Image.new("RGBA", (FULL, FULL), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    if size <= SIMPLE:
        draw.rounded_rectangle((0, 0, FULL - 1, FULL - 1), 210, fill=PATCH)
        label = tag(800, 66, 112)
    else:
        draw.rounded_rectangle((32, 32, FULL - 33, FULL - 33), 212, fill=PATCH)
        stitches(draw, 114, 140, 20, 36)
        label = tag(620, 50, 84)
    image.alpha_composite(label, ((FULL - label.width) // 2, (FULL - label.height) // 2))
    return image.resize((size, size), Image.Resampling.LANCZOS)


if __name__ == "__main__":
    images = [icon(size) for size in SIZES]
    images[-1].save(FOLDER / "icon.ico", sizes=[(size, size) for size in SIZES], append_images=images[:-1])
    images[-1].save(FOLDER / "icon.png", optimize=True)
