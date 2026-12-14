"""Pixel-voxel figurines from pixel-art sprites: statues, or articulated figures with grip hands.

A front-facing sprite becomes a figure one voxel per pixel. Each pixel column is pushed back into a slab
whose depth grows with its distance from the silhouette's edge, so the body comes out rounded and the arms
and legs thinner, like a pillow. Colours are merged to a handful, each its own object in the 3MF; islands of
colour inside the figure (eyes, buttons, a muzzle) stay on the front, so the back of a head has no face.

A `Rig` cuts the sprite into parts, by rectangles of pixels and palette keys:
* a head on a neck swivel and arms on shoulder swivels: split snap pegs in sockets (`joints.snap_peg`),
  pressed together after printing and posed by friction;
* hands that are C-clips round the profile's bar (`joints.grip_clip`; 3.2 mm, the brick system's bar);
* props (a staff, a sword, a tray) lifted out of the sprite as separate accessories, each carrying that bar
  where the hand holds it, so any figure can hold any accessory. Props print lying on their flat backs.
Without a rig the sprite becomes a one-piece statue. A round base, with the name embossed round its front,
is added when asked, or when the figure would not stand on its own feet.

Printability is built in, not checked after:
* every pixel of a part lies in a k x k block of its pixels (k voxels >= the profile's min_wall), so antler
  tines and staffs one pixel wide are thickened to k;
* every column is at least k voxels deep and every depth terrace is k-open, so a ray cast inwards from any
  face of a part's voxels travels at least min_wall before it leaves (see `thinnest_wall`);
* joints are separated by moving parts apart (never by shaving them), by the profile's joint_clearance.

Axes: sprite x is +X, sprite rows run down -Z, depth is Y. The figure faces -Y.
"""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field

import numpy as np
from manifold3d import Manifold, OpType
from PIL import Image

from .geom import box, cylinder, place
from .joints import PEG_BULB, PEG_DIAMETER, PEG_LENGTH, grip_bar, grip_clip, snap_peg, snap_socket
from .checks import mesh_pieces, stability
from .profiles import FDM_04, Profile

BAR_REACH = 2.5  # how far an accessory's bar runs past the hand's ring, each way it may
SMOOTH_DETAIL_PX = 2  # at smooth = 1, front-only colour details (eyes) run this many voxels deeper

# --------------------------------------------------------------------------------------------- reading

_PALETTE_LINE = re.compile(r"^(\S)\s+(#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?|transparent)\b")


def _hex(c: str):
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in range(0, len(c), 2)) + ((255,) if len(c) == 6 else ())


def _read_palette(path: str, seen=None) -> dict:
    """Keys of a .px file's palette, its @palette imports first (base colours; variants ignored)."""
    seen = seen or set()
    path = os.path.abspath(path)
    if path in seen:
        return {}
    seen.add(path)
    pal = {}
    in_variant = False
    with open(path) as f:
        for line in f:
            s = line.rstrip("\n")
            if s.startswith("@palette"):
                pal.update(_read_palette(os.path.join(os.path.dirname(path), s.split(None, 1)[1].strip()), seen))
            elif s.startswith("@variant"):
                in_variant = True
            elif s.startswith("@frame"):
                in_variant = False
            elif not in_variant and (m := _PALETTE_LINE.match(s)):
                pal[m.group(1)] = None if m.group(2) == "transparent" else _hex(m.group(2))
    return pal


@dataclass
class Sprite:
    keys: np.ndarray  # (H, W) of str: the .px key of each pixel ('.' empty), or '#rrggbb' for a PNG
    palette: dict  # key -> (r, g, b, a) or None

    @property
    def rgba(self) -> np.ndarray:
        out = np.zeros(self.keys.shape + (4,), dtype=np.uint8)
        for k, c in self.palette.items():
            if c is not None:
                out[self.keys == k] = c
        return out


def load_px(path: str, frame: str | None = None) -> Sprite:
    """A .px sprite's frame (the first, or the one named). '.' is transparent."""
    pal = _read_palette(path)
    pal["."] = None
    frames, current = {}, None
    with open(path) as f:
        for line in f:
            s = line.rstrip("\n")
            if s.startswith("@frame"):
                current = frames.setdefault(s.split()[1], [])
            elif not s.strip() or s.startswith(("#", "@", "pxart ")) or _PALETTE_LINE.match(s):
                continue
            else:
                if current is None:
                    current = frames.setdefault(None, [])
                current.append(s)
    if not frames:
        raise ValueError(f"{path}: no grid")
    rows = frames[frame] if frame else next(iter(frames.values()))
    keys = np.array([list(r) for r in rows])
    missing = set(np.unique(keys)) - set(pal)
    if missing:
        raise ValueError(f"{path}: keys {''.join(sorted(missing))!r} are not in the palette")
    return Sprite(keys, pal)


def load_sprite(path: str, frame: str | None = None) -> Sprite:
    """A .px file, or a 1x PNG (its keys are then its colours, '#rrggbb')."""
    if path.endswith(".px"):
        return load_px(path, frame)
    a = np.asarray(Image.open(path).convert("RGBA"))
    keys = np.full(a.shape[:2], ".", dtype=object)
    pal = {".": None}
    for y, x in zip(*np.nonzero(a[..., 3] > 0)):
        k = "#%02x%02x%02x" % tuple(a[y, x, :3])
        keys[y, x] = k
        pal[k] = (*a[y, x, :3], 255)
    return Sprite(keys.astype(str), pal)


# --------------------------------------------------------------------------------------------- colours

def _lab(rgb) -> np.ndarray:
    c = np.asarray(rgb, dtype=float) / 255.0
    c = np.where(c > 0.04045, ((c + 0.055) / 1.055) ** 2.4, c / 12.92)
    xyz = c @ np.array([[0.4124, 0.2126, 0.0193], [0.3576, 0.7152, 0.1192], [0.1805, 0.0722, 0.9505]])
    xyz /= [0.9505, 1.0, 1.089]
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


def merge_colours(rgba: np.ndarray, n: int, keep=(), join=()) -> tuple[np.ndarray, list[str]]:
    """Merge a sprite's colours down to n, closest pairs first (in Lab, mildly weighted by pixel count, so a
    small but distinct colour such as an eye or a gold boss survives). Each group prints as its most used
    member, not an average, so the colours stay the art's own.

    keep: '#rrggbb' colours that must end up in different groups (they are never merged with each other).
    join: lists of '#rrggbb' colours that must share a group (merged first, whatever their distance).
    Returns (index grid, -1 for empty; list of '#RRGGBB', one per index)."""
    solid = rgba[..., 3] > 0
    cols, inv, counts = np.unique(rgba[solid][:, :3], axis=0, return_inverse=True, return_counts=True)
    hexes = ["#%02X%02X%02X" % tuple(c) for c in cols]
    groups = [{i} for i in range(len(cols))]
    pinned = [{hexes[i].upper()} & {k.upper() for k in keep} for i in range(len(cols))]
    lab = _lab(cols)

    def rep(g):
        return max(g, key=lambda i: counts[i])

    def merge(a, b):
        groups[a] |= groups[b]
        pinned[a] |= pinned[b]
        del groups[b], pinned[b]

    for js in join:
        idx = [i for i, h in enumerate(hexes) if h.upper() in {c.upper() for c in js}]
        for j in idx[1:]:
            a = next(k for k, g in enumerate(groups) if idx[0] in g)
            b = next(k for k, g in enumerate(groups) if j in g)
            if a != b:
                merge(a, b)
    while len(groups) > n:
        best = None
        for a in range(len(groups)):
            for b in range(a + 1, len(groups)):
                if pinned[a] and pinned[b]:
                    continue
                na, nb = sum(counts[i] for i in groups[a]), sum(counts[i] for i in groups[b])
                d = np.sum((lab[rep(groups[a])] - lab[rep(groups[b])]) ** 2)
                cost = d * (na * nb / (na + nb)) ** 0.35
                if best is None or cost < best[0]:
                    best = (cost, a, b)
        if best is None:
            break
        merge(best[1], best[2])
    groups.sort(key=lambda g: -sum(counts[i] for i in g))
    lut = np.empty(len(cols), dtype=int)
    for gi, g in enumerate(groups):
        lut[list(g)] = gi
    idx = np.full(solid.shape, -1, dtype=int)
    idx[solid] = lut[inv.ravel()]
    return idx, [hexes[rep(g)] for g in groups]


