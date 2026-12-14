"""Checks a part should pass before it is worth slicing."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from manifold3d import Manifold


@dataclass
class Report:
    pieces: int
    genus: int
    volume_cm3: float
    size_mm: tuple
    stands: bool
    stability_margin_mm: float

    def ok(self) -> bool:
        return self.pieces == 1 and self.stands


def _hull_2d(points: np.ndarray) -> np.ndarray:
    """Monotone-chain convex hull, counter-clockwise."""
    pts = sorted(map(tuple, np.unique(points.round(4), axis=0)))
    if len(pts) < 3:
        return np.array(pts)

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return np.array(lower[:-1] + upper[:-1])


def mesh_pieces(solids) -> int:
    """Connected pieces of one or more meshes, joined wherever two share a vertex position (to 1 µm)."""
    verts, tris, off = [], [], 0
    for s in solids:
        mesh = s.to_mesh()
        v = mesh.vert_properties[:, :3]
        if not len(v):
            continue
        verts.append(np.round(v.astype(float), 3))
        tris.append(np.asarray(mesh.tri_verts) + off)
        off += len(v)
    if not verts:
        return 0
    _, ids = np.unique(np.concatenate(verts), axis=0, return_inverse=True)
    ids = ids.ravel()
    t = ids[np.concatenate(tris)]
    lab = np.arange(ids.max() + 1)
    while True:  # min-label propagation over triangles, with pointer jumping
        low = lab[t].min(1)
        new = lab.copy()
        for k in range(3):
            np.minimum.at(new, t[:, k], low)
        new = new[new]
        if np.array_equal(new, lab):
            break
        lab = new
    return len(np.unique(lab[t[:, 0]]))


def stability(m, contact_band: float = 0.3) -> tuple[bool, float]:
    """Does the part stand on its lowest face? Returns (stands, margin): the margin is how far
    the centre of mass sits inside the footprint's edge (negative = it tips over).

    `m` is one Manifold or a list of them (a figure's parts, as assembled). A list is never unioned:
    the union of smooth parts' meshes is large enough to exhaust memory (Sister Mallow at --smooth 0.5
    needed over 11 GB), and where parts overlap at their joints the overlap is a few cubic millimetres,
    which moves the centre of mass by far less than the margin's rounding."""
    solids = m if isinstance(m, (list, tuple)) else [m]
    total, moment, verts = 0.0, np.zeros(3), []
    for s in solids:
        mesh = s.to_mesh()
        v = mesh.vert_properties[:, :3].astype(float)
        t = np.asarray(mesh.tri_verts)
        # Centre of mass of a closed triangle mesh, by signed tetrahedra from the origin.
        a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
        vol = np.einsum("ij,ij->i", a, np.cross(b, c)) / 6.0
        total += vol.sum()
        moment += ((a + b + c) / 4.0 * vol[:, None]).sum(0)
        verts.append(v)
    v = np.concatenate(verts)
    com = moment / total
    foot = v[v[:, 2] <= v[:, 2].min() + contact_band][:, :2]
    hull = _hull_2d(foot)
    if len(hull) < 3:
        return False, -np.inf
    margins = []
    for i in range(len(hull)):
        p, q = hull[i], hull[(i + 1) % len(hull)]
        e = q - p
        normal = np.array([e[1], -e[0]]) / np.linalg.norm(e)  # outward for a CCW hull
        margins.append(-float((com[:2] - p) @ normal))
    margin = min(margins)
    return margin > 0, margin


def check(m: Manifold) -> Report:
    lo, hi = np.array(m.bounding_box()).reshape(2, 3)
    stands, margin = stability(m)
    return Report(pieces=len(m.decompose()), genus=m.genus(), volume_cm3=round(m.volume() / 1000, 2),
                  size_mm=tuple(round(float(x), 1) for x in hi - lo), stands=stands,
                  stability_margin_mm=round(margin, 2))


def voxelize(m: Manifold, cell: float) -> tuple[np.ndarray, np.ndarray]:
    """Sample a solid on a grid of `cell` mm: (inside (X, Y, Z), the grid's low corner). Each slice through
    the cells' centres is filled by an even-odd scanline at the cells' centres."""
    lo, hi = np.array(m.bounding_box()).reshape(2, 3)
    lo, hi = lo - cell, hi + cell
    n = np.ceil((hi - lo) / cell).astype(int)
    grid = np.zeros(n, bool)
    xc = lo[0] + (np.arange(n[0]) + 0.5) * cell
    yc = lo[1] + (np.arange(n[1]) + 0.5) * cell
    for k in range(n[2]):
        polys = m.slice(lo[2] + (k + 0.5) * cell).to_polygons()
        if not len(polys):
            continue
        edges = np.concatenate([np.stack([np.asarray(q), np.roll(np.asarray(q), -1, 0)], 1) for q in polys])
        (x0, y0), (x1, y1) = edges[:, 0].T, edges[:, 1].T
        for j, y in enumerate(yc):
            hit = (y0 <= y) != (y1 <= y)
            if not hit.any():
                continue
            xs = np.sort(x0[hit] + (y - y0[hit]) * (x1[hit] - x0[hit]) / (y1[hit] - y0[hit]))
            inside = (np.searchsorted(xs, xc) % 2) == 1
            grid[:, j, k] = inside
    return grid, lo


def thinnest_feature(m: Manifold, cell: float = 0.15, levels=None) -> float:
    """The thinnest feature of a solid (mm), measured as `smooth.thinnest_feature` does: the largest diameter
    2r such that every bit of it lies within 0.75 r of a ball of radius r inside it. Resolution: one cell."""
    from .smooth import thinnest_feature as measure

    grid, _ = voxelize(m, cell)
    return measure(grid, cell, levels)
