"""Soft, sculpted surfaces from pixel-voxels: the `smooth` knob of a figure.

A part's voxels are sampled on a finer grid as a signed distance field, the field is blurred by an amount the
knob scales, and the surface is extracted again by marching tetrahedra, which always gives a closed, manifold
mesh. At smooth = 0 nothing here runs and the voxels are kept exactly.

Three things keep a smoothed part printable:

* **Thin features keep their thickness.** Blurring shrinks anything thin (a staff, an antler tine). Where a
  feature is thinner than the blur can keep at min_wall, the voxels' own shape (only rounded at min_wall / 2)
  is put back, so a smoothed part is never thinner than the voxels it came from were made to be.
* **The bed face stays flat.** The field is mirrored about the face a part prints on (a body's soles, a prop's
  flat back) before it is blurred, so the surface meets that plane square and the part still sits flat.
* **Functional features stay exact.** Joints, sockets and grip rings are not smoothed: `figures.py` adds them
  after this, to the smoothed body, with the same code and dimensions as at smooth = 0.

Everything is numpy: an exact Euclidean distance transform (capped, separable), a separable Gaussian, and
marching tetrahedra on a Freudenthal split of each cube, whose shared faces split the same way in every cube,
so the mesh is watertight by construction.
"""
from __future__ import annotations

import math

import numpy as np
from manifold3d import Manifold, Mesh

#: At smooth = 1 the field is blurred with this sigma, in sprite pixels.
SIGMA_PX = 1.3
#: Target size of the sampling grid's cells (mm); a pixel is split into at least 2 cells.
CELL_MM = 0.2
#: A feature of half-thickness r is blurred by at most SAFE * r.
SAFE = 0.4


# ------------------------------------------------------------------------------------------- fields

def edt(mask: np.ndarray, cap_cells: int) -> np.ndarray:
    """Distance (in cells) from every cell to the nearest True cell, exact up to cap_cells (beyond, at least
    cap_cells). Separable: a 1D scan along the first axis, then a min-plus over offsets along the others."""
    n0 = mask.shape[0]
    idx = np.arange(n0).reshape((-1,) + (1,) * (mask.ndim - 1))
    big = n0 + cap_cells + 1
    left = np.maximum.accumulate(np.where(mask, idx, -big), axis=0)
    right = np.flip(np.minimum.accumulate(np.flip(np.where(mask, idx, 2 * n0 + big), 0), axis=0), 0)
    d = np.minimum(idx - left, right - idx).astype(np.float32)
    d = np.minimum(d, np.float32(cap_cells + 1)) ** 2
    for axis in range(1, mask.ndim):
        out = d.copy()
        n = d.shape[axis]
        for o in range(1, min(cap_cells + 1, n)):
            sl_a = [slice(None)] * d.ndim
            sl_b = [slice(None)] * d.ndim
            sl_a[axis], sl_b[axis] = slice(o, None), slice(None, n - o)
            off = np.float32(o * o)
            np.minimum(out[tuple(sl_a)], d[tuple(sl_b)] + off, out=out[tuple(sl_a)])
            np.minimum(out[tuple(sl_b)], d[tuple(sl_a)] + off, out=out[tuple(sl_b)])
        d = out
    return np.sqrt(d)


def signed_distance(mask: np.ndarray, cap_cells: int) -> np.ndarray:
    """Signed distance (cells) to the boundary between True and False cells: negative inside."""
    to_in = edt(mask, cap_cells)
    to_out = edt(~mask, cap_cells)
    return np.where(mask, -(to_out - 0.5), to_in - 0.5)


def depth_inside(mask: np.ndarray, cap_cells: int) -> np.ndarray:
    """How deep (cells) each True cell lies inside, from its centre to the boundary; 0 outside."""
    return np.where(mask, edt(~mask, cap_cells) - 0.5, 0.0)


def opening(mask: np.ndarray, radius: float) -> np.ndarray:
    """The union of all balls of `radius` cells that fit inside the mask (its morphological opening)."""
    cap = int(math.ceil(radius)) + 2
    core = depth_inside(mask, cap) >= radius
    return mask & (edt(core, cap) <= radius)