# --------------------------------------------------------------------------------------------- shape

def k_open(mask: np.ndarray, k: int) -> np.ndarray:
    """Morphological opening by a k x k square: the pixels that lie in some fully filled k x k block."""
    h, w = mask.shape
    out = np.zeros_like(mask)
    if h < k or w < k:
        return out
    # A block whose top-left is (y, x) is full if all k*k shifted masks agree there.
    full = np.ones((h - k + 1, w - k + 1), dtype=bool)
    for i in range(k):
        for j in range(k):
            full &= mask[i:h - k + 1 + i, j:w - k + 1 + j]
    for i in range(k):
        for j in range(k):
            out[i:h - k + 1 + i, j:w - k + 1 + j] |= full
    return out


def thicken(ids: np.ndarray, k: int, blocked: np.ndarray | None = None) -> np.ndarray:
    """Grow features thinner than k pixels (a one-pixel antler tine, a staff) until every filled pixel (id >=
    0) lies in a full k x k block. A thin pixel takes the neighbouring block that needs the fewest new
    pixels, and those take its id. Diagonal-only joins become face joins on the way, so a part stays one
    piece. Blocks may not grow into `blocked` pixels (another part); a pixel that cannot grow is dropped."""
    if blocked is None:
        blocked = np.zeros(ids.shape, bool)
    ids = np.pad(ids, k, constant_values=-1)
    blocked = np.pad(blocked, k, constant_values=True)  # never grow off the grid
    for _ in range(64):
        thin = (ids >= 0) & ~k_open(ids >= 0, k)
        if not thin.any():
            break
        for y, x in zip(*np.nonzero(thin)):
            if ids[y, x] < 0 or k_open(ids[y - k:y + k + 1, x - k:x + k + 1] >= 0, k)[k, k]:
                continue
            best = None
            for oy in range(k):
                for ox in range(k):
                    y0, x0 = y - oy, x - ox
                    if y0 < 0 or x0 < 0 or y0 + k > ids.shape[0] or x0 + k > ids.shape[1]:
                        continue
                    block = ids[y0:y0 + k, x0:x0 + k]
                    if (blocked[y0:y0 + k, x0:x0 + k] & (block < 0)).any():
                        continue
                    cost = (block < 0).sum()
                    if best is None or cost < best[0]:
                        best = (cost, y0, x0)
            if best is None:
                ids[y, x] = -1
                continue
            _, y0, x0 = best
            block = ids[y0:y0 + k, x0:x0 + k]
            block[block < 0] = ids[y, x]
    return ids[k:-k, k:-k]


def distance_inside(mask: np.ndarray) -> np.ndarray:
    """Euclidean-ish (3-4 chamfer) distance of each filled pixel from the nearest empty one, in pixels."""
    h, w = mask.shape
    inf = 10 ** 6
    d = np.where(mask, inf, 0).astype(np.int64)
    d = np.pad(d, 1, constant_values=0)
    for y in range(1, h + 1):
        for x in range(1, w + 1):
            if d[y, x]:
                d[y, x] = min(d[y, x], d[y - 1, x] + 3, d[y, x - 1] + 3, d[y - 1, x - 1] + 4, d[y - 1, x + 1] + 4)
    for y in range(h, 0, -1):
        for x in range(w, 0, -1):
            if d[y, x]:
                d[y, x] = min(d[y, x], d[y + 1, x] + 3, d[y, x + 1] + 3, d[y + 1, x + 1] + 4, d[y + 1, x - 1] + 4)
    return d[1:-1, 1:-1] / 3.0


def open_terraces(half: np.ndarray, mask: np.ndarray, k: int) -> np.ndarray:
    """Lower any column whose depth terrace {half >= L}, within mask, is thinner than k: no ledge or peak
    of the part is then narrower than k voxels."""
    half = half.copy()
    floor = max(1, math.ceil(k / 2))
    for level in range(int(half[mask].max(initial=0)), floor, -1):
        terrace = (half >= level) & mask
        half[terrace & ~k_open(terrace, k)] = level - 1
    return half


def depth_map(mask: np.ndarray, k: int, gain: float = 0.6, max_half: int = 8,
              foot_rows: int = 0, foot_half: int = 0) -> np.ndarray:
    """Half-depth of each pixel column in voxels: deeper further from the edge, at least ceil(k/2), and every
    terrace k-open. The bottom foot_rows rows are at least foot_half deep, so the feet are a footprint."""
    half_min = max(1, math.ceil(k / 2))
    dist = distance_inside(mask)
    half = np.where(mask, np.clip(np.round(half_min + gain * (dist - 1)), half_min, max_half), 0).astype(int)
    if foot_rows:
        rows = np.nonzero(mask.any(1))[0]
        bottom = rows.max()
        feet = np.zeros_like(mask)
        feet[bottom - foot_rows + 1:bottom + 1] = True
        half = np.where(feet & mask, np.maximum(half, foot_half), half)
    return open_terraces(half, mask, k)


def detail_fill(idx: np.ndarray, max_size: int) -> np.ndarray:
    """For colour islands inside the figure (eyes, buttons, a muzzle: at most max_size pixels, not touching
    the silhouette's edge), the colour that surrounds them most. Returns a grid of those fill colours (-1
    where a pixel is not in such an island)."""
    h, w = idx.shape
    fill = np.full_like(idx, -1)
    seen = np.zeros(idx.shape, dtype=bool)
    for sy in range(h):
        for sx in range(w):
            if seen[sy, sx] or idx[sy, sx] < 0:
                continue
            c, comp, stack, border = idx[sy, sx], [], [(sy, sx)], {}
            seen[sy, sx] = True
            while stack:
                y, x = stack.pop()
                comp.append((y, x))
                for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                    if not (0 <= ny < h and 0 <= nx < w):
                        border[-1] = border.get(-1, 0) + 1
                    elif idx[ny, nx] == c:
                        if not seen[ny, nx]:
                            seen[ny, nx] = True
                            stack.append((ny, nx))
                    else:
                        border[idx[ny, nx]] = border.get(idx[ny, nx], 0) + 1
            inner = {b: n for b, n in border.items() if b >= 0}
            # A detail sits inside the figure: small, and not on the silhouette's edge.
            if len(comp) <= max_size and -1 not in border and inner:
                around = max(inner, key=inner.get)
                for y, x in comp:
                    fill[y, x] = around
    return fill


def back_colours(idx: np.ndarray, max_size: int) -> np.ndarray:
    """The figure's colours as seen from behind: islands inside it are filled with the colour around them,
    repeatedly, so an eye inside a muzzle inside a head comes out as the head's fur."""
    back = idx.copy()
    for _ in range(8):
        fill = detail_fill(back, max_size)
        if not (fill >= 0).any():
            break
        back = np.where(fill >= 0, fill, back)
    return back


# --------------------------------------------------------------------------------------------- base text

