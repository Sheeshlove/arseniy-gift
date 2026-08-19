#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Low-poly straw-hat cosplay figurine generator for Blender.
==========================================================

Builds a stylised, faceted figurine of the costume in the reference photo --
straw boater hat, glasses, red sleeveless vest with three yellow buttons, blue
shorts with rolled white cuffs, flip-flop sandals, one hand thumbs-up and one
hand on the hip -- standing on a round display base, and writes 3D-print-ready
meshes.

The face is a generic stylised low-poly face; this models the *costume*, not a
likeness of any particular person.

Print-oriented design decisions
-------------------------------
* Every part is generated as a closed, manifold solid. Parts are then carved
  against each other in a fixed priority order (`GROUP_PRIORITY`) so the
  finished model is an exact partition of space: neighbouring colour groups
  share surfaces with zero overlap and zero gaps. Ordering the arms above the
  vest is what lets them punch their own armholes, and the neck open its own
  collar, without hand-authored cutters.
* Nothing floats. Glasses attach through their temples, sandal straps land on
  the soles, the figure is welded into the base.
* Thin features are clamped to the print scale: `MIN_FEATURE_MM` for
  free-standing parts, `MIN_DETAIL_MM` for relief braced by the surface behind
  it, so the model stays printable when scaled down.
* Neutral stance with both feet planted; no overhang needs support beyond the
  hat brim.

Keeping it manifold
-------------------
Blender's exact boolean solver emits non-manifold edges whenever it is handed
*coincident* geometry, and the damage propagates into every group carved after
it. Three rules keep that from happening, and breaking any one of them
reliably tears holes in the result:

1. Relief must cross the surface it cuts by a clear margin -- never stop flush
   with it (see `face_relief`).
2. No two parts may share an exact plane, and exact left/right mirrors must not
   meet cleanly at x=0 (see `EPS_JITTER`).
3. Two pieces of face relief that overlap must use different surface offsets
   (see `face_relief`).

Usage
-----
    blender --background --python straw_hat_figurine.py
    blender --background --python straw_hat_figurine.py -- --height 120 --out ./out

    # or, with the `bpy` pip module installed:
    python straw_hat_figurine.py --height 120

Options (after `--` when run through the Blender executable)::

    --height MM     total printed height incl. base and hat   (default 90)
    --out DIR       output directory                          (default ./out)
    --detail LEVEL  low | normal | high                       (default normal)
    --no-glasses    omit the glasses
    --no-base       omit the round display base
    --scar          add the classic under-eye scar
    --no-split      skip the per-colour STL files
    --preview       render a four-view turnaround to PNG
    --save-blend    also write figurine.blend

Outputs
-------
    <out>/figurine.stl            single watertight solid, ready to slice
    <out>/parts/<group>.stl       one solid per colour, for multi-material
    <out>/figurine.obj/.mtl       coloured preview
    <out>/preview_*.png           turnaround renders, with --preview
    <out>/figurine.blend          optional