def gaussian(field: np.ndarray, sigma: float) -> np.ndarray:
    """Separable Gaussian blur, sigma in cells, edges extended."""
    if sigma <= 0:
        return field
    r = int(math.ceil(3 * sigma))
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k = (k / k.sum()).astype(np.float32)
    out = field.astype(np.float32)
    for axis in range(field.ndim):
        pad = [(0, 0)] * field.ndim
        pad[axis] = (r, r)
        p = np.pad(out, pad, mode="edge")
        acc = np.zeros_like(out)
        n = out.shape[axis]
        for i, w in enumerate(k):
            sl = [slice(None)] * field.ndim
            sl[axis] = slice(i, i + n)
            acc += w * p[tuple(sl)]
        out = acc
    return out


# ------------------------------------------------------------------------------------------- surface

# Freudenthal split of a cube into six tetrahedra round its main diagonal (corner 0 to corner 7, corners
# numbered by their (dx, dy, dz) bits). Every cube splits its faces the same way, so neighbours agree.
_CORNERS = np.array([[(c >> 0) & 1, (c >> 1) & 1, (c >> 2) & 1] for c in range(8)])
_TETS = []
for _a, _b in ((0, 1), (0, 2), (1, 0), (1, 2), (2, 0), (2, 1)):
    _TETS.append((0, 1 << _a, (1 << _a) | (1 << _b), 7))
_TETS = np.array(_TETS)


def _tet_table():
    """For each of the 16 inside/outside cases of a tetrahedron: its triangles as triples of edges (pairs of
    its local vertices). Orientation is fixed afterwards."""
    table = {}
    for case in range(16):
        inside = [v for v in range(4) if case >> v & 1]
        outside = [v for v in range(4) if not case >> v & 1]
        if len(inside) in (0, 4):
            table[case] = []
        elif len(inside) in (1, 3):
            odd, rest = (inside[0], outside) if len(inside) == 1 else (outside[0], inside)
            table[case] = [[(odd, rest[0]), (odd, rest[1]), (odd, rest[2])]]
        else:
            a, b = inside
            c, d = outside
            table[case] = [[(a, c), (a, d), (b, d)], [(a, c), (b, d), (b, c)]]
    return table


_TABLE = _tet_table()


def marching_tets(f: np.ndarray, origin, cell: float) -> Manifold:
    """The closed surface f = 0 (f < 0 inside) of a grid whose point (i, j, k) sits at origin + (i, j, k) *
    cell, as a Manifold. The grid's border must be outside."""
    f = np.where(f == 0, 1e-9, f).astype(np.float64)
    nx, ny, nz = f.shape
    inside = f < 0
    # Cubes with both signs among their corners.
    c0 = (slice(0, nx - 1), slice(0, ny - 1), slice(0, nz - 1))
    anyin = np.zeros((nx - 1, ny - 1, nz - 1), bool)
    allin = np.ones_like(anyin)
    for dx, dy, dz in _CORNERS:
        s = inside[dx:nx - 1 + dx, dy:ny - 1 + dy, dz:nz - 1 + dz]
        anyin |= s
        allin &= s
    cubes = np.argwhere(anyin & ~allin)
    if not len(cubes):
        return Manifold()
    strides = np.array([ny * nz, nz, 1])
    corner_ids = (cubes[:, None, :] + _CORNERS[None]) @ strides  # (C, 8) flat point ids
    flat = f.ravel()
    tris_keys, tris_a, tris_b = [], [], []
    tet_ids = corner_ids[:, _TETS].reshape(-1, 4)  # (C*6, 4)
    vals = flat[tet_ids]
    case = ((vals < 0) * (1 << np.arange(4))).sum(1)
    for c, tris in _TABLE.items():
        if not tris:
            continue
        sel = case == c
        if not sel.any():
            continue
        ids = tet_ids[sel]
        for tri in tris:
            a = np.stack([ids[:, e[0]] for e in tri], 1)  # (T, 3)
            b = np.stack([ids[:, e[1]] for e in tri], 1)
            tris_a.append(a)
            tris_b.append(b)
    a = np.concatenate(tris_a)
    b = np.concatenate(tris_b)
    lo, hi = np.minimum(a, b), np.maximum(a, b)
    n = np.int64(nx * ny * nz)
    keys = lo.astype(np.int64) * n + hi
    uniq, inv = np.unique(keys.ravel(), return_inverse=True)
    p, q = uniq // n, uniq % n
    fp, fq = flat[p], flat[q]
    t = fp / (fp - fq)

    def pos(ids):
        return np.stack(np.unravel_index(ids, (nx, ny, nz)), 1).astype(np.float64)

    verts = pos(p) + (pos(q) - pos(p)) * t[:, None]
    tri = inv.reshape(-1, 3)
    # Orient every triangle so its normal points from the inside corner to the outside one of its edge.
    # Judge it on the triangle through its edges' midpoints, which is never degenerate (a vertex at a grid
    # point makes the real one so) and turns the same way.
    mid = (pos(p) + pos(q)) / 2
    v0, v1, v2 = mid[tri[:, 0]], mid[tri[:, 1]], mid[tri[:, 2]]
    normal = np.cross(v1 - v0, v2 - v0)
    ea, eb = a[:, 0], b[:, 0]  # the first edge of each triangle: from ea to eb
    out_dir = pos(eb) - pos(ea)
    out_dir *= np.where(flat[ea] < 0, 1.0, -1.0)[:, None]  # inside -> outside
    flip = (normal * out_dir).sum(1) < 0
    tri[flip] = tri[flip][:, ::-1]
    verts = np.asarray(origin, float) + verts * cell
    mesh = Mesh(vert_properties=verts.astype(np.float32), tri_verts=tri.astype(np.uint32))
    return Manifold(mesh)