# A 3x5 pixel font, rows top to bottom. Every glyph's strokes join face to face (no corner-only joins), so
# each prints as one piece at a cell of min_wall.
FONT_3x5 = {
    "A": ["111", "101", "111", "101", "101"], "B": ["110", "101", "111", "101", "111"],
    "C": ["111", "100", "100", "100", "111"], "D": ["110", "101", "101", "101", "111"],
    "E": ["111", "100", "111", "100", "111"], "F": ["111", "100", "111", "100", "100"],
    "G": ["111", "100", "101", "101", "111"], "H": ["101", "101", "111", "101", "101"],
    "I": ["111", "010", "010", "010", "111"], "J": ["001", "001", "001", "101", "111"],
    "K": ["101", "111", "110", "111", "101"], "L": ["100", "100", "100", "100", "111"],
    "M": ["101", "111", "111", "101", "101"], "N": ["111", "101", "101", "101", "101"],
    "O": ["111", "101", "101", "101", "111"], "P": ["111", "101", "111", "100", "100"],
    "Q": ["111", "101", "101", "111", "001"], "R": ["111", "101", "110", "111", "101"],
    "S": ["111", "100", "111", "001", "111"], "T": ["111", "010", "010", "010", "010"],
    "U": ["101", "101", "101", "101", "111"], "V": ["101", "101", "101", "111", "010"],
    "W": ["101", "101", "101", "111", "111"], "X": ["101", "111", "010", "111", "101"],
    "Y": ["101", "101", "111", "010", "010"], "Z": ["111", "001", "111", "100", "111"],
    " ": ["000"] * 5, "-": ["000", "000", "111", "000", "000"],
}


def _glyph(ch: str, cell: float, height: float) -> Manifold | None:
    rows = FONT_3x5.get(ch.upper())
    if rows is None:
        raise ValueError(f"no glyph for {ch!r}")
    cells = []
    for r, row in enumerate(rows):
        # Merge horizontal runs into one box each.
        x = 0
        while x < 3:
            if row[x] == "1":
                x1 = x
                while x1 < 3 and row[x1] == "1":
                    x1 += 1
                cells.append(box([(x1 - x) * cell, cell, height], center=False).translate([x * cell, (4 - r) * cell, 0]))
                x = x1
            else:
                x += 1
    if not cells:
        return None
    return Manifold.batch_boolean(cells, OpType.Add)


def arc_text(text: str, radius: float, cell: float, height: float, z: float) -> Manifold | None:
    """Text lying on a flat top at height z, centred on the front (-Y) of a circle of the given radius (its
    glyphs' baseline), tops towards the centre, read from the front."""
    pitch = 4 * cell  # 3-cell glyph and a 1-cell gap
    inner = radius - 5 * cell  # glyph tops are closest together: space them there
    step = pitch / inner
    parts = []
    for i, ch in enumerate(text):
        g = _glyph(ch, cell, height)
        if g is None:
            continue
        theta = -math.pi / 2 + (i - (len(text) - 1) / 2) * step
        # Local glyph frame: x along the tangent (increasing theta), y inwards towards the centre.
        t = np.array([-math.sin(theta), math.cos(theta)])
        n = -np.array([math.cos(theta), math.sin(theta)])
        g = g.translate([-1.5 * cell, 0, 0])  # centre the glyph on its x
        base = np.array([math.cos(theta), math.sin(theta)]) * radius
        m = np.array([[t[0], n[0], 0, base[0]], [t[1], n[1], 0, base[1]], [0, 0, 1, z]])
        parts.append(g.transform(m))
    return Manifold.batch_boolean(parts, OpType.Add) if parts else None


# --------------------------------------------------------------------------------------------- rig

@dataclass
class Region:
    """Pixels of a sprite: inside any of the rects (x0, y0, x1, y1, inclusive, in the sprite's own pixel
    coordinates) and, if keys is given, of one of those palette keys (a rect's own fifth item wins)."""
    rects: list
    keys: str | None = None

    def mask(self, sprite: Sprite) -> np.ndarray:
        m = np.zeros(sprite.keys.shape, bool)
        for r in self.rects:  # a rect may carry its own keys as a fifth item
            x0, y0, x1, y1 = r[:4]
            keys = r[4] if len(r) > 4 else self.keys
            rm = np.zeros_like(m)
            rm[max(y0, 0):y1 + 1, max(x0, 0):x1 + 1] = True
            if keys is not None:
                rm &= np.isin(sprite.keys, list(keys))
            m |= rm
        return m & (sprite.keys != ".")


@dataclass
class Grip:
    """A hand that grips the bar: a C-clip centred at (x, y) in sprite coordinates (pixel (i, j) covers
    [i, i+1) x [j, j+1)), axis vertical, mouth to the front. up/down: the bar may run on past the hand that
    way (the forearm is in the way above a hand that hangs down). forward: mm in front of the body's middle,
    for a hand that holds something in front of the figure (the body grows a wrist out to it)."""
    name: str
    x: float
    y: float
    up: bool = False
    down: bool = True
    forward: float = 0.0


@dataclass
class Arm:
    """An arm on a shoulder swivel. It is the region's pixels on its side of the vertical cut at x = cut
    (side 'left': x < cut, 'right': x >= cut); the swivel's axis runs along X at row shoulder_y."""
    name: str
    region: Region
    cut: int
    side: str
    shoulder_y: float
    grip: Grip | None = None


@dataclass
class Prop:
    """An accessory lifted out of the sprite, held by the named grips."""
    name: str
    region: Region
    held_by: list
    max_half: int = 2


@dataclass
class Rig:
    head: Region | None = None  # the head: these pixels above row neck_y, on a swivel
    neck_y: int | None = None
    neck_x: float | None = None  # the neck swivel's x (default: the middle of the head's bottom row)
    arms: list = field(default_factory=list)
    props: list = field(default_factory=list)
    grips: list = field(default_factory=list)  # hands fixed to the body
    fills: list = field(default_factory=list)  # [(Region, key)]: body pixels painted where a prop was lifted
    keep: str = ""  # palette keys whose colours must not merge with each other
    join: list = field(default_factory=list)  # strings of palette keys that must merge

    @staticmethod
    def from_dict(d: dict) -> "Rig":
        reg = lambda r: Region([tuple(x) for x in r["rects"]], r.get("keys")) if r else None  # noqa: E731
        grip = lambda g: Grip(**g) if g else None
        return Rig(head=reg(d.get("head")), neck_y=d.get("neck_y"), neck_x=d.get("neck_x"),
                   arms=[Arm(a["name"], reg(a["region"]), a["cut"], a["side"], a["shoulder_y"], grip(a.get("grip")))
                         for a in d.get("arms", [])],
                   props=[Prop(p["name"], reg(p["region"]), p["held_by"], p.get("max_half", 2)) for p in d.get("props", [])],
                   grips=[grip(g) for g in d.get("grips", [])],
                   fills=[(reg(r), k) for r, k in d.get("fills", [])],
                   keep=d.get("keep", ""), join=d.get("join", []))


# --------------------------------------------------------------------------------------------- figure