STL units are millimetres, so the files load into a slicer at the right size.
"""

import argparse
import math
import os
import sys

import bpy
import bmesh
from mathutils import Euler, Matrix, Vector

# ---------------------------------------------------------------------------
# Proportions
# ---------------------------------------------------------------------------
# Everything below is expressed in "body units" (BU): 1.0 BU == the sole-to-crown
# height of the figure, excluding the hat and the base. The whole model is
# uniformly scaled once at the end so its real bounding height matches --height.
#
# Axes: +Z up, the character faces -Y (Blender's convention), so the character's
# left hand is at +X and their right hand at -X.

TOTAL_H_ESTIMATE = 1.091   # sole-to-hat-top plus base, used for pre-scale sizing
MIN_FEATURE_MM = 1.2       # free-standing rods and straps
MIN_DETAIL_MM = 0.6        # rims and relief braced by the surface behind them

# Left/right parts are exact mirrors, so where they meet at x=0 the solver gets
# perfectly coincident vertices and edges -- the same degeneracy as tangency,
# and the reason the cuffs, shorts legs and ears used to fuse badly. Nudging
# every part by a deterministic fraction of a micron destroys the exact
# coincidence while moving nothing by a visible or printable amount (the worst
# case is ~2 um at a 90 mm print height).
EPS_JITTER = 3e-6

# Vertical landmarks: the soles sit at 0.0 and the crown at 1.0 by definition.
# Tuned to the reference photo's build -- a slim adult of about 7.3 heads, with
# the chin at 0.863. Shortening the head is what stops the figure reading as a
# chibi/Funko caricature; the horizontal half-widths below are scaled to match.
Z_ANKLE = 0.042
Z_KNEE, Z_HEM = 0.280, 0.302
Z_CROTCH, Z_HIP = 0.475, 0.535
Z_WAIST, Z_CHEST = 0.600, 0.715
Z_SHOULDER, Z_NECK = 0.812, 0.832
Z_CHIN, Z_EYE = 0.863, 0.925
# The hairline must clear the brows, or the brow relief lands inside the hair
# cap (both near-black) and simply disappears.
Z_HAIRLINE = 0.962

# horizontal landmarks
X_HIP_JOINT = 0.046
X_FOOT = 0.066

MATERIALS = {
    "skin_body":  (0.93, 0.76, 0.63),
    "skin_arms":  (0.93, 0.76, 0.63),
    "skin_head":  (0.93, 0.76, 0.63),
    "hair":       (0.05, 0.04, 0.05),
    "vest":       (0.78, 0.05, 0.06),
    "buttons":    (0.97, 0.74, 0.09),
    "shorts":     (0.09, 0.22, 0.66),
    "cuffs":      (0.95, 0.95, 0.94),
    "hat_straw":  (0.85, 0.68, 0.34),
    "hat_band":   (0.70, 0.06, 0.07),
    "sandal":     (0.42, 0.28, 0.17),
    "straps":     (0.04, 0.04, 0.04),
    "eye_white":  (0.96, 0.96, 0.95),
    "eye_dark":   (0.05, 0.04, 0.04),
    "glasses":    (0.10, 0.10, 0.12),
    "base":       (0.16, 0.16, 0.18),
}

# Carving order, most dominant first. A group is cut by every group above it,
# which is what lets the arms punch their own armholes through the vest and the
# neck open its own collar without a single hand-authored boolean cutter.
GROUP_PRIORITY = [
    "buttons",
    "glasses",
    "eye_dark",
    "eye_white",
    "hat_band",
    "hat_straw",
    "hair",
    "skin_head",
    "straps",
    "skin_arms",
    "cuffs",
    "vest",
    "shorts",
    "sandal",
    "skin_body",
    "base",
]

GROUPS = {}      # group name -> [objects]
_UNIT_MM = 1.0   # millimetres per body unit, filled in by main()


def min_feature():
    """Smallest safe thickness, in body units, for the requested print size."""
    return MIN_FEATURE_MM / _UNIT_MM


def min_detail():
    """As `min_feature`, but for relief that is backed by solid geometry."""
    return MIN_DETAIL_MM / _UNIT_MM


def thin(value):
    """Clamp a braced detail thickness up to the printable minimum."""
    return max(value, min_detail())


# ---------------------------------------------------------------------------
# Mesh construction helpers
# ---------------------------------------------------------------------------

def part_jitter(name):
    """A deterministic sub-micron offset that breaks exact mirror symmetry.

    Keyed on the part's name, not a running counter: with a counter, omitting
    one part (--no-base) shifts the offset of every part built after it, which
    silently re-rolls the whole model's boolean behaviour and can tip a
    marginal case into a torn mesh. By name, a part's offset depends only on
    itself, so the feature toggles cannot perturb unrelated geometry.
    """
    h = 2166136261
    for ch in name:
        h = ((h ^ ord(ch)) * 16777619) & 0xFFFFFFFF
    return (((h % 11) - 5) * EPS_JITTER,
            (((h >> 8) % 13) - 6) * EPS_JITTER,
            (((h >> 16) % 17) - 8) * EPS_JITTER)


def make_obj(name, verts, faces, group):
    """Build an object from raw geometry, clean it, and file it under a group."""
    jx, jy, jz = part_jitter(name)
    verts = [(v[0] + jx, v[1] + jy, v[2] + jz) for v in verts]
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(v) for v in verts], [], [tuple(f) for f in faces])
    me.validate(verbose=False)

    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-6)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(me)
    bm.free()

    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    GROUPS.setdefault(group, []).append(ob)
    return ob


def loft(rings, cap_start=True, cap_end=True):
    """Bridge a list of equally-sized vertex rings into a closed tube."""
    n = len(rings[0])
    verts = []
    for ring in rings:
        if len(ring) != n:
            raise ValueError("loft() rings must all have the same length")
        verts.extend(ring)

    faces = []
    for i in range(len(rings) - 1):
        a, b = i * n, (i + 1) * n
        for k in range(n):
            k2 = (k + 1) % n
            faces.append((a + k, a + k2, b + k2, b + k))

    if cap_start:
        faces.append(tuple(range(n - 1, -1, -1)))
    if cap_end:
        base = (len(rings) - 1) * n
        faces.append(tuple(base + k for k in range(n)))
    return verts, faces


def ring_superellipse(z, hw, hd, n, e=1.0, cx=0.0, cy=0.0):
    """A rounded-rectangle ring in the XY plane. e=1 is an ellipse, e<1 boxier."""
    pts = []
    for i in range(n):
        t = 2.0 * math.pi * i / n
        c, s = math.cos(t), math.sin(t)
        x = cx + hw * math.copysign(abs(c) ** e, c)
        y = cy + hd * math.copysign(abs(s) ** e, s)
        pts.append((x, y, z))
    return pts


def path_frames(points):
    """Parallel-transport frames along a polyline, so swept tubes do not twist."""
    pts = [Vector(p) for p in points]
    n = len(pts)
    tangents = []
    for i in range(n):
        if i == 0:
            t = pts[1] - pts[0]
        elif i == n - 1:
            t = pts[-1] - pts[-2]
        else:
            t = pts[i + 1] - pts[i - 1]
        if t.length < 1e-9:
            t = Vector((0.0, 0.0, 1.0))
        tangents.append(t.normalized())

    ref = Vector((1.0, 0.0, 0.0))
    if abs(tangents[0].dot(ref)) > 0.9:
        ref = Vector((0.0, 1.0, 0.0))
    normals = [(ref - tangents[0] * ref.dot(tangents[0])).normalized()]
    for i in range(1, n):
        t0, t1 = tangents[i - 1], tangents[i]
        axis = t0.cross(t1)
        nrm = normals[-1]
        if axis.length > 1e-8:
            nrm = Matrix.Rotation(t0.angle(t1), 3, axis.normalized()) @ nrm
        nrm = nrm - t1 * nrm.dot(t1)
        normals.append(nrm.normalized() if nrm.length > 1e-9 else normals[-1])

    binormals = [tangents[i].cross(normals[i]).normalized() for i in range(n)]
    return normals, binormals


def tube_rings(points, radii, sides=8, squash=1.0, phase=0.0):
    """Sweep circular rings along a polyline path."""
    normals, binormals = path_frames(points)
    rings = []
    for i, p in enumerate(points):
        c = Vector(p)
        r = radii[i]
        sq = squash[i] if isinstance(squash, (list, tuple)) else squash
        ring = []
        for k in range(sides):
            a = 2.0 * math.pi * k / sides + phase
            ring.append(tuple(c + normals[i] * (math.cos(a) * r)
                              + binormals[i] * (math.sin(a) * r * sq)))
        rings.append(ring)
    return rings


def tube(name, points, radii, group, sides=8, squash=1.0, phase=0.0):
    verts, faces = loft(tube_rings(points, radii, sides, squash, phase))
    return make_obj(name, verts, faces, group)


def revolve(name, profile_rz, group, segments=24, cx=0.0, cy=0.0):
    """Revolve a *closed* (r, z) loop about the Z axis -> a solid ring."""
    m = len(profile_rz)
    verts, faces = [], []
    for s in range(segments):
        a = 2.0 * math.pi * s / segments
        ca, sa = math.cos(a), math.sin(a)
        for (r, z) in profile_rz:
            verts.append((cx + r * ca, cy + r * sa, z))
    for s in range(segments):
        s2 = (s + 1) % segments
        for j in range(m):
            j2 = (j + 1) % m
            faces.append((s * m + j, s * m + j2, s2 * m + j2, s2 * m + j))
    return make_obj(name, verts, faces, group)


def orient_matrix(forward, up_hint=(0.0, 0.0, 1.0)):
    f = Vector(forward).normalized()
    u = Vector(up_hint)
    if abs(f.dot(u.normalized())) > 0.98:
        u = Vector((0.0, 1.0, 0.0))
    r = f.cross(u).normalized()
    u = r.cross(f).normalized()
    return Matrix((r, f, u)).transposed()


def box(name, center, size, group, rot=None, bevel=0.0, segments=1, forward=None):
    """A beveled cuboid; `forward` orients local +Y along an arbitrary vector."""
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.scale(bm, vec=Vector(size), verts=bm.verts)
    if bevel > 0.0:
        try:
            bmesh.ops.bevel(bm, geom=list(bm.verts) + list(bm.edges),
                            offset=bevel, segments=segments, profile=0.5,
                            affect='EDGES', clamp_overlap=True)
        except TypeError:                                   # very old bmesh API
            bmesh.ops.bevel(bm, geom=list(bm.verts) + list(bm.edges),
                            offset=bevel, segments=segments, profile=0.5)
    if forward is not None:
        bmesh.ops.transform(bm, matrix=orient_matrix(forward).to_4x4(),
                            verts=bm.verts)
    elif rot is not None:
        bmesh.ops.rotate(bm, cent=(0, 0, 0),
                         matrix=Euler(rot, 'XYZ').to_matrix(), verts=bm.verts)
    bmesh.ops.translate(bm, vec=Vector(center), verts=bm.verts)

    verts = [tuple(v.co) for v in bm.verts]
    bm.verts.index_update()
    faces = [tuple(v.index for v in f.verts) for f in bm.faces]
    bm.free()
    return make_obj(name, verts, faces, group)


def spike(name, base_center, tip, base_hw, base_hd, group, sides=4, phase=0.0):
    """A tapered quill -- used for the anime hair fringe."""
    b, t = Vector(base_center), Vector(tip)
    ring_b, ring_t = [], []
    n_, bn = path_frames([b, t])
    for k in range(sides):
        a = 2.0 * math.pi * k / sides + phase
        ring_b.append(tuple(b + n_[0] * (math.cos(a) * base_hw)
                            + bn[0] * (math.sin(a) * base_hd)))
        ring_t.append(tuple(t + n_[1] * (math.cos(a) * base_hw * 0.12)
                            + bn[1] * (math.sin(a) * base_hd * 0.12)))
    verts, faces = loft([ring_b, ring_t])
    return make_obj(name, verts, faces, group)


def rounded_rect_pts(hw, hh, r, corner_seg=2):
    """A closed rounded-rectangle outline in a 2D plane, CCW."""
    r = min(r, hw * 0.9, hh * 0.9)
    corners = [(hw - r, hh - r, 0.0), (-(hw - r), hh - r, math.pi * 0.5),
               (-(hw - r), -(hh - r), math.pi), (hw - r, -(hh - r), math.pi * 1.5)]
    pts = []
    for cx, cy, a0 in corners:
        for i in range(corner_seg + 1):
            a = a0 + (math.pi * 0.5) * i / corner_seg
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


# --- surface-following relief -------------------------------------------------
# The head is a curved loft, so any detail extruded along a fixed Y (eyes,
# brows, glasses) stands ~1.7 mm proud at the outer edge while vanishing at the
# centre -- which is what turns a pair of glasses into ski goggles. These two
# builders instead sample the head surface per vertex, so relief hugs the face.

# (z, half-width, half-depth, superellipse exponent, y-centre) -- build_head
# lofts exactly this table, and head_front_y() evaluates the same surface.
HEAD_RINGS = [
    (0.856, 0.038, 0.041, 0.85, -0.003),
    (0.876, 0.046, 0.050, 0.82, -0.002),
    (0.900, 0.050, 0.056, 0.80, 0.000),
    (0.925, 0.052, 0.058, 0.80, 0.000),
    (0.954, 0.050, 0.056, 0.82, 0.000),
    (0.980, 0.044, 0.050, 0.85, 0.000),
    (0.998, 0.025, 0.027, 0.90, 0.000),
]


def head_front_y(x, z):
    """Y of the face surface at (x, z), from the implicit superellipse."""
    rings = HEAD_RINGS
    if z <= rings[0][0]:
        _, hw, hd, e, cy = rings[0]
    elif z >= rings[-1][0]:
        _, hw, hd, e, cy = rings[-1]
    else:
        for i in range(len(rings) - 1):
            z0, z1 = rings[i][0], rings[i + 1][0]
            if z0 <= z <= z1:
                f = (z - z0) / (z1 - z0)
                hw = rings[i][1] + (rings[i + 1][1] - rings[i][1]) * f
                hd = rings[i][2] + (rings[i + 1][2] - rings[i][2]) * f
                e = rings[i][3] + (rings[i + 1][3] - rings[i][3]) * f
                cy = rings[i][4] + (rings[i + 1][4] - rings[i][4]) * f
                break
    t = min(abs(x) / hw, 0.999)
    return cy - hd * (1.0 - t ** (2.0 / e)) ** (e * 0.5)


def _cap_fan(verts, idx, flip):
    """Triangulate a cap around its centroid; the caps here are not planar."""
    cx = sum(verts[i][0] for i in idx) / len(idx)
    cy = sum(verts[i][1] for i in idx) / len(idx)
    cz = sum(verts[i][2] for i in idx) / len(idx)
    verts.append((cx, cy, cz))
    c = len(verts) - 1
    faces = []
    for k in range(len(idx)):
        a, b = idx[k], idx[(k + 1) % len(idx)]
        faces.append((c, b, a) if flip else (c, a, b))
    return faces


def face_relief(name, outline, group, out=0.006, into=0.014):
    """A solid patch whose front and back both follow the face surface.

    Every piece of relief on the face must use a DISTINCT (out, into) pair.
    Two reliefs sharing an offset have exactly coincident front or back
    surfaces wherever they overlap, and coincident surfaces make the exact
    boolean solver tear holes in the result -- which is how the glasses rim
    used to shred the eye whites, and the two scar bars each other.
    """
    n = len(outline)
    verts = []
    for (x, z) in outline:
        verts.append((x, head_front_y(x, z) - out, z))
    for (x, z) in outline:
        verts.append((x, head_front_y(x, z) + into, z))
    faces = [(k, (k + 1) % n, n + (k + 1) % n, n + k) for k in range(n)]
    faces += _cap_fan(verts, list(range(n)), flip=False)
    faces += _cap_fan(verts, list(range(n, 2 * n)), flip=True)
    return make_obj(name, verts, faces, group)


def frame_ring(name, outer, inner, group, out=0.006, into=0.014):
    """A closed 'picture frame' of relief, hugging the face surface."""
    n = len(outer)
    verts = []
    for pts, dy in ((outer, -out), (outer, into), (inner, into), (inner, -out)):
        for (x, z) in pts:
            verts.append((x, head_front_y(x, z) + dy, z))
    faces = []
    for a0, b0 in ((0, n), (n, 2 * n), (2 * n, 3 * n), (3 * n, 0)):
        for k in range(n):
            k2 = (k + 1) % n
            faces.append((a0 + k, a0 + k2, b0 + k2, b0 + k))
    return make_obj(name, verts, faces, group)


def ellipse_pts(cx, cz, hw, hh, n=10):
    return [(cx + hw * math.cos(2.0 * math.pi * i / n),
             cz + hh * math.sin(2.0 * math.pi * i / n)) for i in range(n)]


def rounded_rect_pts_at(cx, cz, hw, hh, r, corner_seg=2):
    return [(cx + x, cz + z) for (x, z) in rounded_rect_pts(hw, hh, r, corner_seg)]


# ---------------------------------------------------------------------------
# Body parts
# ---------------------------------------------------------------------------

def build_base(seg):
    """Turned round display base with a chamfered rim.

    One capped loft rather than a revolved ring: a revolve leaves a hole down
    the axis needing a plug, and a plug either shares the disc's cap planes
    (coplanar input for the solver) or stands proud of the underside and makes
    the finished piece rock.
    """
    r = 0.205
    verts, faces = loft([
        ring_superellipse(-0.038, r * 0.96, r * 0.96, seg, 1.0),
        ring_superellipse(-0.031, r, r, seg, 1.0),
        ring_superellipse(0.000, r, r, seg, 1.0),
        ring_superellipse(0.005, r * 0.94, r * 0.94, seg, 1.0),
    ])
    make_obj("base_disc", verts, faces, "base")


def build_legs(sides):
    for side, sx in (("r", -1.0), ("l", 1.0)):
        path = [
            (sx * X_HIP_JOINT, 0.000, 0.492),
            (sx * 0.051, 0.000, 0.420),
            (sx * 0.056, 0.000, 0.345),
            (sx * 0.059, 0.000, Z_KNEE),
            (sx * 0.063, -0.003, 0.205),
            (sx * 0.065, 0.000, 0.120),
            (sx * X_FOOT, 0.000, Z_ANKLE),
        ]
        radii = [0.049, 0.045, 0.040, 0.035, 0.036, 0.028, 0.022]
        tube("leg_%s" % side, path, radii, "skin_body", sides=sides)

    # pelvis block tying the two legs together under the shorts
    verts, faces = loft([
        ring_superellipse(0.450, 0.076, 0.054, sides + 2, 0.80),
        ring_superellipse(Z_CROTCH, 0.081, 0.057, sides + 2, 0.80),
        ring_superellipse(Z_HIP, 0.083, 0.059, sides + 2, 0.80),
    ])
    make_obj("pelvis", verts, faces, "skin_body")


FOOT_OUTLINE = [
    (0.000, -0.086), (0.021, -0.076), (0.028, -0.050), (0.026, -0.010),
    (0.023, 0.021), (0.012, 0.038), (-0.012, 0.038), (-0.023, 0.021),
    (-0.026, -0.010), (-0.028, -0.050), (-0.021, -0.076),
]


def _foot_ring(sx, z, scale, dy, toe_out):
    """FOOT_OUTLINE placed in world space, splayed slightly toes-outward."""
    ca, sa = math.cos(toe_out * sx), math.sin(toe_out * sx)
    ring = []
    for (x, y) in FOOT_OUTLINE:
        x2, y2 = x * scale, y * scale + dy
        rx, ry = x2 * ca - y2 * sa, x2 * sa + y2 * ca
        ring.append((sx * X_FOOT + rx, ry, z))
    if sx < 0:                       # keep both feet wound the same way
        ring.reverse()
    return ring


def build_feet():
    toe_out = math.radians(7.0)
    sole_top = 0.017
    for side, sx in (("r", -1.0), ("l", 1.0)):
        # sandal sole
        verts, faces = loft([
            _foot_ring(sx, 0.000, 0.965, 0.0, toe_out),
            _foot_ring(sx, 0.005, 1.000, 0.0, toe_out),
            _foot_ring(sx, sole_top, 1.000, 0.0, toe_out),
        ])
        make_obj("sole_%s" % side, verts, faces, "sandal")

        # foot, tapering back and up into the ankle
        verts, faces = loft([
            _foot_ring(sx, sole_top - 0.002, 0.955, 0.000, toe_out),
            _foot_ring(sx, 0.024, 0.915, 0.007, toe_out),
            _foot_ring(sx, 0.037, 0.800, 0.024, toe_out),
            _foot_ring(sx, 0.052, 0.620, 0.043, toe_out),
        ])
        make_obj("foot_%s" % side, verts, faces, "skin_body")

        # flip-flop V strap plus the toe post
        rad = max(0.008, min_feature() * 0.5)
        cx = sx * X_FOOT
        peak = (cx, -0.043, 0.033)
        tube("strap_%s" % side,
             [(cx - 0.027, -0.007, 0.011), (cx - 0.018, -0.028, 0.027), peak,
              (cx + 0.018, -0.028, 0.027), (cx + 0.027, -0.007, 0.011)],
             [rad] * 5, "straps", sides=6)
        tube("toepost_%s" % side,
             [(cx + sx * 0.005, -0.068, 0.009), (cx + sx * 0.004, -0.056, 0.025), peak],
             [rad * 0.9] * 3, "straps", sides=6)


def build_shorts(sides):
    n = sides + 4
    verts, faces = loft([
        ring_superellipse(Z_WAIST + 0.008, 0.083, 0.060, n, 0.78),
        ring_superellipse(Z_WAIST - 0.030, 0.086, 0.062, n, 0.78),
        ring_superellipse(Z_HIP, 0.093, 0.067, n, 0.78),
        ring_superellipse(Z_CROTCH, 0.099, 0.071, n, 0.78),
        # taper into a gusset that finishes *inside* the two leg tubes -- a
        # flat bottom cap wider than the legs leaves a hard step across the front
        ring_superellipse(0.452, 0.094, 0.056, n, 0.78),
        ring_superellipse(0.430, 0.080, 0.029, n, 0.78),
    ])
    make_obj("shorts_seat", verts, faces, "shorts")

    for side, sx in (("r", -1.0), ("l", 1.0)):
        path = [
            (sx * 0.043, 0.000, 0.492),
            (sx * 0.047, 0.000, 0.464),
            (sx * 0.052, 0.000, 0.420),
            (sx * 0.057, 0.000, 0.360),
            (sx * 0.061, 0.000, Z_HEM + 0.010),
        ]
        tube("shorts_leg_%s" % side, path, [0.051, 0.056, 0.058, 0.056, 0.054],
             "shorts", sides=sides + 2)

        # rolled white cuff, slightly barrelled
        path_c = [
            (sx * 0.0602, 0.000, Z_HEM + 0.028),
            (sx * 0.0610, 0.000, Z_HEM + 0.008),
            (sx * 0.0618, 0.000, Z_HEM - 0.012),
        ]
        tube("cuff_%s" % side, path_c, [0.058, 0.067, 0.058],
             "cuffs", sides=sides + 2)


def build_torso(sides):
    n = sides + 4
    verts, faces = loft([
        ring_superellipse(Z_HIP - 0.030, 0.080, 0.057, n, 0.80),
        ring_superellipse(Z_WAIST, 0.075, 0.053, n, 0.80),
        ring_superellipse(0.660, 0.081, 0.057, n, 0.80),
        ring_superellipse(Z_CHEST, 0.088, 0.062, n, 0.80),
        ring_superellipse(0.775, 0.092, 0.060, n, 0.80),
        ring_superellipse(Z_SHOULDER, 0.085, 0.054, n, 0.82),
        ring_superellipse(Z_NECK + 0.005, 0.060, 0.043, n, 0.85),
    ])
    make_obj("torso", verts, faces, "skin_body")

    # a little pectoral definition, visible in the open V of the vest
    for sx in (-1.0, 1.0):
        verts, faces = loft([
            ring_superellipse(0.678, 0.026, 0.012, 8, 1.0, cx=sx * 0.031, cy=-0.053),
            ring_superellipse(0.706, 0.032, 0.016, 8, 1.0, cx=sx * 0.031, cy=-0.056),
            ring_superellipse(0.734, 0.029, 0.014, 8, 1.0, cx=sx * 0.029, cy=-0.053),
        ])
        make_obj("pec_%s" % ("l" if sx > 0 else "r"), verts, faces, "skin_body")

    # neck
    tube("neck", [(0.0, 0.005, Z_SHOULDER - 0.020), (0.0, 0.003, Z_NECK),
                  (0.0, 0.002, Z_CHIN + 0.006)],
         [0.036, 0.032, 0.031], "skin_head", sides=sides)

    # trapezius wedges, so the neck does not read as a pipe on a slab
    for sx in (-1.0, 1.0):
        box("trap_%s" % ("l" if sx > 0 else "r"),
            (sx * 0.050, 0.008, 0.800), (0.060, 0.060, 0.026),
            "skin_body", rot=(0.0, sx * math.radians(14.0), 0.0), bevel=0.009)


def build_vest(sides):
    n = sides + 4
    verts, faces = loft([
        ring_superellipse(0.560, 0.090, 0.066, n, 0.78),
        ring_superellipse(Z_WAIST, 0.087, 0.064, n, 0.78),
        ring_superellipse(0.665, 0.092, 0.068, n, 0.78),
        ring_superellipse(Z_CHEST, 0.100, 0.072, n, 0.78),
        ring_superellipse(0.778, 0.103, 0.071, n, 0.80),
        ring_superellipse(Z_SHOULDER + 0.006, 0.092, 0.060, n, 0.88),
        ring_superellipse(0.832, 0.074, 0.046, n, 0.92),
    ])
    vest = make_obj("vest_body", verts, faces, "vest")

    # the two pointed front panels that hang below the hem
    for sx in (-1.0, 1.0):
        verts, faces = loft([
            ring_superellipse(0.568, 0.028, 0.019, 8, 0.6,
                              cx=sx * 0.035, cy=-0.053),
            ring_superellipse(0.532, 0.024, 0.016, 8, 0.6,
                              cx=sx * 0.037, cy=-0.051),
            ring_superellipse(0.510, 0.011, 0.009, 8, 0.6,
                              cx=sx * 0.039, cy=-0.050),
        ])
        make_obj("vest_tab_%s" % ("l" if sx > 0 else "r"), verts, faces, "vest")

    # V-neck: a wedge widening upward, cut out of the solid front. The apex
    # sits just above the top button, as in the reference -- the vest is closed
    # below it, so a button above the apex would float in the open V.
    rings = []
    for z, hw in ((0.720, 0.005), (0.750, 0.014), (0.790, 0.026), (0.880, 0.042)):
        rings.append([(-hw, -0.200, z), (hw, -0.200, z),
                      (hw, -0.038, z), (-hw, -0.038, z)])
    verts, faces = loft(rings)
    cutter = make_obj("vest_vcut", verts, faces, "__cutters")
    boolean(vest, cutter, 'DIFFERENCE')
    remove_object(cutter, "__cutters")

    # three buttons down the closure
    br = max(0.014, min_feature())
    for i, z in enumerate((0.700, 0.645, 0.590)):
        depth = 0.0718 - 0.0027 * i
        tube("button_%d" % i,
             [(0.0, -depth + 0.012, z), (0.0, -depth - 0.008, z)],
             [br, br * 0.86], "buttons", sides=8)


def build_arms(sides):
    # Each arm starts as a small ring buried deep in the chest rather than at
    # the shoulder surface: an arm rooted on the surface leaves its flat end cap
    # outside the vest, which reads as a plate stuck to the shoulder. The second
    # ring is the deltoid ball, so no separate shoulder cap is needed.

    # --- character's right arm: elbow bent, thumbs-up in front of the chest ---
    elbow_r = (-0.112, -0.014, 0.656)
    wrist_r = (-0.046, -0.098, 0.690)
    tube("arm_r",
         [(-0.026, 0.004, 0.776), (-0.065, 0.004, 0.796), (-0.094, 0.000, 0.768),
          (-0.108, -0.006, 0.716), elbow_r, (-0.088, -0.058, 0.664), wrist_r],
         [0.026, 0.040, 0.039, 0.032, 0.025, 0.022, 0.020],
         "skin_arms", sides=sides)

    fwd = (Vector(wrist_r) - Vector(elbow_r)).normalized()
    fist_c = Vector(wrist_r) + fwd * 0.020
    box("fist_r", fist_c, (0.038, 0.045, 0.038), "skin_arms",
        forward=fwd, bevel=0.010, segments=2)

    thumb_base = fist_c + Vector((0.0, 0.0, 0.012))
    thumb_tip = thumb_base + Vector((-0.003, -0.004, 0.044))
    tr = max(0.0095, min_feature() * 0.5)
    tube("thumb_r", [tuple(thumb_base - Vector((0.0, 0.0, 0.012))),
                     tuple(thumb_base + Vector((0.0, 0.0, 0.009))),
                     tuple(thumb_tip)],
         [tr, tr, tr * 0.82], "skin_arms", sides=6)

    # --- character's left arm: akimbo, hand resting on the hip ---
    tube("arm_l",
         [(0.026, 0.004, 0.776), (0.065, 0.004, 0.796), (0.097, 0.002, 0.766),
          (0.121, 0.018, 0.714), (0.130, 0.031, 0.666), (0.115, 0.011, 0.614),
          (0.088, -0.012, 0.572)],
         [0.026, 0.040, 0.039, 0.032, 0.025, 0.022, 0.020],
         "skin_arms", sides=sides)

    box("hand_l", (0.086, -0.028, 0.562), (0.026, 0.048, 0.043), "skin_arms",
        rot=(math.radians(12.0), 0.0, math.radians(-10.0)), bevel=0.010, segments=2)


def glasses_dims():
    """Frame thickness and lens half-extents, shared with the brow placement."""
    t = thin(0.006)
    return t, max(0.023, t * 2.3), max(0.014, t * 1.5)


def build_head(sides, want_scar, want_glasses):
    n = sides + 4
    verts, faces = loft([ring_superellipse(z, hw, hd, n, e, cy=cy)
                         for (z, hw, hd, e, cy) in HEAD_RINGS])
    make_obj("head", verts, faces, "skin_head")

    # nose -- needs to clear the face by ~1.5 mm or it vanishes into the facets
    verts, faces = loft([
        ring_superellipse(0.888, 0.012, 0.009, 6, 0.9, cy=-0.050),
        ring_superellipse(0.902, 0.010, 0.008, 6, 0.9, cy=-0.064),
        ring_superellipse(0.915, 0.006, 0.005, 6, 0.9, cy=-0.056),
    ])
    make_obj("nose", verts, faces, "skin_head")

    # ears, kept forward of the sideburns -- hair outranks skin, so an
    # overlapping sideburn would carve the ear clean off
    for side, sx in (("r", -1.0), ("l", 1.0)):
        # kept clear of the sideburn in Y: where hair merely grazes the ear the
        # carve leaves the ear joined to the head along a single edge
        box("ear_%s" % side, (sx * 0.051, 0.006, 0.905), (0.007, 0.017, 0.021),
            "skin_head", rot=(0.0, 0.0, 0.0), bevel=0.005, segments=2)

    # Brows must clear the top of the glasses rim. Where the two merely graze,
    # carving leaves two lobes joined along a single edge -- closed, but
    # non-manifold, and flagged by strict print validators. thin() clamps a
    # full thickness, so halve it for a half-extent.
    brow_half = thin(0.007) * 0.5
    brow_z = 0.933
    if want_glasses:
        brow_z = Z_EYE + glasses_dims()[2] + brow_half + 0.004

    # eyes and brows -- relief that carves its own socket out of the head
    for side, sx in (("r", -1.0), ("l", 1.0)):
        face_relief("eye_%s" % side,
                    ellipse_pts(sx * 0.027, Z_EYE, 0.014, 0.007),
                    "eye_white", out=0.0035, into=0.013)
        face_relief("iris_%s" % side,
                    ellipse_pts(sx * 0.027, Z_EYE, 0.0045, 0.0045),
                    "eye_dark", out=0.006, into=0.015)
        if brow_z + brow_half < Z_HAIRLINE:      # else the hair would eat them
            face_relief("brow_%s" % side,
                        rounded_rect_pts_at(sx * 0.027, brow_z, 0.013,
                                            brow_half, 0.0018),
                        "eye_dark", out=0.005, into=0.011)

    face_relief("mouth",
                rounded_rect_pts_at(0.0, 0.878, 0.013, thin(0.006) * 0.5, 0.0015),
                "eye_dark", out=0.0042, into=0.012)

    if want_scar:
        # the two bars cross, so they need different offsets from each other too
        face_relief("scar_v",
                    rounded_rect_pts_at(-0.032, 0.906, thin(0.005) * 0.5, 0.008,
                                        0.0012),
                    "eye_dark", out=0.0045, into=0.0100)
        face_relief("scar_h",
                    rounded_rect_pts_at(-0.032, 0.899, 0.007,
                                        thin(0.005) * 0.5, 0.0012),
                    "eye_dark", out=0.0055, into=0.0112)


def build_hair(sides):
    n = sides + 4
    verts, faces = loft([
        ring_superellipse(Z_HAIRLINE, 0.055, 0.061, n, 0.80),
        ring_superellipse(0.974, 0.056, 0.062, n, 0.80),
        ring_superellipse(0.986, 0.050, 0.056, n, 0.84),
        ring_superellipse(0.998, 0.031, 0.035, n, 0.88),
        ring_superellipse(1.004, 0.011, 0.012, n, 0.92),
    ])
    make_obj("hair_cap", verts, faces, "hair")

    # nape: a lofted blob that follows the skull, not a slab stuck to the back
    verts, faces = loft([
        ring_superellipse(0.872, 0.027, 0.026, n, 0.82, cy=0.023),
        ring_superellipse(0.898, 0.042, 0.038, n, 0.82, cy=0.022),
        ring_superellipse(0.928, 0.049, 0.044, n, 0.82, cy=0.020),
        ring_superellipse(0.956, 0.048, 0.043, n, 0.82, cy=0.020),
    ])
    make_obj("hair_nape", verts, faces, "hair")

    for side, sx in (("r", -1.0), ("l", 1.0)):
        box("sideburn_%s" % side, (sx * 0.052, 0.034, 0.922),
            (0.014, 0.033, 0.042), "hair", bevel=0.007, segments=2)

    # Forehead fringe: faceted quills. They have to hang below the hat brim to
    # be seen at all, but stop above the brows so they do not mask the eyes.
    for i in range(5):
        a = math.radians(-54.0 + 27.0 * i)
        ca, sa = math.cos(a), math.sin(a)
        bx, by = 0.050 * sa, -0.060 * ca
        tipx, tipy = 0.058 * sa, -0.068 * ca
        # tips overlap the brows solidly rather than grazing them, and stay
        # clear of the glasses rim entirely -- a graze is what leaves shells
        # joined along an edge
        drop = 0.010 - 0.002 * abs(i - 2)
        spike("fringe_%d" % i, (bx, by, 0.968), (tipx, tipy, 0.968 - drop),
              0.015, 0.010, "hair", sides=4, phase=math.pi * 0.25)


def build_hat(seg):
    # Sat 12 units higher than the skull demands, and nudged back, so the brim
    # does not swallow the face in three-quarter and front views.
    brim_out = 0.120
    revolve("hat_brim", [
        (0.050, 0.994), (brim_out, 0.983), (brim_out, 0.973), (0.050, 0.982),
    ], "hat_straw", segments=seg, cy=0.007)

    verts, faces = loft([
        ring_superellipse(0.976, 0.057, 0.061, seg, 1.0, cy=0.007),
        ring_superellipse(1.014, 0.056, 0.059, seg, 1.0, cy=0.007),
        ring_superellipse(1.046, 0.053, 0.056, seg, 1.0, cy=0.007),
        ring_superellipse(1.053, 0.046, 0.049, seg, 1.0, cy=0.007),
    ])
    make_obj("hat_crown", verts, faces, "hat_straw")

    # The band's cap planes must not land on a crown ring (the crown has one at
    # z=1.006): a cap slicing exactly through a ring of the solid it wraps is
    # the same coincident-surface degeneracy as tangency.
    band_t = max(0.008, min_detail())
    verts, faces = loft([
        ring_superellipse(0.988, 0.057 + band_t, 0.061 + band_t, seg, 1.0, cy=0.007),
        ring_superellipse(1.010, 0.056 + band_t, 0.060 + band_t, seg, 1.0, cy=0.007),
    ])
    make_obj("hat_band", verts, faces, "hat_band")


def build_glasses():
    # Two competing constraints: the frame cannot go below MIN_DETAIL_MM and
    # still print, but a frame thicker than the lens half-height closes the
    # opening and the glasses turn into solid dark bars. Sizing the lens off
    # `t` keeps the opening proportional at any --height. The rims are also set
    # flush against the face -- standing them off it reads as ski goggles.
    t, hw, hh = glasses_dims()
    r = 0.005
    for side, sx in (("r", -1.0), ("l", 1.0)):
        cx = sx * 0.027
        frame_ring("lensrim_%s" % side,
                   rounded_rect_pts_at(cx, Z_EYE, hw, hh, r),
                   rounded_rect_pts_at(cx, Z_EYE, hw - t, hh - t,
                                       max(r - t, 0.002)),
                   "glasses", out=0.0075, into=0.005)

        # temple arm, hugging the head and ending inside the hair
        ex = cx + sx * (hw - t * 0.5)
        tube("temple_%s" % side,
             [(ex, head_front_y(ex, Z_EYE) - 0.002, Z_EYE + hh * 0.4),
              (sx * 0.052, -0.021, Z_EYE + 0.005),
              (sx * 0.056, 0.022, Z_EYE + 0.000)],
             [t * 0.32, t * 0.29, t * 0.29], "glasses", sides=6)

    bx = 0.027 - hw + t
    tube("bridge", [(-bx, head_front_y(bx, Z_EYE) - 0.0025, Z_EYE + 0.002),
                    (bx, head_front_y(bx, Z_EYE) - 0.0025, Z_EYE + 0.002)],
         [t * 0.36, t * 0.36], "glasses", sides=6)


# ---------------------------------------------------------------------------
# Boolean assembly
# ---------------------------------------------------------------------------

def deselect_all():
    """The view layer can hand back stale entries right after a free, so the
    operator is the safe path and the loop is only a fallback."""
    try:
        bpy.ops.object.select_all(action='DESELECT')
    except RuntimeError:
        for o in bpy.context.view_layer.objects:
            if o is not None:
                o.select_set(False)


def select_only(ob):
    deselect_all()
    ob.select_set(True)
    bpy.context.view_layer.objects.active = ob


def boolean(target, cutter, operation):
    """Apply one boolean modifier; returns True on success."""
    mod = target.modifiers.new(name="bool", type='BOOLEAN')
    mod.operation = operation
    mod.object = cutter
    mod.solver = 'EXACT'
    for attr, val in (("use_hole_tolerant", True), ("use_self", False)):
        if hasattr(mod, attr):
            setattr(mod, attr, val)
    select_only(target)
    try:
        bpy.ops.object.modifier_apply(modifier=mod.name)
        return True
    except RuntimeError as exc:
        print("  ! boolean %s(%s, %s) failed: %s"
              % (operation, target.name, cutter.name, exc))
        target.modifiers.remove(mod)
        return False


def remove_object(ob, group=None):
    if group and ob in GROUPS.get(group, []):
        GROUPS[group].remove(ob)
    bpy.data.objects.remove(ob, do_unlink=True)
    bpy.context.view_layer.update()


def clean_mesh(ob):
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-6)
    bmesh.ops.dissolve_degenerate(bm, dist=1e-7, edges=bm.edges)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    if bm.calc_volume(signed=True) < 0.0:      # safety net for inside-out shells
        bmesh.ops.reverse_faces(bm, faces=bm.faces)
    bm.to_mesh(ob.data)
    bm.free()


def finalize_mesh(ob):
    """Triangulate once, up front, and weld the result.

    Boolean output contains concave, non-planar n-gons. Left as n-gons they are
    tessellated at export time, and that tessellation can join two shells along
    an edge -- so the file on disk is dirtier than the mesh the report saw.
    Triangulating here means the mesh, the report and the STL are the same
    thing.
    """
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    bmesh.ops.triangulate(bm, faces=bm.faces[:])
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-6)
    bmesh.ops.dissolve_degenerate(bm, dist=1e-7, edges=bm.edges)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    if bm.calc_volume(signed=True) < 0.0:
        bmesh.ops.reverse_faces(bm, faces=bm.faces)
    bm.to_mesh(ob.data)
    bm.free()


def union_group(name, objs):
    """Fuse every part of one colour group into a single solid."""
    target = objs[0]
    target.name = name
    ok = True
    for other in objs[1:]:
        ok &= boolean(target, other, 'UNION')
    for other in objs[1:]:
        remove_object(other)
    clean_mesh(target)
    GROUPS[name] = [target]
    if not ok:
        print("  ! group '%s' fell back to overlapping shells" % name)
    return target


def duplicate(ob, name):
    copy = ob.copy()
    copy.data = ob.data.copy()
    copy.name = name
    bpy.context.scene.collection.objects.link(copy)
    bpy.context.view_layer.update()
    return copy


def mesh_report(ob):
    """Topology as a slicer sees it, keyed on position rather than vertex index.

    Blender's edge.is_manifold trusts vertex identity, so two shells that meet
    along a line through *duplicate* vertices read as clean. An STL has no
    vertex identity at all, so a validator merges them by position and calls
    the edge non-manifold. Counting by position here means the printed report
    matches what the exported file will be judged by.

    `holes` counts edges used an odd number of times -- those are real gaps and
    make a mesh unprintable. `touching` counts edges used more than twice:
    shells meeting along a line. The solid is still closed and every mainstream
    slicer handles it, but strict validators flag it.
    """
    me = ob.data
    keys = [(round(v.co.x, 5), round(v.co.y, 5), round(v.co.z, 5))
            for v in me.vertices]
    # Count on the triangulation, not the n-gons: STL stores triangles, and
    # tessellating a concave or non-planar n-gon can split an edge in a way the
    # n-gon loop never shows. Counting anything else would report a mesh that
    # is not the one written to disk.
    me.calc_loop_triangles()
    edges = {}
    for t in me.loop_triangles:
        v = t.vertices
        for i in range(3):
            e = frozenset((keys[v[i]], keys[v[(i + 1) % 3]]))
            edges[e] = edges.get(e, 0) + 1
    holes = sum(1 for c in edges.values() if c % 2)
    touching = sum(1 for c in edges.values() if c > 2 and not c % 2)

    bm = bmesh.new()
    bm.from_mesh(me)
    volume = bm.calc_volume(signed=True)
    bm.free()
    return {"verts": len(me.vertices), "tris": len(me.loop_triangles),
            "holes": holes, "touching": touching, "volume": volume}


# ---------------------------------------------------------------------------
# Materials, scale, export
# ---------------------------------------------------------------------------

def assign_material(ob, group):
    rgb = MATERIALS.get(group, (0.8, 0.8, 0.8))
    mat = bpy.data.materials.get(group)
    if mat is None:
        mat = bpy.data.materials.new(group)
        if hasattr(mat, "use_nodes"):          # removed in Blender 6.0
            mat.use_nodes = True
        mat.diffuse_color = (rgb[0], rgb[1], rgb[2], 1.0)
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (rgb[0], rgb[1], rgb[2], 1.0)
            if "Roughness" in bsdf.inputs:
                bsdf.inputs["Roughness"].default_value = 0.62
    ob.data.materials.clear()
    ob.data.materials.append(mat)


def scale_to_height(objs, height_mm):
    """Uniformly scale about the model's own footprint centre, sitting on z=0."""
    lo = Vector((1e9, 1e9, 1e9))
    hi = Vector((-1e9, -1e9, -1e9))
    for ob in objs:
        for v in ob.data.vertices:
            w = ob.matrix_world @ v.co
            for i in range(3):
                lo[i] = min(lo[i], w[i])
                hi[i] = max(hi[i], w[i])
    factor = height_mm / (hi.z - lo.z)
    cx, cy = (lo.x + hi.x) * 0.5, (lo.y + hi.y) * 0.5

    mat = (Matrix.Translation(Vector((0.0, 0.0, 0.0)))
           @ Matrix.Scale(factor, 4)
           @ Matrix.Translation(-Vector((cx, cy, lo.z))))
    for ob in objs:
        ob.data.transform(mat)
        ob.data.update()
    return factor, (hi - lo) * factor


