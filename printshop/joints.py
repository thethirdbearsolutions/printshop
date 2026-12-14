"""Print-in-place joints: parts that come off the printer already assembled and moving.

These are the building blocks for articulated figures (a rabbitstew champion's
hinges and ball joints, a figure's shoulders). Each joint is returned as its
separate moving parts, so tests can check they really are separate and that
the gap between them is at least the profile's clearance.
"""
from __future__ import annotations

import numpy as np
from manifold3d import Manifold

from .geom import box, cylinder, sphere
from .profiles import FDM_04, Profile


def hinge(pin_radius: float = 2.5, length: float = 16.0, leaf: float = 12.0, thickness: float = 3.0,
          knuckles: int = 3, profile: Profile = FDM_04) -> tuple[Manifold, Manifold]:
    """A print-in-place hinge lying flat: two leaves around one axis (x), knuckles alternating.

    The pin belongs to leaf A; leaf B's knuckles ring it with `joint_clearance` all round,
    so it swings but cannot fall off. Cone ends on the pin print without support.
    """
    c = profile.joint_clearance
    seg = length / knuckles
    knuckle_r = pin_radius + c + max(profile.min_wall, 1.2)

    def barrel(x0, x1):  # a knuckle along x, axis at y=0, z=knuckle_r
        return cylinder(x1 - x0, knuckle_r).rotate([0, 90, 0]).translate([x0, 0, knuckle_r])

    a = box([length, leaf, thickness], center=False).translate([0, -leaf - knuckle_r + 0.5, 0])
    b = box([length, leaf, thickness], center=False).translate([0, knuckle_r - 0.5, 0])
    for k in range(knuckles):
        x0, x1 = k * seg, (k + 1) * seg
        mine = a if k % 2 == 0 else b
        lo = x0 + (c if k else 0)
        hi = x1 - (c if k < knuckles - 1 else 0)
        mine += barrel(lo, hi)
        if k % 2 == 0:
            a = mine
        else:
            b = mine
    # Each leaf gives way to the other leaf's knuckles (a clearance-sized envelope round each).
    for k in range(knuckles):
        x0, x1 = k * seg, (k + 1) * seg
        env = cylinder(x1 - x0 + 2 * c, knuckle_r + c).rotate([0, 90, 0]).translate([x0 - c, 0, knuckle_r])
        if k % 2 == 0:
            b -= env
        else:
            a -= env
    # B's knuckles are bored out round the pin; the pin runs the full length and belongs to A.
    b -= cylinder(length + 2, pin_radius + c).rotate([0, 90, 0]).translate([-1, 0, knuckle_r])
    a += cylinder(length, pin_radius).rotate([0, 90, 0]).translate([0, 0, knuckle_r])
    return a, b


def ball_joint(ball_radius: float = 4.0, stem: float = 6.0, profile: Profile = FDM_04,
               cone_deg: float = 35.0) -> tuple[Manifold, Manifold]:
    """A captured ball-and-socket printed in place, ball stem pointing up (+z).

    The socket shell wraps the ball past its equator, so the ball cannot pull out;
    the opening's half-angle `cone_deg` limits how far the stem can tilt, which is
    how a ball joint's cone limit in the simulation becomes a physical stop.
    """
    c, w = profile.joint_clearance, max(profile.min_wall, 1.6)
    stem_r = ball_radius * np.sin(np.radians(cone_deg)) * 0.75
    ball = sphere(ball_radius).translate([0, 0, ball_radius + w + c])
    ball += cylinder(stem + ball_radius, stem_r).translate([0, 0, ball_radius + w + c])
    centre = [0, 0, ball_radius + w + c]
    shell_r = ball_radius + c + w
    socket = sphere(shell_r).translate(centre) - sphere(ball_radius + c).translate(centre)
    # Open the top in a cone of half-angle cone_deg (plus clearance for the stem).
    open_r = (ball_radius + 2 * c + w) * np.tan(np.radians(cone_deg)) + stem_r + c
    cone = Manifold.cylinder(shell_r + 1, 0.01, open_r + 1, 64).translate(centre)
    socket -= cone
    # A flat foot so the socket sits on the bed; trim the shell's bottom flat.
    socket = socket.trim_by_plane([0, 0, 1], 0.0)
    socket += cylinder(w, shell_r).translate([0, 0, 0])
    socket -= sphere(ball_radius + c).translate(centre)
    return socket, ball


def gap(a: Manifold, b: Manifold, search: float = 5.0) -> float:
    """Smallest distance between two parts (0 if they touch or overlap)."""
    return float(a.min_gap(b, search))