@dataclass
class Part:
    name: str
    kind: str  # body, head, arm, prop
    objects: list  # [(colour "#RRGGBB", Manifold)], disjoint, in assembled position
    voxels: np.ndarray  # occupancy (X, Y, Z) of its pixel voxels, for the wall check
    lying: bool = False  # prints lying on its back (props), else upright as assembled
    thinnest_mm: float | None = None  # measured on a smoothed surface (None: from the voxels)

    @property
    def solid(self) -> Manifold:
        """The part as one solid. Costly for a smoothed part: its colours meet on shared faces, and the
        union of Sister Mallow's body at --smooth 0.5 took over 12 GB. The checks and the plate use
        `volume`, `bounds` and `pieces` instead, which never union."""
        return Manifold.batch_boolean([m for _, m in self.objects], OpType.Add)

    def volume(self) -> float:
        """The part's volume, from its disjoint colour objects: no union (see `solid`)."""
        return sum(m.volume() for _, m in self.objects)

    def bounds(self, transform: np.ndarray | None = None) -> np.ndarray:
        """The part's box, [low, high], optionally after a 3x4 transform: no union (see `solid`)."""
        ms = [m.transform(transform) if transform is not None else m for _, m in self.objects]
        boxes = np.array([np.array(m.bounding_box()).reshape(2, 3) for m in ms])
        return np.array([boxes[:, 0].min(0), boxes[:, 1].max(0)])

    def pieces(self) -> int:
        """How many separate pieces the part prints as. Worked out on the colour objects' meshes, joined
        where they share a vertex position (colours cut from one smoothed surface share the vertices along
        their seam): no union, and no `Manifold.decompose`, which on a smoothed body took gigabytes. Colours
        that only touch face to face (a base disc under the feet) share no vertex, so when the meshes say
        more than one piece, the exact union has the last word."""
        n = mesh_pieces([m for _, m in self.objects])
        return n if n <= 1 else len(self.solid.decompose())

    def print_pose(self) -> np.ndarray:
        """The rotation that puts it in its print orientation (as a 3x4 matrix)."""
        if self.lying:  # back (+Y) down on the bed
            return np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0]], float)
        return np.hstack([np.eye(3), np.zeros((3, 1))])


@dataclass
class Figure:
    name: str
    pitch: float  # voxel size, mm
    k: int  # thinnest feature, voxels
    parts: list  # [Part]
    colours: list  # the merged colours, '#RRGGBB'
    base: bool
    notes: list = field(default_factory=list)  # what the build had to change, for the print notes
    smooth: float = 0.0  # 0: crisp pixel-voxels; up to 1: a soft, sculpted surface
    grips: dict = field(default_factory=dict)  # hand name -> {"centre": [x, y, z] of its ring, "part": its part}
    held: dict = field(default_factory=dict)  # prop name -> the hands holding it (move a prop to another
    # hand by the difference of the two rings' centres: every ring is vertical, every bar the same)
    joints: dict = field(default_factory=dict)  # swivel name -> {"socket", "peg": part names, "mouth", "axis"}
    lego: dict | None = None  # minifig mode: the sole's studs and the interface sizes

    @property
    def solids(self) -> list:
        """Every colour object of every part, in assembled position. They are disjoint, so the figure's
        volume, centre of mass and box are theirs together, with no union (see checks.stability)."""
        return [m for p in self.parts for _, m in p.objects]

    def bounds(self) -> np.ndarray:
        """The assembled figure's bounding box, [[x, y, z] low, [x, y, z] high], without a union."""
        boxes = np.array([np.array(s.bounding_box()).reshape(2, 3) for s in self.solids])
        return np.array([boxes[:, 0].min(0), boxes[:, 1].max(0)])

    @property
    def assembled(self) -> Manifold:
        return Manifold.batch_boolean([p.solid for p in self.parts], OpType.Add)

    def objects(self):
        """(object name, Manifold, colour, part name) in assembled position."""
        out = []
        for p in self.parts:
            for i, (c, m) in enumerate(p.objects):
                out.append((f"{self.name}-{p.name}-{i}", m, c, p.name))
        return out

    def plate(self, gap: float = 5.0, width: float = 180.0):
        """The parts laid out to print, each in its print orientation, in rows across the bed."""
        out, x, y, row = [], 0.0, 0.0, 0.0
        for p in sorted(self.parts, key=lambda p: -p.volume()):
            pose = p.print_pose()
            objs = [(c, m.transform(pose)) for c, m in p.objects]
            lo, hi = p.bounds(pose)
            if x and x + hi[0] - lo[0] > width:
                x, y, row = 0.0, y + row + gap, 0.0
            for i, (c, m) in enumerate(objs):
                out.append((f"{self.name}-{p.name}-{i}", m.translate([x - lo[0], y - lo[1], -lo[2]]), c, p.name))
            x += hi[0] - lo[0] + gap
            row = max(row, hi[1] - lo[1])
        return out


def occupancy(front: np.ndarray, back: np.ndarray) -> np.ndarray:
    """Voxel occupancy (X, Y, Z) of columns running from -front to +back voxels in Y (rows top to bottom
    in the grids; Z up in the result)."""
    f, b = int(front.max(initial=0)), int(back.max(initial=0))
    ys = np.arange(-f, b) + 0.5
    occ = (ys[None, :, None] > -front.T[:, None, ::-1]) & (ys[None, :, None] < back.T[:, None, ::-1])
    return occ


def thinnest_wall(occ: np.ndarray) -> int:
    """The shortest run, in voxels, from any boundary face straight inwards to the opposite face: the wall
    thickness a slicer's ray test would measure on this voxel solid."""
    best = 10 ** 9
    for axis in range(3):
        a = np.moveaxis(occ, axis, -1)
        d = np.diff(np.pad(a, [(0, 0), (0, 0), (1, 1)]).astype(np.int8), axis=-1)
        starts, ends = np.argwhere(d == 1), np.argwhere(d == -1)
        if len(starts):
            best = min(best, int((ends[:, -1] - starts[:, -1]).min()))
    return best


def overhang_area(occ: np.ndarray, pitch: float, lying: bool = False) -> float:
    """mm2 of downward faces off the bed with nothing below them, nor below a side neighbour (the 45 degree
    rule): roughly where a slicer would put support. lying: printed on its back (+Y down)."""
    if lying:
        occ = np.moveaxis(occ[:, ::-1, :], 1, 2)  # +Y becomes down
    below = np.zeros_like(occ)
    below[:, :, 1:] = occ[:, :, :-1]
    exposed = occ & ~below
    exposed[:, :, 0] = False
    ok = np.zeros_like(occ)
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        ok |= np.roll(below, (dx, dy), axis=(0, 1))
    return float((exposed & ~ok).sum()) * pitch * pitch


def _columns(idx, front, back, fill, small, x0, zt0, pitch, y0=0.0, extra=0):
    """Boxes for pixel columns, merged along rows: {colour index: [Manifold]}. A column runs from -front to
    +back voxels (plus y0 mm). Where fill >= 0 the column is its own colour only at the front (one voxel
    for a small detail, else the front half) and the fill colour behind. extra: voxels more of the front
    colour behind that (for a smoothed surface, which may sink below the voxels' front face)."""
    h, w = idx.shape
    out = {}
    for y in range(h):
        x = 0
        while x < w:
            if idx[y, x] < 0:
                x += 1
                continue
            key = (front[y, x], back[y, x], idx[y, x], fill[y, x], small[y, x])
            x1 = x
            while x1 < w and (front[y, x1], back[y, x1], idx[y, x1], fill[y, x1], small[y, x1]) == key:
                x1 += 1
            f, b, c, behind, tiny = key
            depth = f + b
            n = depth if behind < 0 else (1 if tiny else max(1, f))
            if extra and n < depth:
                n = min(depth, n + extra)
            z = zt0 - (y + 1) * pitch
            xm, wm = x0 + x * pitch, (x1 - x) * pitch
            out.setdefault(c, []).append(box([wm, n * pitch, pitch], center=False).translate([xm, y0 - f * pitch, z]))
            if n < depth:
                out.setdefault(behind, []).append(box([wm, (depth - n) * pitch, pitch], center=False)
                                                  .translate([xm, y0 + (n - f) * pitch, z]))
            x = x1
    return out