def export_stl(objs, path):
    deselect_all()
    for ob in objs:
        ob.select_set(True)
    bpy.context.view_layer.objects.active = objs[0]
    if hasattr(bpy.ops.wm, "stl_export"):                       # Blender 4.2+
        bpy.ops.wm.stl_export(filepath=path, export_selected_objects=True,
                              apply_modifiers=True, global_scale=1.0)
    else:
        bpy.ops.export_mesh.stl(filepath=path, use_selection=True,
                                global_scale=1.0)


def export_obj(objs, path):
    deselect_all()
    for ob in objs:
        ob.select_set(True)
    bpy.context.view_layer.objects.active = objs[0]
    if hasattr(bpy.ops.wm, "obj_export"):                       # Blender 3.3+
        bpy.ops.wm.obj_export(filepath=path, export_selected_objects=True,
                              export_materials=True, forward_axis='NEGATIVE_Y',
                              up_axis='Z')
    else:
        bpy.ops.export_scene.obj(filepath=path, use_selection=True,
                                 use_materials=True)


# ---------------------------------------------------------------------------
# Preview turnaround
# ---------------------------------------------------------------------------

def render_previews(height_mm, out_dir, samples=48, res=(700, 900)):
    """Render a four-view turnaround so the sculpt can be checked at a glance."""
    scene = bpy.context.scene

    world = bpy.data.worlds.new("preview_world")
    scene.world = world
    if hasattr(world, "use_nodes"):
        world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.045, 0.048, 0.055, 1.0)
        bg.inputs[1].default_value = 1.0

    # Sun lamps: irradiance is distance-independent, so exposure stays
    # predictable no matter what --height the model was scaled to.
    for name, rot, energy in (
        ("key",  (math.radians(54.0), 0.0, math.radians(-46.0)), 4.2),
        ("fill", (math.radians(66.0), 0.0, math.radians(128.0)), 1.5),
        ("rim",  (math.radians(104.0), 0.0, math.radians(196.0)), 3.0),
    ):
        light = bpy.data.lights.new("sun_" + name, type='SUN')
        light.energy = energy
        light.angle = math.radians(12.0)
        ob = bpy.data.objects.new("sun_" + name, light)
        ob.rotation_euler = rot
        scene.collection.objects.link(ob)

    cam_data = bpy.data.cameras.new("preview_cam")
    cam_data.type = 'ORTHO'
    cam_data.ortho_scale = height_mm * 1.22
    cam_data.clip_end = height_mm * 40.0
    cam = bpy.data.objects.new("preview_cam", cam_data)
    scene.collection.objects.link(cam)
    scene.camera = cam

    scene.render.engine = 'CYCLES'
    if hasattr(scene, "cycles"):
        scene.cycles.samples = samples
        scene.cycles.device = 'CPU'
        scene.cycles.use_denoising = True
    scene.render.resolution_x, scene.render.resolution_y = res
    scene.render.film_transparent = False
    if hasattr(scene, "view_settings"):
        try:
            scene.view_settings.view_transform = 'Filmic'
        except TypeError:
            pass

    target = Vector((0.0, 0.0, height_mm * 0.5))
    dist = height_mm * 3.0
    paths = []
    for name, yaw, pitch in (("front", 0.0, 8.0), ("three_quarter", -38.0, 10.0),
                             ("side", -90.0, 8.0), ("back", 180.0, 8.0)):
        a, e = math.radians(yaw), math.radians(pitch)
        cam.location = target + Vector((
            math.sin(a) * math.cos(e) * dist,
            -math.cos(a) * math.cos(e) * dist,
            math.sin(e) * dist))
        cam.rotation_euler = (target - cam.location).to_track_quat('-Z', 'Y').to_euler()
        path = os.path.join(out_dir, "preview_%s.png" % name)
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        paths.append(path)
    return paths


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def parse_args():
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1:]
    elif argv and argv[0].endswith(".py"):
        argv = argv[1:]
    else:
        argv = []

    p = argparse.ArgumentParser(prog="straw_hat_figurine")
    p.add_argument("--height", type=float, default=90.0,
                   help="total printed height in mm, incl. base and hat")
    p.add_argument("--out", default="out", help="output directory")
    p.add_argument("--detail", choices=("low", "normal", "high"), default="normal")
    p.add_argument("--no-glasses", dest="glasses", action="store_false")
    p.add_argument("--no-base", dest="base", action="store_false")
    p.add_argument("--scar", action="store_true",
                   help="add the classic under-eye scar")
    p.add_argument("--no-split", dest="split", action="store_false",
                   help="skip the per-colour STL files")
    p.add_argument("--preview", action="store_true",
                   help="render a four-view turnaround to PNG")
    p.add_argument("--save-blend", action="store_true")
    return p.parse_args(argv)