# ------------------------------------------------------------------------------------------- parts

def smooth_solid(occ: np.ndarray, origin, pitch: float, smooth: float, min_feature: float,
                 bed: str = "z-") -> tuple[Manifold, dict]:
    """The smoothed solid of a voxel occupancy (X, Y, Z) whose voxel (0, 0, 0) has its low corner at origin
    (mm) and whose voxels are pitch mm. min_feature: the thinnest feature the voxels were made with (mm);
    nothing comes out thinner. bed: the face it prints on, kept flat ('z-' its lowest face, 'y+' its back).

    The blur is as wide as the knob asks (SIGMA_PX pixels at 1) only where the part is thick enough to keep
    it; a feature of half-thickness r is blurred by at most SAFE * r, which rounds it without thinning it
    (at SAFE = 0.4 neither a slab, a square rod nor a cube does). So a staff stays a staff and a pillowed body's thin rim keeps its
    silhouette, while broad faces lose their terraces. Returns (solid, info): info has the sampling ('cell',
    'sub', 'pad', 'grid_origin') and the final 'field' (cells, negative inside)."""
    sub = max(2, int(math.ceil(pitch / CELL_MM)))
    cell = pitch / sub
    sigma_max = smooth * SIGMA_PX * sub  # cells
    r0 = max(min_feature / 2 / cell, 1.0)  # the thinnest feature's half-thickness, cells
    sigmas = [min(sigma_max, SAFE * r0)]
    radii = [r0]
    while sigmas[-1] < sigma_max - 1e-9:
        radii.append(radii[-1] * 1.5)
        sigmas.append(min(sigma_max, SAFE * radii[-1]))
    pad = int(math.ceil(3 * sigma_max)) + 3
    fine = occ.repeat(sub, 0).repeat(sub, 1).repeat(sub, 2)
    fine = np.pad(fine, pad)
    # Mirror the voxels about the bed face, so the blurred surface meets it square (pad - 2 layers of it:
    # more than the blur reaches, and the grid's border stays outside).
    m = pad - 2
    if bed == "z-":
        fine[:, :, pad - m:pad] = fine[:, :, pad + m - 1:pad - 1:-1]
    elif bed == "y+":
        y1 = pad + occ.shape[1] * sub
        fine[:, y1:y1 + m, :] = fine[:, y1 - 1:y1 - m - 1:-1, :]
    sdf = signed_distance(fine, int(math.ceil(3 * sigma_max)) + 3)
    # How thick is the part around each point? level[x] counts the radii whose opening (the balls of that
    # radius that fit) covers x, or lies within half a pixel of it (where the surface may move out, filling a
    # step), blended over the smallest blur so the blur widens gradually. A thin feature next to a thick one
    # (an ear on a head) keeps its own small blur up to half a pixel from its root.
    level = np.zeros(fine.shape, np.float32)
    reach = sub / 2 + 1
    for r in radii[1:]:
        core = opening(fine, r)
        if not core.any():
            break
        level += edt(core, int(math.ceil(reach)) + 1) <= reach
    level = gaussian(level, max(sigmas[0], 1.0))
    field = None
    fields = [gaussian(sdf, s) for s in sigmas]
    for i, f in enumerate(fields):
        w = np.clip(1.0 - np.abs(level - i), 0.0, 1.0)
        if i == len(fields) - 1:
            w = np.where(level >= i, 1.0, w)
        field = w * f if field is None else field + w * f
    # The grid's border is outside (only the mirror image below the bed can reach it, and that is trimmed).
    for axis in range(3):
        for end in (0, -1):
            sl = [slice(None)] * 3
            sl[axis] = end
            field[tuple(sl)] = np.maximum(field[tuple(sl)], 1.0)
    origin_grid = np.asarray(origin, float) + (np.array([0.5, 0.5, 0.5]) - pad) * cell
    solid = marching_tets(field, origin_grid, cell)
    solid = solid.simplify(cell * 0.05)
    if bed == "z-":
        solid = solid.trim_by_plane([0, 0, 1], float(origin[2]))
    elif bed == "y+":
        solid = solid.trim_by_plane([0, -1, 0], -float(origin[1] + occ.shape[1] * pitch))
    return solid, {"cell": cell, "sub": sub, "pad": pad, "field": field, "grid_origin": origin_grid}


