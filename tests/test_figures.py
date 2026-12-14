import itertools
import json
import os
import zipfile

import pytest

from printshop.export import write_3mf
from printshop.figures import (FONT_3x5, Arm, Grip, Prop, Region, Rig, _glyph, figure_from_file,
                               load_px, report, thinnest_wall)
from printshop.joints import PEG_DIAMETER, PEG_SLOT, grip_clip
from printshop.profiles import FDM_04

PALETTE = """pxart 1
h #8b5a3c
e #1e1a1c
b #536c47
l #6c4234
a #b8aca8
k #d6a23a
s #a67c52
"""


def _grid() -> list[str]:
    """A little test figure, 28 x 40: head, body, legs, arms with hands, a staff in the right hand."""
    w, h = 28, 40
    g = [["."] * w for _ in range(h)]

    def fill(x0, y0, x1, y1, key):
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                g[y][x] = key

    fill(8, 4, 19, 15, "h")  # head
    g[8][11] = g[8][16] = "e"  # eyes
    fill(7, 16, 20, 29, "b")  # body
    fill(8, 30, 12, 39, "l")  # legs
    fill(15, 30, 19, 39, "l")
    fill(2, 17, 6, 30, "a")  # arms
    fill(21, 17, 25, 30, "a")
    fill(2, 27, 6, 30, "k")  # hands
    fill(21, 27, 25, 30, "k")
    fill(23, 20, 23, 26, "s")  # a staff, one pixel wide, through the right hand
    fill(23, 31, 23, 39, "s")
    return ["".join(r) for r in g]


def _rig() -> Rig:
    return Rig(head=Region([(0, 0, 27, 15)]), neck_y=16,
               arms=[Arm("arm_l", Region([(0, 16, 6, 31)]), 7, "left", 19.5, Grip("hand_l", 4.0, 29.0)),
                     Arm("arm_r", Region([(21, 16, 27, 31)]), 21, "right", 19.5, Grip("hand_r", 24.0, 29.0))],
               props=[Prop("staff", Region([(22, 0, 27, 39)], "s"), ["hand_r"])])


@pytest.fixture
def sprite_file(tmp_path):
    (tmp_path / "pal.px").write_text(PALETTE)
    path = tmp_path / "hero.px"
    path.write_text("pxart 1\n@palette pal.px\n\n" + "\n".join(_grid()) + "\n")
    return str(path)


def _no_overlaps(fig):
    for a, b in itertools.combinations(fig.parts, 2):
        assert (a.solid ^ b.solid).volume() < 1e-3, (a.name, b.name)


def _trapped(a, b, moves):
    return all((a ^ b.translate(m)).volume() > 1e-3 for m in moves)


def test_load_px_reads_imported_palette_and_named_frames(tmp_path):
    (tmp_path / "pal.px").write_text("pxart 1\nk #102030\n")
    (tmp_path / "s.px").write_text("pxart 1\n@palette pal.px\ng #ffffff\n\n@frame walk/0\n.k\ngk\n@frame walk/1\nkk\n..\n")
    s = load_px(str(tmp_path / "s.px"), "walk/1")
    assert s.keys.tolist() == [["k", "k"], [".", "."]]
    assert tuple(s.rgba[0, 0]) == (0x10, 0x20, 0x30, 255)
    assert load_px(str(tmp_path / "s.px")).keys.tolist() == [[".", "k"], ["g", "k"]]


def test_statue_is_one_solid_at_its_height_that_stands(sprite_file):
    fig = figure_from_file(sprite_file, height_mm=34.0, base=False)
    assert [p.name for p in fig.parts] == ["body"]
    r = report(fig)
    assert r["parts"]["body"]["pieces"] == 1 and r["stands"]
    assert r["height_mm"] == pytest.approx(34.0, abs=0.05)
    assert thinnest_wall(fig.parts[0].voxels) * fig.pitch >= FDM_04.min_wall - 1e-9


def test_rigged_figure_is_separate_whole_parts_that_stand(sprite_file):
    fig = figure_from_file(sprite_file, rig=_rig(), height_mm=34.0, base=False)
    assert sorted(p.name for p in fig.parts) == ["arm_l", "arm_r", "body", "head", "staff"]
    for p in fig.parts:
        assert len(p.solid.decompose()) == 1, p.name
        assert thinnest_wall(p.voxels) * fig.pitch >= FDM_04.min_wall - 1e-9, p.name
    _no_overlaps(fig)
    r = report(fig)
    assert r["stands"] and not r["base"]
    assert r["height_mm"] == pytest.approx(34.0, abs=fig.pitch)


