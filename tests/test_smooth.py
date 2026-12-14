"""The smooth knob: 0 is the voxel figure exactly; above it the surface softens while every part stays one
printable piece, as thick as the voxels were made, flat on the bed, coloured, and with exact joints."""
import numpy as np
import pytest

from printshop.checks import check, thinnest_feature
from printshop.figures import figure_from_file, report
from printshop.geom import cylinder, place
from printshop.joints import PEG_BULB, PEG_DIAMETER, PEG_LENGTH
from printshop.profiles import FDM_04
from printshop.smooth import edt, marching_tets

from test_figures import _no_overlaps, _rig, _trapped, sprite_file  # noqa: F401  (fixture)

KNOBS = [0.5, 1.0]


@pytest.fixture(scope="module")
def figures(tmp_path_factory):
    """The test figure, rigged, at smooth 0 and at each knob value (built once: smoothing takes seconds)."""
    from test_figures import PALETTE, _grid

    d = tmp_path_factory.mktemp("smooth")
    (d / "pal.px").write_text(PALETTE)
    path = d / "hero.px"
    path.write_text("pxart 1\n@palette pal.px\n\n" + "\n".join(_grid()) + "\n")
    return {s: figure_from_file(str(path), rig=_rig(), height_mm=34.0, base=False, smooth=s) for s in [0.0] + KNOBS}


def _socket_shell_missing(fig, p=FDM_04):
    """mm3 of the wall round each swivel's socket (min_wall thick) that its part does not fill."""
    part = {q.name: q.solid for q in fig.parts}
    out = {}
    for n, j in fig.joints.items():
        rb = PEG_DIAMETER / 2 + PEG_BULB + 0.1 + p.xy_compensation
        length = PEG_LENGTH + 0.3
        shell = cylinder(length + p.min_wall - 0.5, rb + p.min_wall).translate([0, 0, 0.5])
        z = np.array(j["axis"], float)
        x = np.cross(z, [0, 1, 0] if abs(z[1]) < 0.9 else [1, 0, 0])
        x /= np.linalg.norm(x)
        out[n] = (place(shell, np.column_stack([x, np.cross(z, x), z]), j["mouth"]) - part[j["socket"]]).volume()
    return out


def test_marching_tetrahedra_make_a_closed_sphere():
    x, y, z = np.mgrid[:40, :40, :40]
    f = np.sqrt((x - 20.0) ** 2 + (y - 20) ** 2 + (z - 20) ** 2) - 12.3
    s = marching_tets(f, [0, 0, 0], 1.0)
    assert s.genus() == 0 and len(s.decompose()) == 1
    assert s.volume() == pytest.approx(4 / 3 * np.pi * 12.3 ** 3, rel=0.01)


def test_distance_transform_is_euclidean():
    m = np.zeros((30, 30, 30), bool)
    m[15, 15, 15] = True
    d = edt(m, 20)
    assert d[15 + 3, 15 + 4, 15] == pytest.approx(5.0)
    assert d[15 + 2, 15 + 3, 15 + 6] == pytest.approx(7.0)


def test_smooth_zero_is_the_voxel_figure(figures, sprite_file):  # noqa: F811
    plain = figure_from_file(sprite_file, rig=_rig(), height_mm=34.0, base=False)
    for a, b in zip(plain.parts, figures[0.0].parts):
        assert len(a.objects) == len(b.objects)
        for (ca, ma), (cb, mb) in zip(a.objects, b.objects):
            assert ca == cb
            assert np.array_equal(ma.to_mesh().vert_properties, mb.to_mesh().vert_properties)
        assert b.thinnest_mm is None
    assert "smooth" not in report(figures[0.0])


def test_smooth_is_a_knob_from_zero_to_one(sprite_file):  # noqa: F811
    with pytest.raises(ValueError):
        figure_from_file(sprite_file, height_mm=34.0, smooth=1.5)


