"""Makes the 3D parts of this room in Blender and writes them as data for three.js.

    python -I -B art/props/build_props.py          (Python 3.13 with bpy 5.3.1, in a fresh interpreter)

Writes art/props/Props.blend and the geometry file next to the room's script. Change a shape here, run it,
then record the Blender pass again: python -I -B tools/blender_gate.py --record
Every part keeps the size and the origin it has in the room. Blender is z-up, three.js is y-up: (x, y, z) -> (x, z, -y).
"""
import json
import math
from pathlib import Path

import bpy  # first: it brings bmesh and mathutils with it
import bmesh
from mathutils import Vector, noise

ROOT = Path(__file__).resolve().parents[2]
ROOM = "lab"
OUT = ROOT / "lab/props.js"
TAU = math.tau


def keep(name, bm, smooth=35):
    """A finished part: normals outward, smooth where the angle is small."""
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(name)
    for face in bm.faces:
        face.smooth = smooth > 0
    for edge in bm.edges:
        edge.smooth = smooth > 0 and len(edge.link_faces) == 2 and edge.calc_face_angle(0) < math.radians(smooth)
    bm.to_mesh(mesh)
    bm.free()
    thing = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(thing)
    return thing


def add_box(bm, wide, high, deep, bevel, at=(0, 0, 0)):
    """A box with rounded edges, sizes as in three.js: wide x high x deep."""
    made = bmesh.ops.create_cube(bm, size=1)["verts"]
    for vert in made:
        vert.co = Vector((vert.co.x * wide + at[0], vert.co.y * deep - at[2], vert.co.z * high + at[1]))
    edges = list({edge for vert in made for edge in vert.link_edges})
    bmesh.ops.bevel(bm, geom=edges, offset=bevel, segments=2, profile=0.6, affect="EDGES")


def box(name, wide, high, deep, bevel):
    bm = bmesh.new()
    add_box(bm, wide, high, deep, bevel)
    return keep(name, bm)


def lathe(name, profile, steps=20, smooth=35):
    """Turns (radius, height) round the upright axis. A radius of 0 closes the end."""
    bm = bmesh.new()
    rings = []
    for radius, height in profile:
        if radius == 0:
            rings.append([bm.verts.new((0, 0, height))])
        else:
            rings.append([bm.verts.new((radius * math.cos(k * TAU / steps), radius * math.sin(k * TAU / steps), height)) for k in range(steps)])
    for low, high in zip(rings, rings[1:]):
        for k in range(steps):
            corners = [low[k % len(low)], low[(k + 1) % len(low)], high[(k + 1) % len(high)], high[k % len(high)]]
            corners = list(dict.fromkeys(corners))
            if len(corners) > 2:
                bm.faces.new(corners)
    return keep(name, bm, smooth)


def dome(radius, centre, start, end, steps, squash=1.0):
    """Points of a round end from one angle to another."""
    points = []
    for k in range(steps + 1):
        angle = math.radians(start + (end - start) * k / steps)
        points.append((max(0.0, round(radius * math.cos(angle), 5)), centre + radius * squash * math.sin(angle)))
    return points


def rounded_head(name, wide, high, deep, power=2.7):
    """Between a ball and a box: softer than a cube, with room for the visor."""
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=24, v_segments=14, radius=1)
    for vert in bm.verts:
        x, y, z = vert.co
        size = (abs(x) ** power + abs(y) ** power + abs(z) ** power) ** (1 / power)
        vert.co = Vector((x / size * wide, y / size * deep, z / size * high))
    return keep(name, bm, 60)


def rough(name, blobs, uneven, seed, detail=2):
    """Leaves and stones: balls pushed in and out by noise, with flat faces."""
    bm = bmesh.new()
    for x, y, z, radius in blobs:
        made = bmesh.ops.create_icosphere(bm, subdivisions=detail, radius=radius)["verts"]
        for vert in made:
            push = 1 + uneven * noise.noise(vert.co / radius * 1.4 + Vector((seed, seed * 2.0, seed * 3.0)))
            vert.co = vert.co * push + Vector((x, -z, y))
    return keep(name, bm, 0)


def body():
    """A pill with a belt line and a collar, 0.34 wide and 1.23 high."""
    profile = dome(0.34, -0.275, -90, 0, 6) + [(0.342, -0.06), (0.328, -0.045), (0.328, -0.02), (0.342, -0.005), (0.336, 0.18)]
    profile += dome(0.334, 0.275, 0, 62, 5) + [(0.175, 0.575), (0.175, 0.612), (0.13, 0.626), (0, 0.626)]
    return lathe("body", profile, 24, 32)


