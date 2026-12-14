"""printshop command line.

    printshop card OUT_DIR [--profile fdm-0.4]          tolerance card: 2x2 plates sweeping stud/tube fit
    printshop brick WxL OUT.stl [--plates 3]             one brick (3 plates) or plate (1)
    printshop joints OUT_DIR [--profile fdm-0.4]         print-in-place hinge and ball joint test pieces
    printshop figure SPRITE OUT_DIR [--rig RIG.json]      a figurine from a .px sprite (or 1x PNG): a statue,
                                                          or with a rig, jointed parts, grip hands and props
"""
from __future__ import annotations

import argparse
import json
import os

from .bricks import brick, tolerance_card
from .checks import check
from .export import write_3mf, write_stl
from .figures import figure_from_file, write_figure
from .joints import ball_joint, hinge
from .preview import PALETTE, render
from .profiles import PROFILES


def _emit(objects, stem: str) -> None:
    """objects: list of (name, Manifold). Writes STL (all), 3MF (separate objects) and a PNG preview."""
    write_stl([m for _, m in objects], stem + ".stl")
    write_3mf([(n, m, PALETTE[i % len(PALETTE)]) for i, (n, m) in enumerate(objects)], stem + ".3mf")
    render([(m, PALETTE[i % len(PALETTE)]) for i, (_, m) in enumerate(objects)], stem + ".png")
    print(f"wrote {stem}.stl / .3mf / .png")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="printshop", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("card"); c.add_argument("out"); c.add_argument("--profile", default="fdm-0.4")
    b = sub.add_parser("brick"); b.add_argument("size"); b.add_argument("out"); b.add_argument("--plates", type=int, default=3)
    b.add_argument("--profile", default="fdm-0.4")
    j = sub.add_parser("joints"); j.add_argument("out"); j.add_argument("--profile", default="fdm-0.4")
    f = sub.add_parser("figure", help="a figurine from a pixel-art sprite")
    f.add_argument("sprite"); f.add_argument("out")
    f.add_argument("--rig", help="rig JSON: head, arms, grips, props, and build settings")
    f.add_argument("--name"); f.add_argument("--frame"); f.add_argument("--label", help="name to emboss on a base")
    f.add_argument("--height", type=float, dest="height_mm", help="the figure's height in mm, base excluded")
    f.add_argument("--colours", type=int, help="merge the sprite's colours down to this many")
    f.add_argument("--min-feature", type=float, dest="min_feature", help="thinnest feature in mm (>= min_wall)")
    f.add_argument("--base", action=argparse.BooleanOptionalAction, default=None,
                   help="stand it on a round base (default: only if it would not stand without one)")
    f.add_argument("--smooth", type=float, metavar="0..1",
                   help="soften the pixel-voxels: 0 crisp voxels (default), 1 a soft sculpted toy; joints stay exact")
    f.add_argument("--lego", choices=["minifig"],
                   help="minifig interface: minifig height, hands for the 3.18 mm bar, a 1x2 sole on studs")
    f.add_argument("--profile", default="fdm-0.4")
    a = ap.parse_args(argv)
    profile = PROFILES[a.profile]

    if a.cmd == "card":
        os.makedirs(a.out, exist_ok=True)
        _emit(tolerance_card(profile), os.path.join(a.out, f"tolerance-card-{profile.name}"))
    elif a.cmd == "brick":
        w, l = (int(x) for x in a.size.lower().split("x"))
        m = brick(w, l, a.plates, profile)
        write_stl(m, a.out)
        print(json.dumps(check(m).__dict__))
    elif a.cmd == "figure":
        fig = figure_from_file(a.sprite, name=a.name, frame=a.frame, rig=a.rig, profile=profile, label=a.label,
                               height_mm=a.height_mm, colours=a.colours, min_feature=a.min_feature, base=a.base,
                               smooth=a.smooth, lego=a.lego)
        print(json.dumps(write_figure(fig, a.out), indent=1))
    elif a.cmd == "joints":
        os.makedirs(a.out, exist_ok=True)
        h_a, h_b = hinge(profile=profile)
        s, ball = ball_joint(profile=profile)
        _emit([("hinge-a", h_a), ("hinge-b", h_b), ("socket", s.translate([30, 0, 0])), ("ball", ball.translate([30, 0, 0]))],
              os.path.join(a.out, f"joint-gauge-{profile.name}"))


if __name__ == "__main__":
    main()