@pytest.mark.parametrize("knob", KNOBS)
def test_smoothed_parts_are_whole_thick_and_stand(figures, knob):
    fig = figures[knob]
    r = report(fig)
    assert r["smooth"] == knob and r["stands"]
    for p in fig.parts:
        c = check(p.solid.transform(p.print_pose()))
        assert c.pieces == 1, p.name
        assert r["parts"][p.name]["thinnest_mm"] >= FDM_04.min_wall - 1e-9, p.name
    _no_overlaps(fig)
    assert r["height_mm"] == pytest.approx(report(figures[0.0])["height_mm"], abs=fig.pitch)


@pytest.mark.parametrize("knob", KNOBS)
def test_smoothing_softens_the_surface_and_keeps_the_colours(figures, knob):
    for a, b in zip(figures[0.0].parts, figures[knob].parts):
        assert b.solid.surface_area() < a.solid.surface_area(), a.name  # the terraces are gone
        assert b.solid.volume() == pytest.approx(a.solid.volume(), rel=0.25), a.name
        assert {c for c, _ in b.objects} == {c for c, _ in a.objects}, a.name  # the eyes are still there
    # Smoother at 1 than at 0.5.
    area = {k: sum(p.solid.surface_area() for p in figures[k].parts) for k in KNOBS}
    assert area[1.0] < area[0.5]


@pytest.mark.parametrize("knob", KNOBS)
def test_joints_stay_exact_when_smoothed(figures, knob):
    fig, crisp = figures[knob], figures[0.0]
    # The wall round every socket is as whole as on the voxel figure.
    for n, miss in _socket_shell_missing(fig).items():
        assert miss == pytest.approx(_socket_shell_missing(crisp)[n], abs=0.05), n
    assert fig.joints == crisp.joints and fig.grips == crisp.grips
    part = {p.name: p.solid for p in fig.parts}
    assert part["arm_r"].min_gap(part["staff"], 1.0) < 0.2
    assert _trapped(part["arm_r"], part["staff"], [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0)])
    assert _trapped(part["body"], part["arm_r"], [(0.6, 0, 0), (0, 0, 1), (0, 1, 0)])
    assert _trapped(part["body"], part["arm_l"], [(-0.6, 0, 0), (0, 0, -1), (0, -1, 0)])
    assert _trapped(part["body"], part["head"], [(0, 0, 0.6), (1, 0, 0), (0, 1, 0)])


@pytest.mark.parametrize("knob", KNOBS)
def test_smoothed_parts_still_sit_flat(figures, knob):
    """Each part keeps a flat face on the bed: about as much contact as the voxels had."""
    for a, b in zip(figures[0.0].parts, figures[knob].parts):
        def contact(p):
            m = p.solid.transform(p.print_pose())
            lo = np.array(m.bounding_box())[2]
            return m.slice(lo + 0.05).area()
        assert contact(b) >= 0.5 * contact(a), a.name


def test_smoothed_statue_is_one_piece_with_no_thin_features(sprite_file):  # noqa: F811
    fig = figure_from_file(sprite_file, height_mm=34.0, base=False, smooth=1.0)
    body = fig.parts[0].solid
    assert len(body.decompose()) == 1 and report(fig)["stands"]
    # Measured on the finished solid, independently of the grid the surface was made on.
    assert thinnest_feature(body, 0.15, [FDM_04.min_wall - 0.15]) > 0


@pytest.mark.parametrize("knob", [0.0] + KNOBS)
def test_measures_without_a_union_agree_with_the_union(figures, knob):
    """A smoothed part's union can exhaust memory (Sister Mallow's body took over 12 GB), so the checks
    measure its colours without one. They must agree with the union where the union is cheap."""
    from printshop.checks import stability
    fig = figures[knob]
    for p in fig.parts:
        u = p.solid
        assert p.pieces() == len(u.decompose()), p.name
        assert p.volume() == pytest.approx(u.volume(), rel=1e-6), p.name
        assert np.allclose(p.bounds(), np.array(u.bounding_box()).reshape(2, 3)), p.name
    s_list, m_list = stability(fig.solids)
    s_union, m_union = stability(fig.assembled)
    assert s_list == s_union and m_list == pytest.approx(m_union, abs=0.05)