def _colour_grid(idx, front, back, fill, small, extra=0) -> np.ndarray:
    """The colour index of every voxel (X, Y, Z), laid out as `occupancy` lays them out, -1 where empty: the
    same colouring `_columns` builds as boxes."""
    F, B = int(front.max(initial=0)), int(back.max(initial=0))
    yv = np.arange(-F, B)[None, None, :]  # each voxel's low face, in voxels
    f, b = front[..., None], back[..., None]
    depth = f + b
    n = np.where(fill[..., None] < 0, depth, np.where(small[..., None], 1, np.maximum(1, f)))
    if extra:
        n = np.where(n < depth, np.minimum(depth, n + extra), n)
    occ = (idx[..., None] >= 0) & (yv >= -f) & (yv < b)
    lab = np.where(yv < -f + n, idx[..., None], fill[..., None])
    lab = np.where(occ, lab, -1)  # (H, W, Y)
    return np.transpose(lab, (1, 2, 0))[:, :, ::-1]


def _smooth_part(objs: dict, labels: np.ndarray, origin, pitch: float, smooth: float, min_wall: float,
                 min_feature: float, bed: str, keep: list | None = None) -> tuple[dict, float]:
    """A part's colour objects, smoothed: the voxels' surface blurred (`smooth.smooth_solid`), each colour
    keeping its own voxels and the new surface nearest them. keep: zones (round a joint's socket or a peg's
    root) where the voxels stay, so smoothing never thins the wall round a joint. Returns (objects, thinnest
    feature in mm)."""
    from . import smooth as sm

    occ = labels >= 0
    nz = np.argwhere(occ)
    lo, hi = nz.min(0), nz.max(0) + 1
    occ = occ[lo[0]:hi[0], lo[1]:hi[1], lo[2]:hi[2]]
    lab = labels[lo[0]:hi[0], lo[1]:hi[1], lo[2]:hi[2]]
    org = np.asarray(origin, float) + lo * pitch
    solid, info = sm.smooth_solid(occ, org, pitch, smooth, min_feature, bed)
    sub, pad, cell = info["sub"], info["pad"], info["cell"]
    fine = np.pad(lab.repeat(sub, 0).repeat(sub, 1).repeat(sub, 2), pad, constant_values=-1)
    near = info["field"] < 1.0  # every grid point within a cell of the new surface, or inside it
    spread = sm.nearest_labels(fine, pad)
    corner = info["grid_origin"] - cell / 2
    regions = {}
    for c in objs:
        boxes = sm.runs_to_boxes(near & (fine < 0) & (spread == c), corner, cell)
        zone = objs[c]
        if boxes:
            zone = zone + Manifold.batch_boolean(boxes, OpType.Add)
        regions[c] = solid ^ zone
    dominant = max(regions, key=lambda c: regions[c].volume())
    others = [m for c, m in regions.items() if c != dominant and not m.is_empty()]
    regions[dominant] = solid - Manifold.batch_boolean(others, OpType.Add) if others else solid
    if keep:
        kz = Manifold.batch_boolean(keep, OpType.Add)
        regions = {c: (regions[c] - kz) + (objs[c] ^ kz) for c in regions}
    # The thinnest feature of the new surface, above the bed (the grid below it is the mirror image).
    inside = info["field"] < 0
    if bed == "z-":
        inside = inside[:, :, pad:]
    elif bed == "y+":
        inside = inside[:, :pad + occ.shape[1] * sub, :]
    # (Measured on the sampling grid, so to within a cell or two: the voxels themselves measure min_feature
    # less about a cell.)
    levels = sorted({round(min_wall * 0.75, 2), min_wall, round(max(min_wall, min_feature - 2 * cell), 2)})
    thin = sm.thinnest_feature(inside, cell, levels=levels)
    return {c: m for c, m in regions.items() if not m.is_empty()}, thin


def _paint(objects: dict, add: Manifold, colour: int) -> dict:
    """Add a solid in one colour: it takes its space from the other colours."""
    out = {c: m - add for c, m in objects.items() if c != colour}
    out[colour] = (objects[colour] + add) if colour in objects else add
    return out


def _cut(objects: dict, cavity: Manifold) -> dict:
    return {c: m - cavity for c, m in objects.items()}