def main():
    global _UNIT_MM
    args = parse_args()

    limb_sides, base_seg = {"low": (6, 16), "normal": (8, 24), "high": (12, 32)}[
        args.detail]
    _UNIT_MM = args.height / TOTAL_H_ESTIMATE

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = 'METRIC'
    scene.unit_settings.scale_length = 0.001          # 1 Blender unit == 1 mm
    scene.unit_settings.length_unit = 'MILLIMETERS'

    GROUPS.clear()

    print("\n=== building parts (detail=%s, %.1f mm) ===" % (args.detail, args.height))
    if args.base:
        build_base(base_seg)
    build_legs(limb_sides)
    build_feet()
    build_shorts(limb_sides)
    build_torso(limb_sides)
    build_vest(limb_sides)
    build_arms(limb_sides)
    build_head(limb_sides, args.scar, args.glasses)
    build_hair(limb_sides)
    build_hat(base_seg)
    if args.glasses:
        build_glasses()

    GROUPS.pop("__cutters", None)
    order = [g for g in GROUP_PRIORITY if GROUPS.get(g)]
    leftover = [g for g in GROUPS if g not in GROUP_PRIORITY]
    if leftover:
        raise RuntimeError("groups missing from GROUP_PRIORITY: %s" % leftover)

    print("=== fusing %d colour groups ===" % len(order))
    for g in order:
        union_group(g, GROUPS[g])

    # Single pass, dominant group first. `occupied` accumulates the *pre-carve*
    # solids: each group is differenced by everything above it, then its own
    # uncarved copy is unioned in. Growing the accumulator from uncarved solids
    # keeps every boolean a plain overlap -- feeding the already-carved pieces
    # back in makes the cut surfaces coincident and the exact solver produces
    # non-manifold junk. The finished accumulator is the single-solid model.
    print("=== carving colour groups ===")
    occupied = None
    for g in order:
        ob = GROUPS[g][0]
        uncarved = duplicate(ob, "uncarved_%s" % g)
        if occupied is None:
            occupied = uncarved
            occupied.name = "figurine"
        else:
            boolean(ob, occupied, 'DIFFERENCE')
            clean_mesh(ob)
            boolean(occupied, uncarved, 'UNION')
            remove_object(uncarved)
            clean_mesh(occupied)   # keep slivers out of the running accumulator
        if len(ob.data.vertices) == 0:
            print("  ! group '%s' was carved away entirely" % g)
        assign_material(ob, g)

    merged = occupied
    parts = [GROUPS[g][0] for g in order]
    for ob in parts + [merged]:
        finalize_mesh(ob)
    factor, dims = scale_to_height(parts + [merged], args.height)
    print("=== scaled x%.3f -> %.1f x %.1f x %.1f mm ==="
          % (factor, dims.x, dims.y, dims.z))

    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    export_stl([merged], os.path.join(out, "figurine.stl"))
    export_obj(parts, os.path.join(out, "figurine.obj"))
    if args.split:
        pdir = os.path.join(out, "parts")
        os.makedirs(pdir, exist_ok=True)
        for g in order:
            ob = GROUPS[g][0]
            if len(ob.data.vertices):
                export_stl([ob], os.path.join(pdir, "%s.stl" % g))
    if args.preview:
        merged.hide_render = True          # show the coloured parts, not the solid
        render_previews(args.height, out)
    if args.save_blend:
        bpy.ops.wm.save_as_mainfile(filepath=os.path.join(out, "figurine.blend"))

    # ---------------------------------------------------------------- report
    print("\n=== print check ===")
    print("  %-12s %6s %8s %12s %8s %9s"
          % ("group", "verts", "tris", "volume mm3", "holes", "touching"))
    rows = [(g, mesh_report(GROUPS[g][0])) for g in order]
    rep = mesh_report(merged)
    for g, r in rows + [("MERGED", rep)]:
        print("  %-12s %6d %8d %12.1f %8d %9d"
              % (g, r["verts"], r["tris"], r["volume"], r["holes"],
                 r["touching"]))

    part_vol = sum(r["volume"] for _, r in rows)
    print("\n  height          %.1f mm" % dims.z)
    print("  footprint       %.1f x %.1f mm" % (dims.x, dims.y))
    print("  material solid  %.1f cm3" % (abs(rep["volume"]) / 1000.0))
    print("  min feature     %.2f mm free-standing, %.2f mm relief"
          % (min_feature() * _UNIT_MM, min_detail() * _UNIT_MM))
    print("  colour split    %.3f%% off the merged volume (0 == exact partition)"
          % (abs(part_vol - rep["volume"]) / max(abs(rep["volume"]), 1e-9) * 100.0))
    print("  written to      %s" % out)

    holes = [g for g, r in rows if r["holes"]] + (["MERGED"] if rep["holes"] else [])
    touch = [g for g, r in rows if r["touching"]]
    if holes:
        print("\n  WARNING: not watertight: %s -- slice with repair enabled"
              % ", ".join(holes))
    if touch:
        print("\n  NOTE: shells meet along an edge in: %s. These solids are "
              "still closed and slice correctly; strict validators (Netfabb, "
              "some print services) will report them as non-manifold."
              % ", ".join(touch))


if __name__ == "__main__":
    main()