def parts():
    body()
    rounded_head("head", 0.315, 0.285, 0.275)
    if ROOM == "lab":
        box("visor", 0.38, 0.13, 0.05, 0.022)
        lathe("arm", dome(0.085, -0.165, -90, 40, 5) + [(0.056, -0.09), (0.062, 0.05)] + dome(0.075, 0.15, 0, 90, 4), 12, 50)
        box("deskTop", 2.2, 0.12, 1.1, 0.035)
        box("deskLeg", 0.1, 0.9, 0.9, 0.025)
        bm = bmesh.new()
        add_box(bm, 1.12, 0.72, 0.06, 0.025, (0, 0, -0.005))
        add_box(bm, 0.5, 0.34, 0.05, 0.02, (0, 0, -0.05))
        keep("monitor", bm)
        lathe("trunk", [(0.17, -0.45), (0.12, -0.36), (0.1, -0.1), (0.085, 0.2), (0.09, 0.45), (0, 0.45)], 9, 20)
        rough("crown", [(0, -0.05, 0, 0.56), (0.3, 0.02, 0.1, 0.36), (-0.27, 0.1, -0.12, 0.35), (0.02, 0.36, 0.02, 0.33)], 0.28, 3.1)
        rough("stone", [(0, 0, 0, 1.0)], 0.5, 7.7, 2)
    else:
        box("visor", 0.42, 0.15, 0.12, 0.045)
        lathe("cap", [(0, -0.05), (0.335, -0.05), (0.34, -0.03), (0.325, 0.03), (0.27, 0.075), (0.14, 0.105), (0, 0.112)], 24, 50)
        box("brim", 0.36, 0.035, 0.2, 0.015)
        box("clipboard", 0.38, 0.48, 0.04, 0.015)
        lathe("stallBase", [(0, -0.125), (2.46, -0.125), (2.5, -0.09), (2.48, -0.01), (2.36, 0.02), (2.34, 0.1), (2.3, 0.125), (0, 0.125)], 48, 30)
        bm = bmesh.new()
        add_box(bm, 2.44, 0.88, 0.86, 0.04, (0, -0.06, 0))
        add_box(bm, 2.64, 0.12, 1.04, 0.045, (0, 0.44, 0))
        for side in (-0.78, 0, 0.78):
            add_box(bm, 0.66, 0.6, 0.06, 0.025, (side, -0.06, 0.43))
        keep("counter", bm)


def numbers(thing):
    """Corner points with their own normals, equal ones shared, as three.js reads them."""
    mesh = thing.data
    mesh.calc_loop_triangles()
    points, normals, index, known = [], [], [], {}
    for triangle in mesh.loop_triangles:
        for loop, vert in zip(triangle.loops, triangle.vertices):
            x, y, z = mesh.vertices[vert].co
            a, b, c = mesh.corner_normals[loop].vector
            key = tuple(round(value, 4) + 0.0 for value in (x, z, -y)) + tuple(round(value, 3) + 0.0 for value in (a, c, -b))
            if key not in known:
                known[key] = len(known)
                points += key[:3]
                normals += key[3:]
            index.append(known[key])
    return {"p": points, "n": normals, "i": index}


def main():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    parts()
    made = sorted(bpy.context.scene.objects, key=lambda thing: thing.name)
    data = {thing.name: numbers(thing) for thing in made}
    words = json.dumps(data, separators=(",", ":"))
    note = "/* Made by art/props/build_props.py in Blender " + bpy.app.version_string + ". Do not edit: change the script. */\n"
    OUT.write_text(note + "window.LAB_PROPS = " + words + ";\n", encoding="utf-8", newline="\n")
    for number, thing in enumerate(made):  # side by side, so that the file can be looked at
        thing.location.x = number * 1.6 if ROOM == "lab" else number * 3.2
    bpy.ops.wm.save_as_mainfile(filepath=str(Path(__file__).with_name("Props.blend")), compress=True)
    for name, part in data.items():
        print(f"{name}: {len(part['i']) // 3} triangles, {len(part['p']) // 3} points")
    print(OUT.name, OUT.stat().st_size, "bytes")


main()
