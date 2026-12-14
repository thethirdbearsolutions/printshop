"""Build the pxart blog's cast as articulated figurines: Tobias, Thornwick, Sister Mallow and Hazel Crumb.

    python examples/cast.py OUT_DIR [NAME ...] [--base] [--smooth 0.5] [--lego]

The sprites are not in this repo. Each rig in examples/cast/ names its sprite relative to the pxart-site
checkout's blog/research folder: set PXART_RESEARCH, or keep pxart-site beside this repo. Writes each
figure's plate (STL, 3MF), its previews, a lineup of all four, and a report (report.json).
"""
from __future__ import annotations

import glob
import json
import os
import sys

from printshop.figures import figure_from_file, lineup, write_figure
from printshop.preview import render

HERE = os.path.dirname(os.path.abspath(__file__))
ORDER = ["tobias", "thornwick", "mallow", "hazel"]


def research_dir() -> str:
    return os.environ.get("PXART_RESEARCH", os.path.join(HERE, "..", "..", "pxart-site", "blog", "research"))


def rigs() -> dict:
    found = {os.path.splitext(os.path.basename(p))[0]: p for p in glob.glob(os.path.join(HERE, "cast", "*.json"))}
    return {n: found[n] for n in ORDER if n in found} | found


def build(name: str, **kw):
    path = rigs()[name]
    with open(path) as f:
        sprite = json.load(f)["sprite"]
    return figure_from_file(os.path.join(research_dir(), sprite), rig=path, **kw)


def main(argv=None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    base = True if "--base" in args else None
    lego = "minifig" if "--lego" in args else None
    smooth = None
    if "--smooth" in args:
        i = args.index("--smooth")
        smooth = float(args[i + 1])
        del args[i:i + 2]
    args = [a for a in args if a not in ("--base", "--lego")]
    out, names = args[0], args[1:] or list(rigs())
    figures, reports = [], {}
    for n in names:
        fig = build(n, base=base, smooth=smooth, lego=lego)
        reports[n] = write_figure(fig, out)
        figures.append(fig)
        r = reports[n]
        print(f"{n}: {r['height_mm']} mm, {len(r['colours'])} colours, stands {r['stands']} "
              f"({r['stability_margin_mm']} mm), base {r['base']}, parts {', '.join(r['parts'])}")
    render([(m, c) for _, m, c in lineup(figures)], os.path.join(out, "lineup.png"), size=1400, azimuth=-72, elevation=10)
    with open(os.path.join(out, "report.json"), "w") as f:
        json.dump(reports, f, indent=1)


if __name__ == "__main__":
    main()