def build_figure(sprite: Sprite, name: str, rig: Rig | None = None, height_mm: float = 60.0, colours: int = 6,
                 profile: Profile = FDM_04, base: bool | None = None, label: str | None = None,
                 depth_gain: float = 0.6, max_half: int = 8, detail_px: int = 6, face_px: int = 60,
                 grip_height: float = 4.0, base_height: float = 3.0, min_margin: float = 1.5,
                 min_feature: float = 0.0, smooth: float = 0.0, lego: str | None = None) -> Figure:
    """A figure from a front-facing sprite. height_mm is the figure's own height, its feet to its top; a base
    adds base_height under it. base=None adds one only if the figure would not stand without it (its centre
    of mass at least min_margin mm inside its footprint). min_feature (mm) thickens thin parts beyond the
    profile's min_wall, for a sturdier figure. smooth (0 to 1) softens the pixel-voxels into a sculpted
    surface: 0 is crisp voxels exactly, 1 a soft toy. Joints, sockets, grip rings and bars, and the base are
    never smoothed (see `smooth.py`).

    lego='minifig' fits the figure to the minifig system: hands sized to the 3.18 mm bar of minifig equipment
    (and props carrying that bar, so a minifig can hold them), and the feet on a sole one stud deep and two
    wide with anti-stud holes, so it stands on studs where a minifig stands. The sole replaces the round base.
    `figure_from_file` then makes it minifig height (profile.minifig_height) unless given a height."""
    if not 0.0 <= smooth <= 1.0:
        raise ValueError(f"smooth is from 0 to 1, not {smooth}")
    if lego not in (None, "minifig"):
        raise ValueError(f"lego is 'minifig' or None, not {lego!r}")
    if lego:
        profile = profile.tuned(pin_diameter=profile.lego_bar, grip_fit=profile.lego_grip_fit)
        height_mm -= profile.plate_height  # the sole is part of a minifig's height
    rig = rig or Rig()
    notes = []
    keys = sprite.keys
    filled = keys != "."
    ys, xs = np.nonzero(filled)
    top, bottom, left = ys.min(), ys.max() + 1, xs.min()
    pitch = height_mm / (bottom - top)
    k = max(1, math.ceil(max(profile.min_wall, min_feature) / pitch - 1e-9))
    g = profile.joint_clearance
    X = lambda sx: (sx - left) * pitch  # sprite x (continuous) to mm
    Z = lambda sy: (bottom - sy) * pitch  # sprite y (continuous) to mm, feet at 0

    # Colours, merged across the whole sprite so every part shares the palette.
    pal_hex = lambda ks: ["#%02X%02X%02X" % tuple(sprite.palette[c][:3]) for c in ks if sprite.palette.get(c)]
    idx_all, hexes = merge_colours(sprite.rgba, colours, keep=pal_hex(rig.keep), join=[pal_hex(j) for j in rig.join])

    # Parts: props first (they win their pixels), then arms, the head, and the body is the rest.
    owner = np.full(keys.shape, -1)
    owner[filled] = 0
    names = ["body"]
    for p in rig.props:
        names.append(p.name)
        owner[p.region.mask(sprite) & (owner == 0)] = len(names) - 1
    for a in rig.arms:
        names.append(a.name)
        side = np.zeros(keys.shape, bool)
        if a.side == "left":
            side[:, :a.cut] = True
        else:
            side[:, a.cut:] = True
        owner[a.region.mask(sprite) & side & (owner == 0)] = len(names) - 1
    if rig.head is not None:
        names.append("head")
        above = np.zeros(keys.shape, bool)
        above[:rig.neck_y] = True
        owner[rig.head.mask(sprite) & above & (owner == 0)] = len(names) - 1
    idx = np.where(filled, idx_all, -1)
    # Where a prop was lifted from in front of the body, the body is painted in behind it.
    behind = np.full(keys.shape, -1)
    prop_labels = [i for i, n in enumerate(names) if n in {p.name for p in rig.props}]
    for region, key in rig.fills:
        rm = np.zeros(keys.shape, bool)
        for r in region.rects:
            rm[r[1]:r[3] + 1, r[0]:r[2] + 1] = True
        rm &= np.isin(owner, prop_labels)
        behind[rm] = int(idx_all[keys == key][0])
    behind_mask = behind >= 0

    # Each part on its own grid, thickened where thin (never into another part's pixels).
    part_ids = {}
    occupied = filled.copy() | behind_mask
    for i, n in enumerate(names):
        own = owner == i
        ids = np.where(own, idx, -1)
        if n == "body":
            ids = np.where(behind_mask, behind, ids)
            own = own | behind_mask
        before = int(own.sum())
        ids = thicken(ids, k, blocked=occupied & ~own)
        occupied |= ids >= 0
        part_ids[n] = ids
        if (ids >= 0).sum() != before:
            notes.append(f"{n}: {int((ids >= 0).sum()) - before:+d} px to make every feature at least {k} px")

    # Depth: the figure's own parts share one pillow (so the cuts between them line up); props get their own.
    is_prop = {p.name for p in rig.props}
    body_mask = np.zeros(keys.shape, bool)
    for n, ids in part_ids.items():
        if n not in is_prop:
            body_mask |= ids >= 0
    foot_half = max(math.ceil(3.0 / pitch), math.ceil(k / 2))
    half_all = depth_map(body_mask, k, depth_gain, max_half, foot_rows=2, foot_half=foot_half)
    body_idx = np.full(keys.shape, -1)
    for n, ids in part_ids.items():
        if n not in is_prop:
            body_idx = np.where(ids >= 0, ids, body_idx)
    small_all = detail_fill(body_idx, detail_px)
    back_all = back_colours(body_idx, face_px)

    # Where the swivels go, smoothing must not thin the part: these zones keep their voxels (see _smooth_part).
    bosses = {}
    if smooth > 0:
        wall = profile.min_wall + 0.2
        r_sock = PEG_DIAMETER / 2 + PEG_BULB + 0.15 + profile.xy_compensation + wall
        depth_sock = PEG_LENGTH + 0.3 + wall

        def zone(at, axis, length, radius):
            z_ = np.asarray(axis, float)
            x_ = np.cross(z_, [0, 1, 0] if abs(z_[1]) < 0.9 else [1, 0, 0])
            x_ /= np.linalg.norm(x_)
            return place(cylinder(length, radius, segments=48), np.column_stack([x_, np.cross(z_, x_), z_]), at)

        for a in rig.arms:
            sign = -1.0 if a.side == "right" else 1.0
            at = [X(a.cut), 0.0, Z(a.shoulder_y)]
            bosses.setdefault("body", []).append(zone(at, [sign, 0, 0], depth_sock, r_sock))
            bosses.setdefault(a.name, []).append(zone(at, [-sign, 0, 0], 0.6 + wall, PEG_DIAMETER / 2 + wall))
        if rig.head is not None and "head" in part_ids:
            hb = part_ids["head"] >= 0
            cols_ = np.nonzero(hb[np.nonzero(hb.any(1))[0].max()])[0]
            nx_ = rig.neck_x if rig.neck_x is not None else (cols_.min() + cols_.max() + 1) / 2
            at = [X(nx_), 0.0, Z(rig.neck_y)]
            bosses.setdefault("head", []).append(zone(at, [0, 0, 1], depth_sock, r_sock))
            bosses.setdefault("body", []).append(zone(at, [0, 0, -1], 0.6 + wall, PEG_DIAMETER / 2 + wall))

    parts = {}
    voxels = {}
    thinnest = {}
    for n, ids in part_ids.items():
        own = ids >= 0
        if n in is_prop:
            prop = next(p for p in rig.props if p.name == n)
            half = depth_map(own, k, 0.5, prop.max_half)
            front, back_ = 2 * half, np.zeros_like(half)
            fill = np.full(ids.shape, -1)
            small = np.full(ids.shape, -1)
            y0 = profile.pin_diameter / 2 - 0.3  # the back plane, level with the bar's flat
        else:
            half = open_terraces(np.where(own, half_all, 0), own, k)
            front = back_ = half
            fill = np.where(own & (back_all != ids), back_all, -1)
            small = np.where(own, small_all, -1)
            y0 = 0.0
        extra = int(math.ceil(smooth * SMOOTH_DETAIL_PX)) if smooth > 0 else 0
        cols = _columns(ids, front, back_, fill, small >= 0, X(0), Z(0), pitch, y0, extra)
        parts[n] = {c: Manifold.batch_boolean(bs, OpType.Add) for c, bs in cols.items()}
        voxels[n] = occupancy(np.where(own, front, 0), np.where(own, back_, 0))
        if smooth > 0:
            fr, bk = np.where(own, front, 0), np.where(own, back_, 0)
            labels = _colour_grid(ids, fr, bk, fill, small >= 0, extra)
            origin = (X(0), y0 - int(fr.max(initial=0)) * pitch, Z(keys.shape[0]))
            parts[n], thinnest[n] = _smooth_part(parts[n], labels, origin, pitch, smooth, profile.min_wall,
                                                 k * pitch, "y+" if n in is_prop else "z-", bosses.get(n))

    def colour_at(n, sx, sy, r_px=3):
        ids = part_ids[n]
        y, x = int(sy), int(sx)
        win = ids[max(y - r_px, 0):y + r_px + 1, max(x - r_px, 0):x + r_px + 1]
        win = win[win >= 0]
        if len(win):
            return int(np.bincount(win).argmax())
        v = ids[ids >= 0]
        return int(np.bincount(v).argmax())

    # Shoulders: the arm moves out by the clearance; its peg crosses the gap into a socket in the body.
    offsets = {n: np.zeros(3) for n in parts}
    joints = {}  # part name -> its swivel: the socket's mouth (assembled), the axis into the socket
    for a in rig.arms:
        sign = -1.0 if a.side == "right" else 1.0  # direction from the arm into the body
        offsets[a.name] = np.array([-sign * g, 0, 0])
        face = X(a.cut) - sign * g  # the arm's inner face, once moved out
        z = Z(a.shoulder_y)
        # The peg's own +Z runs into the body, its X (the socket's teardrop tip) points up: a rotation whose
        # columns are the images of the local x, y and z axes.
        rot = np.column_stack([[0, 0, 1], [0, -sign, 0], [sign, 0, 0]])
        at = lambda m, d: m.translate([0, 0, -d]).transform(np.hstack([rot, [[face], [0], [z]]]))  # noqa: E731
        peg = at(snap_peg(PEG_LENGTH + 0.6, PEG_DIAMETER, profile), 0.6)  # rooted 0.6 mm into the arm
        sock = at(snap_socket(PEG_LENGTH, PEG_DIAMETER, profile), 0.0)
        parts[a.name] = _paint(parts[a.name], peg.translate(-offsets[a.name]), colour_at(a.name, a.cut - (1 if sign > 0 else -1) * 1, a.shoulder_y))
        parts["body"] = _cut(parts["body"], sock)
        joints[a.name] = {"socket": "body", "peg": a.name, "mouth": [face, 0.0, z], "axis": [sign, 0.0, 0.0]}

    # Neck: the head moves up by the clearance; a peg on the body's top, a socket in the head.
    if rig.head is not None:
        offsets["head"] = np.array([0, 0, g])
        hb = part_ids["head"] >= 0
        bottom_row = np.nonzero(hb.any(1))[0].max()
        cols = np.nonzero(hb[bottom_row])[0]
        nx = rig.neck_x if rig.neck_x is not None else (cols.min() + cols.max() + 1) / 2
        zn = Z(rig.neck_y)
        peg = snap_peg(PEG_LENGTH + g + 0.6, PEG_DIAMETER, profile).rotate([0, 0, 90]).translate([X(nx), 0, zn - 0.6])
        sock = snap_socket(PEG_LENGTH, PEG_DIAMETER, profile, teardrop=False).translate([X(nx), 0, zn])  # head coords
        parts["body"] = _paint(parts["body"], peg, colour_at("body", nx, rig.neck_y + 1))
        parts["head"] = _cut(parts["head"], sock)
        joints["head"] = {"socket": "head", "peg": "body", "mouth": [X(nx), 0.0, zn + g], "axis": [0.0, 0.0, 1.0]}

    # Hands: C-clips. A hand on an arm is moved, if needed, so its ring clears the body by the clearance.
    grips = {}
    for holder, gp in [(a.name, a.grip) for a in rig.arms if a.grip] + [("body", gp) for gp in rig.grips]:
        ring, cav, ro = grip_clip(grip_height, profile, up=gp.up, down=gp.down, reach=BAR_REACH + 0.5)
        cx = gp.x
        arm = next((a for a in rig.arms if a.name == holder), None)
        if arm is not None:
            lim = arm.cut - ro / pitch if arm.side == "left" else arm.cut + ro / pitch
            if (arm.side == "left" and cx > lim) or (arm.side == "right" and cx < lim):
                notes.append(f"{gp.name}: hand moved {abs(lim - cx) * pitch:.1f} mm out so it clears the body")
                cx = lim
        centre = np.array([X(cx), -gp.forward, Z(gp.y)])
        colour = colour_at(holder, gp.x, gp.y)
        zone = cylinder(grip_height, ro, segments=64).translate([0, 0, -grip_height / 2])
        objs = _cut(parts[holder], zone.translate(centre))
        if gp.forward > 0:  # a wrist from the body's middle out to the ring
            wrist = box([2 * ro, gp.forward, grip_height], center=False).translate([centre[0] - ro, -gp.forward, centre[2] - grip_height / 2])
            objs = _paint(objs, wrist, colour)
        objs = _paint(objs, ring.translate(centre), colour)
        parts[holder] = _cut(objs, cav.translate(centre))
        grips[gp.name] = (centre + offsets[holder], gp, ro, holder)  # where the ring is, assembled

    # Props stay where the sprite drew them, moving only as their hand's arm does (out by the clearance) or
    # forward with hands held in front. Each gets the bar where its hand's ring is, is cleared round the
    # ring, and keeps only what the bar holds.
    for p in rig.props:
        objs = parts[p.name]
        bars = []
        first = grips[p.held_by[0]]
        move = offsets[first[3]] + [0, -first[1].forward, 0]
        for gname in p.held_by:
            world, gp, ro, _ = grips[gname]
            at = world - move  # the ring, in the prop's own coordinates
            c = g + 0.1
            zone = cylinder(grip_height + 2 * c, ro + c, segments=64).translate(at - [0, 0, grip_height / 2 + c])
            objs = _cut(objs, zone)
            lo = -grip_height / 2 - (BAR_REACH if gp.down else 0.0)
            hi = grip_height / 2 + (BAR_REACH if gp.up else 0.0)
            bars.append(grip_bar(hi - lo, profile).translate(at + [0, 0, (lo + hi) / 2]))
        solid = Manifold.batch_boolean(list(objs.values()), OpType.Add)
        keep, dropped = [], 0.0
        for piece in solid.decompose():
            if any((piece ^ b).volume() > 1e-6 for b in bars):
                keep.append(piece)
            else:
                dropped += piece.volume()
        if dropped:
            notes.append(f"{p.name}: dropped {dropped:.0f} mm3 that the bar doesn't reach")
        kept = Manifold.batch_boolean(keep, OpType.Add) if keep else Manifold()
        objs = {c: m ^ kept for c, m in objs.items()}
        bar_colour = max(objs, key=lambda c: objs[c].volume())
        for b in bars:
            objs = _paint(objs, b, bar_colour)
        parts[p.name] = objs
        offsets[p.name] = move

    # Booleans on a smoothed surface can leave flat, zero-volume slivers where faces meet: not material.
    def unsliver(n):
        parts[n] = {c: Manifold.batch_boolean([q for q in m.decompose() if q.volume() > 1e-3] or [Manifold()],
                                              OpType.Add) for c, m in parts[n].items()}

    if smooth > 0:
        for n in names:
            unsliver(n)

    # A part cut from the sprite can leave a few loose pixels (a sliver beside a lifted prop): keep the
    # largest piece and drop crumbs, saying so. A piece over a tenth of the part is kept (and fails checks).
    for n in names:
        if n in is_prop:
            continue
        solid = Manifold.batch_boolean(list(parts[n].values()), OpType.Add)
        pieces = sorted(solid.decompose(), key=lambda m: -m.volume())
        crumbs = [q for q in pieces[1:] if q.volume() < 0.1 * solid.volume()]
        if crumbs:
            gone = Manifold.batch_boolean(crumbs, OpType.Add)
            parts[n] = {c: m - gone for c, m in parts[n].items()}
            notes.append(f"{n}: dropped {len(crumbs)} loose crumb(s), {gone.volume():.0f} mm3")
        if len(pieces) - len(crumbs) > 1:
            notes.append(f"WARNING {n}: in {len(pieces) - len(crumbs)} pieces (a grip's bar cut through it? "
                         f"check the rig)")

    # A part moved away (a head lifted by the clearance) must not run into the body above it (a tail over
    # an ear): the body gives way. (Smoothed parts are dense meshes: evaluate each colour first, since one
    # boolean over all their pending operations at once can run out of memory.)
    if smooth > 0:
        for objs in parts.values():
            for m in objs.values():
                m.num_tri()
    for n in names:
        if n != "body" and n not in is_prop:
            moved = Manifold.batch_boolean(list(parts[n].values()), OpType.Add).translate(offsets[n])
            if smooth > 0:  # cut only the overlap, if any: a smoothed part is a dense mesh
                moved = Manifold.batch_boolean(list(parts["body"].values()), OpType.Add) ^ moved
                if moved.volume() < 1e-6:
                    continue
            parts["body"] = _cut(parts["body"], moved)

    # Assemble: move parts by their offsets, drop empty colour objects.
    built = []
    for n in names:
        objs = [(hexes[c], m.translate(offsets[n])) for c, m in sorted(parts[n].items()) if not m.is_empty()]
        kind = "prop" if n in is_prop else ("body" if n == "body" else ("head" if n == "head" else "arm"))
        built.append(Part(n, kind, objs, voxels[n], lying=n in is_prop, thinnest_mm=thinnest.get(n)))
    fig = Figure(name, pitch, k, built, hexes, base=False, notes=notes, smooth=smooth,
                 grips={n: {"centre": [float(v) for v in c], "part": h} for n, (c, _, _, h) in grips.items()},
                 held={p.name: list(p.held_by) for p in rig.props}, joints=joints)

    if lego:
        fig.lego = _minifig_sole(fig, built, part_ids, hexes, profile, colour_at)
        return fig

    # A base, if asked or needed: the body stands on it.
    stands, margin = stability(fig.solids)
    if base or (base is None and (not stands or margin < min_margin)):
        if base is None:
            notes.append(f"base added: on its own feet its centre of mass is {margin:.1f} mm inside the footprint")
        lo, hi = fig.bounds()
        cx = (lo[0] + hi[0]) / 2
        text_band = 5 * profile.min_wall + 2.0 if label else 0.0
        radius = max((hi[0] - lo[0]) / 2 * 0.75, max(-lo[1], hi[1]) + text_band + 1.5, 14.0)
        disc = cylinder(base_height, radius, segments=96).translate([cx, -text_band / 2, -base_height])
        dark = int(np.argmin([_lab(_hex(c)[:3])[0] for c in hexes]))
        light = int(np.argmax([_lab(_hex(c)[:3])[0] for c in hexes]))
        body = next(p for p in built if p.name == "body")
        body.objects.append((hexes[dark], disc))
        if label:
            body.objects.append((hexes[light], arc_text(label, radius - 1.2, profile.min_wall, 0.6, 0.0)
                                 .translate([cx, -text_band / 2, 0])))
        for p in built:
            p.objects = [(c, m.translate([0, text_band / 2, base_height])) for c, m in p.objects]
        for gr in fig.grips.values():
            gr["centre"] = [gr["centre"][0], gr["centre"][1] + text_band / 2, gr["centre"][2] + base_height]
        for j in fig.joints.values():
            j["mouth"] = [j["mouth"][0], j["mouth"][1] + text_band / 2, j["mouth"][2] + base_height]
        fig.base = True
    return fig