# ------------------------------------------------------------------------------------------ assembled joints
# Joints for figures that are printed as parts and pressed together: a split snap peg in a socket (a
# swivel that holds a pose by friction and pops in past a small bulb), and a C-clip hand that grips the
# profile's bar (pin_diameter, the 3.2 mm bar of the brick system), so any accessory built on that bar fits
# any hand. All are built along +Z from the origin; callers rotate them into place.

PEG_DIAMETER = 3.0
PEG_LENGTH = 4.0
PEG_SLOT = 0.5
PEG_BULB = 0.2  # radial undercut that keeps the peg in


def snap_peg(length: float = PEG_LENGTH, diameter: float = PEG_DIAMETER, profile: Profile = FDM_04) -> Manifold:
    """A peg along +Z from z=0 with a bulb near its tip and a slot (normal Y) splitting its end in two, so
    the halves flex past the socket's neck. Each half is (diameter - slot) / 2 thick, at least min_wall."""
    r = diameter / 2 - profile.xy_compensation
    rb = r + PEG_BULB
    peg = cylinder(length - 1.6, r)
    peg += Manifold.cylinder(0.4, r, rb, 48).translate([0, 0, length - 1.6])
    peg += cylinder(0.6, rb, segments=48).translate([0, 0, length - 1.2])
    peg += Manifold.cylinder(0.6, rb, r - 0.25, 48).translate([0, 0, length - 0.6])
    slot_depth = min(length - 0.8, 3.0)
    peg -= box([2 * rb + 1, PEG_SLOT, slot_depth + 0.01], center=False).translate([-rb - 0.5, -PEG_SLOT / 2, length - slot_depth])
    return peg


def _teardrop(length: float, radius: float) -> Manifold:
    """A round hole along +Z with a 45-degree point towards +X, so it prints on its side without support."""
    tip = box([radius * 2 ** 0.5, radius * 2 ** 0.5, length], center=False).translate([-radius / 2 ** 0.5, -radius / 2 ** 0.5, 0])
    tip = tip.rotate([0, 0, 45])
    return cylinder(length, radius, segments=48) + tip


def snap_socket(length: float = PEG_LENGTH, diameter: float = PEG_DIAMETER, profile: Profile = FDM_04,
                teardrop: bool = True) -> Manifold:
    """The cavity for snap_peg, along +Z from z=0 (subtract it). The neck is a friction fit; the pocket
    past it holds the bulb. teardrop points the hole's top at +X, for a hole printed lying sideways."""
    fit = 0.05 + profile.xy_compensation
    r = diameter / 2 + fit
    rb = diameter / 2 + PEG_BULB + fit + 0.05
    shape = _teardrop if teardrop else (lambda h, rr: cylinder(h, rr, segments=48))
    cav = shape(length + 0.3, r).translate([0, 0, -0.01])
    cav += shape(1.9, rb).translate([0, 0, length - 1.6])
    return cav


def grip_clip(height: float, profile: Profile = FDM_04, up: bool = False, down: bool = True,
              reach: float = 3.0) -> tuple[Manifold, Manifold, float]:
    """A C-clip hand round a vertical bar: (ring, cavity, outer radius). Centred on the origin, axis Z,
    mouth towards -Y. The ring's wall is min_wall; the mouth is narrower than the bar, so a bar pushed in
    from the front snaps and stays. The cavity runs on past the ring by `reach`, up and/or down, where the
    bar goes."""
    bar_r = profile.pin_diameter / 2
    bore = bar_r + profile.grip_fit + profile.xy_compensation
    wall = max(profile.min_wall, 1.2)
    ro = bore + wall
    ring = cylinder(height, ro, segments=64).translate([0, 0, -height / 2])
    lo = -height / 2 - (reach if down else 0.01)
    hi = height / 2 + (reach if up else 0.01)
    cav = cylinder(hi - lo, bore, segments=64).translate([0, 0, lo])
    mouth = 0.85 * profile.pin_diameter
    cav += box([mouth, ro + 3, height + 0.02], center=False).translate([-mouth / 2, -ro - 3, -height / 2 - 0.01])
    return ring, cav, ro


def grip_bar(length: float, profile: Profile = FDM_04, flat: float = 0.3) -> Manifold:
    """The bar an accessory is held by: the profile's pin diameter, vertical, centred on the origin, with
    its back (+Y) flattened by `flat` so the accessory prints lying on its back."""
    r = profile.pin_diameter / 2 - profile.xy_compensation
    bar = cylinder(length, r, segments=48).translate([0, 0, -length / 2])
    return bar - box([2 * r + 1, r, length + 1], center=False).translate([-r - 0.5, r - flat, -length / 2 - 0.5])
