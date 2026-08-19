# arseniy-gift

A Blender script that generates a low-poly, 3D-print-ready figurine of the
straw-hat cosplay outfit from the reference photo: straw boater with a red
band, glasses, red sleeveless vest with three yellow buttons, blue shorts with
rolled white cuffs, flip-flop sandals, one hand thumbs-up and the other on the
hip, standing on a round display base.

Everything is generated procedurally from primitives — there is no mesh asset
to download, and every proportion is a named constant you can tune.

Proportions are matched to the reference: a slim adult of roughly 7.3 heads,
with the shorts hem landing at the knee at the same fraction of total height as
the photo. That head-to-body ratio is what keeps the figure from reading as a
chibi/Funko caricature — it is the single setting that most affects the
likeness, and it lives in the vertical landmark block at the top of the
script.

> The face is a generic stylised low-poly face. This models the **costume**,
> not a likeness of any particular person.

## Running it

```bash
blender --background --python blender/straw_hat_figurine.py
blender --background --python blender/straw_hat_figurine.py -- --height 120 --preview
```

No Blender install? The script also runs against the `bpy` pip module
(Python 3.11):

```bash
pip install bpy
python blender/straw_hat_figurine.py --height 120 --preview
```

Options go after `--` when launched through the Blender executable, and
directly on the command line when run through `bpy`.

| Option | Default | What it does |
| --- | --- | --- |
| `--height MM` | `90` | Total printed height, including base and hat |
| `--out DIR` | `out` | Output directory |
| `--detail low\|normal\|high` | `normal` | Facet density |
| `--no-glasses` | off | Omit the glasses |
| `--no-base` | off | Omit the round display base |
| `--scar` | off | Add the classic under-eye scar |
| `--no-split` | off | Skip the per-colour STL files |
| `--preview` | off | Render a four-view turnaround to PNG |
| `--save-blend` | off | Also write `figurine.blend` |

## What it writes

```
out/figurine.stl        single watertight solid — this is the one to slice
out/parts/<group>.stl   one solid per colour, for multi-material printing
out/figurine.obj/.mtl   coloured preview
out/preview_*.png       turnaround renders (with --preview)
```

STL units are millimetres, so the model drops into any slicer at the right
size with no rescaling.

## Printing notes

- **Single colour:** slice `figurine.stl`. At the default 90 mm it is about
  12 cm³ of material and needs no supports beyond the hat brim.
- **Multi colour:** load everything in `parts/`. The sixteen colour groups are
  an exact partition of the same solid — neighbouring parts share surfaces
  with no overlaps and no gaps, so they reassemble perfectly. The run report
  prints how far the summed part volumes drift from the merged solid; it
  should read ~0.01%.
- **Feature sizes** are clamped to the print scale: `MIN_FEATURE_MM` (1.2 mm)
  for free-standing parts — sandal straps, thumb, buttons — and
  `MIN_DETAIL_MM` (0.6 mm) for relief braced by the surface behind it, such as
  the glasses rims, brows and mouth. The second is deliberately finer: it is
  raised lettering-style detail sitting on a solid face, not a free-standing
  wall, so it survives at sizes a standalone feature would not. It is
  comfortable on resin and about 1.5 extrusion widths on a 0.4 mm FDM nozzle.
- **Print at 90 mm or above.** The head is only about 11 mm tall at 90 mm, so
  the clamps above are what set how fine the face can look — the glasses
  frames in particular are near their floor there and read chunkier than the
  reference. They get closer to the photo the larger you print; at 150 mm they
  are comfortably in proportion. Below ~70 mm the clamps start visibly
  inflating small details, and if the glasses grow enough to crowd the brows
  the brows are dropped automatically rather than buried.

## Design notes

The interesting part of this script is not the modelling, it is keeping the
result **manifold**. A few things that turned out to matter:

**Carving order replaces hand-authored booleans.** Parts are grouped by colour
and carved against each other in the fixed priority order in `GROUP_PRIORITY`,
most dominant first. Because arms outrank the vest, they punch their own
armholes; because the neck outranks it too, it opens its own collar. Only the
V-neck needs an explicit cutter.

**Exact booleans hate coincidence.** Blender's exact solver emits non-manifold
edges whenever it is handed geometry that is tangent or coplanar, and the
damage then propagates into every group carved later. Three separate outbreaks
all traced back to this:

- Relief that stopped *flush* with the surface it was cutting (the mouth landed
  0.0001 units from the face). Detail now crosses surfaces by a clear margin.
- Exactly mirrored left/right parts meeting at `x=0`, and cap planes shared
  between concentric parts. Every part is now displaced by a deterministic
  sub-micron `EPS_JITTER` — about 2 µm at print scale, far below any printer's
  resolution — which destroys the exact coincidence and nothing else. That
  offset is keyed on the part's *name* rather than a build counter, so
  omitting a part with `--no-base` cannot re-roll the offsets of everything
  built after it and tip an unrelated boolean into failure.
- Two pieces of face relief sharing the same surface offset. Each now uses a
  distinct `(out, into)` pair.

**The report describes the file, not the mesh.** Blender's `edge.is_manifold`
trusts vertex identity, so two shells joined through duplicate vertices look
clean to it — while an STL, which has no vertex identity, is judged by position
and comes out non-manifold. The check therefore merges by position and counts
the *triangulated* mesh, so what the run prints is what a validator will say
about the exported file. It reports two different things:

- `holes` — edges used an odd number of times. Real gaps; the model would not
  print. This must be zero, and is.
- `touching` — edges used more than twice: two shells meeting along a line.
  The solid is still closed and slices correctly, but strict validators
  (Netfabb, some print services) flag it.

Below about 70 mm the merged solid can pick up a single `touching` edge as the
minimum-feature clamps distort proportions. It still slices; the run tells you
when it happens.