def test_hand_holds_the_bar_and_shoulder_and_neck_pegs_hold(sprite_file):
    fig = figure_from_file(sprite_file, rig=_rig(), height_mm=34.0, base=False)
    part = {p.name: p.solid for p in fig.parts}
    # The staff's bar sits in the right hand's clip: it can't leave sideways, forwards or backwards.
    assert part["arm_r"].min_gap(part["staff"], 1.0) < 0.2
    assert _trapped(part["arm_r"], part["staff"], [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0)])
    # The arms can't fall off their shoulders, nor the head off its neck.
    assert _trapped(part["body"], part["arm_r"], [(0.6, 0, 0), (0, 0, 1), (0, 1, 0)])
    assert _trapped(part["body"], part["arm_l"], [(-0.6, 0, 0), (0, 0, -1), (0, -1, 0)])
    assert _trapped(part["body"], part["head"], [(0, 0, 0.6), (1, 0, 0), (0, 1, 0)])


def test_thin_features_are_thickened_to_the_minimum(sprite_file):
    fig = figure_from_file(sprite_file, rig=_rig(), height_mm=34.0, base=False)
    staff = next(p for p in fig.parts if p.name == "staff")
    assert thinnest_wall(staff.voxels) >= fig.k >= 2
    sturdy = figure_from_file(sprite_file, rig=_rig(), height_mm=34.0, base=False, min_feature=2.5)
    assert sturdy.k * sturdy.pitch >= 2.5
    for p in sturdy.parts:
        assert thinnest_wall(p.voxels) * sturdy.pitch >= 2.5 - 1e-9, p.name


def test_base_when_asked_carries_the_name_and_stands(sprite_file):
    fig = figure_from_file(sprite_file, height_mm=34.0, base=True, label="HERO")
    r = report(fig)
    assert r["base"] and r["stands"] and r["parts"]["body"]["pieces"] == 1
    assert r["height_mm"] == pytest.approx(34.0 + 3.0, abs=0.05)


def test_every_glyph_prints_as_one_piece():
    for ch in FONT_3x5:
        g = _glyph(ch, FDM_04.min_wall, 0.6)
        assert g is None or len(g.decompose()) == 1, ch


def test_joint_walls_are_at_least_the_minimum():
    p = FDM_04
    assert (PEG_DIAMETER - 2 * p.xy_compensation - PEG_SLOT) / 2 >= p.min_wall - 1e-9
    ring, cavity, ro = grip_clip(4.0, p)
    assert ro - (p.pin_diameter / 2 + 0.05 + p.xy_compensation) >= p.min_wall - 1e-9


def test_3mf_groups_a_parts_colours_into_one_object(tmp_path, sprite_file):
    fig = figure_from_file(sprite_file, rig=_rig(), height_mm=34.0, base=False)
    write_3mf(fig.plate(), str(tmp_path / "f.3mf"))
    with zipfile.ZipFile(tmp_path / "f.3mf") as z:
        model = z.read("3D/3dmodel.model").decode()
    assert model.count("<components>") == len(fig.parts)
    assert model.count("<item ") == len(fig.parts)


# The pxart blog's cast, when the pxart-site checkout is beside this repo (or PXART_RESEARCH names it).
HERE = os.path.dirname(os.path.abspath(__file__))
RESEARCH = os.environ.get("PXART_RESEARCH", os.path.join(HERE, "..", "..", "pxart-site", "blog", "research"))
CAST = os.path.join(HERE, "..", "examples", "cast")


@pytest.mark.skipif(not os.path.isdir(RESEARCH), reason="pxart-site's sprites are not here")
@pytest.mark.parametrize("name", ["tobias", "thornwick", "mallow", "hazel"])
def test_cast_figure_prints(name):
    rig = os.path.join(CAST, f"{name}.json")
    with open(rig) as f:
        spec = json.load(f)
    fig = figure_from_file(os.path.join(RESEARCH, spec["sprite"]), rig=rig)
    r = report(fig)
    for part, info in r["parts"].items():
        assert info["pieces"] == 1, part
        assert info["thinnest_mm"] >= max(FDM_04.min_wall, spec.get("min_feature", 0)) - 1e-6, part
    _no_overlaps(fig)
    assert r["stands"]
    assert spec["height_mm"] - 2.5 <= r["height_mm"] <= spec["height_mm"] + 0.5
    assert 4 <= len(r["colours"]) <= 8


@pytest.mark.skipif(not os.path.isdir(RESEARCH), reason="pxart-site's sprites are not here")
@pytest.mark.parametrize("name,smooth", [("thornwick", 0.5)])
def test_cast_figure_prints_smoothed(name, smooth):
    """The hardest of the cast (antlers, a sword and a shield) smoothed: still whole, thick enough, standing."""
    rig = os.path.join(CAST, f"{name}.json")
    with open(rig) as f:
        spec = json.load(f)
    fig = figure_from_file(os.path.join(RESEARCH, spec["sprite"]), rig=rig, smooth=smooth)
    r = report(fig)
    for part, info in r["parts"].items():
        assert info["pieces"] == 1, part
        assert info["thinnest_mm"] >= FDM_04.min_wall - 1e-6, part
    _no_overlaps(fig)
    assert r["stands"]