def _minifig_sole(fig: Figure, built: list, part_ids: dict, hexes: list, profile: Profile, colour_at) -> dict:
    """Stand the figure on a sole of whole studs (two wide and one deep, like a minifig's legs, or more if its
    feet are bigger), a plate tall, with an anti-stud hole under every stud position. Everything moves up by
    the sole's height. Returns where the holes are (assembled, z = 0 at the sole's underside)."""
    p = profile
    body = next(q for q in built if q.name == "body")
    feet = body.solid ^ box([1e4, 1e4, 0.5], center=False).translate([-5e3, -5e3, 0.0])
    lo, hi = np.array(feet.bounding_box()).reshape(2, 3)
    nx = max(2, math.ceil((hi[0] - lo[0] + 2 * p.side_gap) / p.pitch - 1e-6))
    ny = max(1, math.ceil((hi[1] - lo[1] + 2 * p.side_gap) / p.pitch - 1e-6))
    cx, cy = (lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2
    ox, oy, h = nx * p.pitch - 2 * p.side_gap, ny * p.pitch - 2 * p.side_gap, p.plate_height
    sole = box([ox, oy, h], center=False).translate([cx - ox / 2, cy - oy / 2, -h])
    hole_r = p.stud_diameter / 2 + p.anti_stud_fit + p.xy_compensation
    depth = p.stud_height + 0.2
    studs = []
    for i in range(nx):
        for j in range(ny):
            x, y = cx + (i + 0.5 - nx / 2) * p.pitch, cy + (j + 0.5 - ny / 2) * p.pitch
            sole -= cylinder(depth + 0.01, hole_r, segments=64).translate([x, y, -h - 0.01])
            studs.append([float(x), float(y + 0.0)])
    ids = part_ids["body"]
    bottom = np.nonzero((ids >= 0).any(1))[0].max()
    xs = np.nonzero(ids[bottom] >= 0)[0]
    colour = colour_at("body", (xs.min() + xs.max() + 1) / 2, bottom)
    body.objects.append((hexes[colour], sole))
    for q in built:
        q.objects = [(c, m.translate([0, 0, h])) for c, m in q.objects]
    for gr in fig.grips.values():
        gr["centre"] = [gr["centre"][0], gr["centre"][1], gr["centre"][2] + h]
    for j in fig.joints.values():
        j["mouth"] = [j["mouth"][0], j["mouth"][1], j["mouth"][2] + h]
    fig.notes.append(f"lego minifig: sole {nx}x{ny} studs, {'a minifig footprint' if (nx, ny) == (2, 1) else 'wider than a minifig'}"
                     f"; hands and bars for the {p.pin_diameter} mm bar")
    return {"kind": "minifig", "sole_studs": [nx, ny], "studs": studs, "hole_diameter": round(2 * hole_r, 3),
            "hole_depth": round(depth, 3), "bar": p.pin_diameter, "sole_height": h}


BUILD_KEYS = ("height_mm", "colours", "label", "base", "min_feature", "depth_gain", "max_half", "grip_height",
              "smooth")


def figure_from_file(path: str, name: str | None = None, frame: str | None = None, rig: str | dict | None = None,
                     **kw) -> Figure:
    """A figure from a sprite file. rig: a Rig, a rig dict, or the path of a rig JSON file, whose build
    settings (height_mm, colours, label, ...) are defaults that kw overrides."""
    settings = {}
    if isinstance(rig, str):
        with open(rig) as f:
            rig = json.load(f)
    if isinstance(rig, dict):
        settings = {k: rig[k] for k in BUILD_KEYS if k in rig}
        name = name or rig.get("name")
        rig = Rig.from_dict(rig)
    if kw.get("lego"):  # a minifig is minifig height, whatever the rig's own height for a display figure
        settings.pop("height_mm", None)
        if kw.get("height_mm") is None:
            kw["height_mm"] = kw.get("profile", FDM_04).minifig_height
    settings.update({k: v for k, v in kw.items() if v is not None})
    name = name or os.path.splitext(os.path.basename(path))[0]
    return build_figure(load_sprite(path, frame), name, rig, **settings)


def report(fig: Figure) -> dict:
    """What a printer needs to know: size, stability, each part's pieces, thinnest wall, support, colours."""
    lo, hi = fig.bounds()
    stands, margin = stability(fig.solids)
    parts = {}
    for p in fig.parts:
        plo, phi = p.bounds()
        parts[p.name] = {
            "pieces": p.pieces(),
            "thinnest_mm": round(p.thinnest_mm if p.thinnest_mm is not None else thinnest_wall(p.voxels) * fig.pitch, 2),
            "overhang_mm2": round(overhang_area(p.voxels, fig.pitch, p.lying), 1),
            "prints": "lying on its back" if p.lying else "upright",
            "colours": len(p.objects),
            "size_mm": [round(float(v), 1) for v in phi - plo],
        }
    used = sorted({c for p in fig.parts for c, _ in p.objects})
    out = {"name": fig.name, "height_mm": round(float(hi[2] - lo[2]), 1), "pitch_mm": round(fig.pitch, 3),
            "base": fig.base, "stands": bool(stands), "stability_margin_mm": round(float(margin), 2),
            "colours": used, "parts": parts, "notes": fig.notes}
    if fig.smooth:
        out["smooth"] = fig.smooth
    if fig.lego:
        out["lego"] = fig.lego
    return out


def write_figure(fig: Figure, out_dir: str) -> dict:
    """<name>.stl and <name>.3mf: the parts laid out to print (in the 3MF each part one object, made of its
    colours); <name>.png: the figure assembled; <name>-plate.png: the plate. Returns the report."""
    from .export import write_3mf, write_stl
    from .preview import render

    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.join(out_dir, fig.name)
    plate = fig.plate()
    write_stl([m for _, m, _, _ in plate], stem + ".stl", header=f"printshop figure {fig.name}")
    write_3mf(plate, stem + ".3mf")
    render([(m, c) for _, m, c, _ in fig.objects()], stem + ".png", azimuth=-70, elevation=12)
    render([(m, c) for _, m, c, _ in plate], stem + "-plate.png", azimuth=-60, elevation=40)
    return report(fig)


def lineup(figures: list, gap: float = 8.0) -> list:
    """All figures, assembled, side by side along X: [(name, Manifold, colour)]."""
    out, x = [], 0.0
    for f in figures:
        lo, hi = f.bounds()
        for n, m, c, _ in f.objects():
            out.append((n, m.translate([x - lo[0], 0, -lo[2]]), c))
        x += hi[0] - lo[0] + gap
    return out
