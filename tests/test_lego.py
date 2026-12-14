"""--lego minifig: the figure meets the minifig system at its interfaces, sized from the profile."""
import numpy as np
import pytest

from printshop.figures import figure_from_file, report
from printshop.geom import box, cylinder
from printshop.profiles import FDM_04, RESIN

from test_figures import _rig, sprite_file  # noqa: F401  (fixture)

LEGO_STUD = 4.8  # LEGO's own sizes, not the profile's: what the figure has to meet
LEGO_STUD_HEIGHT = 1.7
LEGO_PITCH = 8.0
LEGO_BAR = 3.18


@pytest.fixture(scope="module")
def minifig(tmp_path_factory):
    from test_figures import PALETTE, _grid

    d = tmp_path_factory.mktemp("lego")
    (d / "pal.px").write_text(PALETTE)
    path = d / "hero.px"
    path.write_text("pxart 1\n@palette pal.px\n\n" + "\n".join(_grid()) + "\n")
    return str(path), figure_from_file(str(path), rig=_rig(), lego="minifig")


def test_minifig_is_minifig_height_on_a_one_by_two_sole(minifig):
    _, fig = minifig
    r = report(fig)
    assert r["height_mm"] == pytest.approx(FDM_04.minifig_height, abs=fig.pitch)
    assert fig.lego["sole_studs"] == [2, 1]
    for p in fig.parts:
        assert len(p.solid.decompose()) == 1, p.name
    # The sole is whole studs: 2 x 1 at 8 mm, less the usual gap each side.
    lo, hi = np.array(fig.assembled.bounding_box()).reshape(2, 3)
    sole = fig.assembled ^ box([200, 200, FDM_04.plate_height - 0.01], center=False).translate([-100, -100, 0])
    slo, shi = np.array(sole.bounding_box()).reshape(2, 3)
    assert shi[0] - slo[0] == pytest.approx(2 * LEGO_PITCH - 2 * FDM_04.side_gap, abs=1e-3)
    assert shi[1] - slo[1] == pytest.approx(LEGO_PITCH - 2 * FDM_04.side_gap, abs=1e-3)


@pytest.mark.parametrize("profile", [FDM_04, RESIN], ids=lambda p: p.name)
def test_sole_sits_on_two_studs_eight_mm_apart(minifig, profile):
    path, fig = minifig
    if profile is not FDM_04:
        fig = figure_from_file(path, rig=_rig(), lego="minifig", profile=profile)
    studs = np.array(fig.lego["studs"])
    assert len(studs) == 2 and studs[1, 0] - studs[0, 0] == pytest.approx(LEGO_PITCH)
    assert fig.lego["hole_diameter"] == pytest.approx(LEGO_STUD + 2 * (profile.anti_stud_fit + profile.xy_compensation))
    solid = fig.assembled
    for x, y in studs:
        # A real stud goes in all the way without touching ...
        stud = cylinder(LEGO_STUD_HEIGHT, LEGO_STUD / 2 - 1e-3).translate([x, y, 0])
        assert (solid ^ stud).volume() < 1e-6
        # ... is gripped (a stud 0.1 mm fatter on the radius would hit the wall) ...
        fat = cylinder(LEGO_STUD_HEIGHT, LEGO_STUD / 2 + 0.1 + profile.anti_stud_fit + profile.xy_compensation)
        assert (solid ^ fat.translate([x, y, 0])).volume() > 0.1
        # ... and the hole has a roof at least min_wall thick over it.
        roof = cylinder(profile.min_wall, LEGO_STUD / 2).translate([x, y, fig.lego["hole_depth"]])
        assert (roof - solid).volume() < 1e-3
    # Nothing of the figure hangs below the sole's underside.
    assert np.array(solid.bounding_box())[2] == pytest.approx(0.0, abs=1e-6)


def test_hands_hold_a_lego_bar_snugly(minifig):
    _, fig = minifig
    assert fig.lego["bar"] == LEGO_BAR
    part = {p.name: p.solid for p in fig.parts}
    for name, g in fig.grips.items():
        hand = part[g["part"]]
        c = np.array(g["centre"])
        bar = lambda d: cylinder(4.0, d / 2, segments=64).translate(c - [0, 0, 2.0])  # noqa: E731
        assert (hand ^ bar(LEGO_BAR)).volume() < 1e-6, name  # the bar fits the bore ...
        assert (hand ^ bar(LEGO_BAR + 0.2)).volume() > 0.05, name  # ... with no more than 0.1 mm play
        # It cannot leave through the mouth (narrower than the bar).
        assert (hand ^ bar(LEGO_BAR).translate([0, -0.8, 0])).volume() > 0.05, name


def test_props_carry_a_bar_a_minifig_hand_takes(minifig):
    _, fig = minifig
    staff = next(p for p in fig.parts if p.name == "staff").solid
    c = np.array(fig.grips["hand_r"]["centre"])
    ring_zone = cylinder(3.0, 4.0).translate(c - [0, 0, 1.5])
    held = staff ^ ring_zone
    assert not held.is_empty()
    assert (held - cylinder(3.0, LEGO_BAR / 2).translate(c - [0, 0, 1.5])).volume() < 1e-6


def test_the_default_figure_is_unchanged_by_the_lego_profile_fields(sprite_file):  # noqa: F811
    fig = figure_from_file(sprite_file, rig=_rig(), height_mm=34.0, base=False)
    assert fig.lego is None and "lego" not in report(fig)


def test_lego_mode_combines_with_smoothing(minifig):
    path, _ = minifig
    fig = figure_from_file(path, rig=_rig(), lego="minifig", smooth=1.0)
    assert fig.lego["sole_studs"] == [2, 1]
    for p in fig.parts:
        assert len(p.solid.decompose()) == 1, p.name
    for x, y in fig.lego["studs"]:
        assert (fig.assembled ^ cylinder(LEGO_STUD_HEIGHT, LEGO_STUD / 2 - 1e-3).translate([x, y, 0])).volume() < 1e-6
