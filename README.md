# printshop

Code to printable parts. Everything is built as exact solids with
[manifold3d](https://github.com/elalish/manifold), so every output is watertight and slicer-ready, and every
fit is a number in a printer profile rather than a guess baked into a model.

```bash
pip install -e .[dev]
printshop card examples/            # tolerance card: five 2x2 plates sweeping stud/tube fit (1-5 dimples)
printshop joints examples/          # print-in-place hinge + captured ball joint test pieces
printshop brick 2x4 brick.stl       # a 2x4 brick (--plates 1 for a plate)
printshop figure hero.px out/       # a pixel-voxel statue of a .px sprite (or a 1x PNG)
printshop figure hero.px out/ --rig hero.json   # jointed: head and arms on swivels, grip hands, props
printshop figure hero.px out/ --rig hero.json --smooth 0.6   # softer: 0 crisp voxels ... 1 a sculpted toy
printshop figure hero.px out/ --rig hero.json --lego minifig # minifig height, LEGO bar hands, a 1x2 sole on studs
python examples/cast.py out/        # the pxart blog's cast (sprites from a pxart-site checkout)
pytest
```

Each command writes an STL (all parts), a 3MF (separate named, coloured objects for multi-colour printers)
and a shaded PNG preview.

## What's here

| Module | What it does |
|---|---|
| `profiles.py` | The numbers that decide fit: stud/tube sizes, wall, joint clearance, XY compensation. `fdm-0.4` and `resin` starting points. |
| `bricks.py` | Bricks and plates on the common 8 mm stud grid; tolerance card. |
| `joints.py` | Print-in-place hinge and captured ball-and-socket (with a cone limit); snap pegs and sockets, and the C-clip hand and bar for assembled figures. |
| `figures.py` | Pixel-voxel figures from sprites: a statue, or a rigged figure in parts (see below). |
| `smooth.py` | The `--smooth` knob: a blurred distance field of the voxels, remeshed by marching tetrahedra (numpy only). |
| `checks.py` | One piece? Stands up (centre of mass inside the footprint, with margin)? Size, volume. |
| `export.py` | Binary STL and multi-object, multi-colour 3MF. |
| `preview.py` | Software-rendered PNG previews (no GPU or Blender needed). |

Tests check that bricks are one solid at nominal size, that joint parts are separate with exactly the
profile's clearance, and that a hinge leaf or a ball cannot be pulled out.

## Figures from pixel art

`printshop figure` turns a front-facing sprite into a figurine one voxel per pixel. Each column of pixels
is pushed back into a slab that grows deeper away from the silhouette's edge, so bodies come out rounded and
limbs thinner. Colours merge to a handful (`--colours`), each its own object in the 3MF; small islands of
colour (eyes, buttons, a muzzle) stay on the front, so the back of a head has no face. Thin features are
thickened to the profile's `min_wall` (or `--min-feature`), and every depth terrace is kept as wide, so no
wall of the voxels is thinner.

A rig (JSON; the cast's are in `examples/cast/`) cuts the sprite into parts by rectangles and palette keys:

- **head** on a neck swivel and **arms** on shoulder swivels: split snap pegs in teardrop sockets, pressed
  together after printing and posed by friction;
- **grips**: hands that are C-clips round the 3.2 mm bar (`pin_diameter`), on an arm or fixed to the body;
- **props** lifted out of the sprite, each carrying that bar where its hand holds it, so any figure can hold
  any prop (and brick-system accessories on the same bar).

Parts are moved apart by `joint_clearance`, never shaved. Bodies, heads and arms print upright; props print
lying on their flat backs, with no support. A round base with the name embossed is added with `--base`, or
when the figure would not stand on its own feet. The STL and 3MF hold the parts laid out to print (in the 3MF
each part is one object made of its colours); `NAME.png` shows the figure assembled, `NAME-plate.png` the
plate. The JSON report gives each part's thinnest wall, an estimate of the area needing support, and what
the build had to change.

### Smoothing (`--smooth`, 0 to 1)

0 is the pixel-voxels exactly (byte-for-byte what it was before the knob). Above 0 each part's voxels become a
signed distance field on a finer grid (cells of about 0.2 mm), the field is blurred, and the surface is
extracted again by marching tetrahedra, which always closes. At 1 the blur is 1.3 pixels wide: terraces and
stair-steps are gone and the figure reads as a soft vinyl toy; the colours still follow the pixels.

- **Nothing gets thinner than it was made.** A feature of half-thickness r is blurred by at most 0.4 r, so a
  staff or an antler is rounded, not thinned, and a pillowed body keeps its silhouette while its broad faces
  smooth out. Each part's thinnest feature is measured on the new surface (`thinnest_mm` in the report).
- **Flat on the bed.** The field is mirrored about the face a part prints on before it is blurred, so soles,
  the head's underside and a prop's back stay flat.
- **Joints are not smoothed.** Pegs, sockets, grip rings and bars and the base are added after smoothing with
  the same dimensions as at 0, and the walls round each socket keep their voxels.

It costs time: about half a minute to a minute per cast figure at 0.5 to 1, against a second at 0.

### Brick-system figures (`--lego minifig`)

What a default figure already shares with the minifig system, measured: a hand's bore is 3.40 mm round the
3.2 mm bar (fdm-0.4), so a 3.18 mm bar clicks in past the 2.72 mm mouth but slides and spins freely; a prop's
bar is 3.10 mm, which a minifig hand will take, loosely. Nothing else matches: the figures are 52 to 68 mm tall
(a minifig is about 40), the base is a round disc with no studs or anti-studs, and the neck and shoulders are
our own 3 mm snap pegs, not the minifig's neck stud or arm pins.

`--lego minifig` changes the interfaces, not the art:

- **Height**: the profile's `minifig_height` (40 mm, sole included) unless `--height` is given.
- **Hands and bars** for the 3.18 mm bar: bore 3.18 + 2 x (`lego_grip_fit` + `xy_compensation`), so minifig
  equipment stays where it is posed; props carry a bar a minifig hand grips.
- **A sole of whole studs** under the feet (two wide and one deep, like a minifig's legs, or more if the feet
  are wider), a plate (3.2 mm) tall, with an anti-stud hole (4.8 + 2 x (`anti_stud_fit` + `xy_compensation`),
  1.9 mm deep) under every stud. It replaces the round base. The tolerances are per profile: FDM and resin
  differ; calibrate them like the card's.

What it can't do: sit in a seat (a minifig sits by hinging at the hips; these bodies are one piece from the
waist down), take minifig heads, hair or neck accessories (the neck is our snap peg), or keep a sprite's
proportions and a minifig's at once (a big head or antlers leave a small body at 40 mm).

## Calibrating a printer

1. Print `printshop card` and `printshop joints` with the starting profile.
2. Press each card plate onto a real plate, and a real 2x2 onto it. Count the dimples on the one that clicks
   and holds without splitting; that sets `stud_delta` / `tube_delta` for the profile.
3. Work the joint pieces free. If they are fused, raise `joint_clearance`; if sloppy, lower it.
4. Save the result as a named profile in `profiles.py`. Everything else picks it up.

## Roadmap

1. **Calibrate** on the first printer (above).
2. **Burritos.** Export Chaotic Attack characters from `buildBurrito()` (three.js primitives) as parts and
   colours, thicken zero-thickness planes, fuse, and give them a socket base that fits the stud grid, so they
   stand on a plate. Multi-colour 3MF.
3. **Brick-system figures and accessories.** Hands that grip the 3.2 mm bar, accessories built on that bar,
   heads on studs, hip pins.
4. **Articulated rabbitstew champions.** Bodies come from `build_model()`; each joint becomes a printed joint
   at its MuJoCo anchor and axis: hinge to a pin hinge with stops at the joint range, ball to a captured
   socket with a cone limit, weld to fused. MuJoCo can sweep each printed joint through its range to check
   that no parts collide. First case is RBT-19 P-801 holistic generation 590: three moving joints (two ball,
   one hinge at ±37°), thinnest jointed part 0.119 m. A 12 mm ball housing needs about 100 mm per model metre,
   so roughly a 12-13 cm figure. Its two ball joints are unlimited in the simulation, which a printed socket
   cannot be, so the print needs a cone limit the simulation never had.
5. **Stability in MuJoCo** for posed figures: drop the print onto a floor and see whether it stays up.

Brick compatibility is with the stud system only. Do not name or sell anything as LEGO.