def nearest_labels(labels: np.ndarray, reach: int) -> np.ndarray:
    """Spread labels (>= 0) into unlabelled cells (-1), one cell a step for `reach` steps: each empty cell
    takes a labelled face neighbour's label (roughly the nearest voxel's colour)."""
    lab = labels.copy()
    for _ in range(reach):
        empty = lab < 0
        if not empty.any():
            break
        grown = lab.copy()
        for axis in range(lab.ndim):
            for shift in (1, -1):
                src = np.roll(lab, shift, axis)
                edge = [slice(None)] * lab.ndim
                edge[axis] = 0 if shift == 1 else -1
                src[tuple(edge)] = -1
                take = (grown < 0) & (src >= 0)
                grown[take] = src[take]
        lab = grown
    return lab


def runs_to_boxes(mask: np.ndarray, origin, cell: float) -> list:
    """Boxes (Manifold) covering the True cells of a 3D grid (cell (i, j, k) at origin + (i, j, k) * cell, its
    low corner), merged into runs along the first axis."""
    from .geom import box

    out = []
    m = np.moveaxis(mask, 0, -1)  # (Y, Z, X)
    d = np.diff(np.pad(m, [(0, 0), (0, 0), (1, 1)]).astype(np.int8), axis=-1)
    starts, ends = np.argwhere(d == 1), np.argwhere(d == -1)
    o = np.asarray(origin, float)
    for (j, k, i0), (_, _, i1) in zip(starts, ends):
        out.append(box([(i1 - i0) * cell, cell, cell], center=False).translate(
            (o + np.array([i0, j, k]) * cell).tolist()))
    return out


def thinnest_feature(inside: np.ndarray, cell: float, levels=None) -> float:
    """The thinnest feature of a solid sampled on a grid (True = inside), in mm: the largest diameter 2r such
    that every inside cell lies within 0.75 r (+ a cell diagonal) of a ball of radius r that fits inside. A blade or
    rod thinner than 2r fails that; a crisp convex corner (0.73 r from its rounded ball) does not."""
    if levels is None:
        levels = np.arange(0.3, 4.0, 0.1)
    best = 0.0
    for d_mm in levels:
        r = d_mm / 2 / cell
        if r < 0.5:
            continue
        cov = opening(inside, r)
        if not cov.any():
            break
        miss = inside & ~cov
        if miss.any():
            reach = edt(cov, int(math.ceil(0.75 * r)) + 3)
            if (reach[miss] > 0.75 * r + 1.75).any():
                break
        best = float(d_mm)
    return best
