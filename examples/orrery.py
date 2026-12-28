"""Build the miniature observatory used by the Blender integration test.

Run in Blender's background Python with factory settings. Saves a project
inside the guest. No images, external assets or third-party add-ons required.
"""
from math import cos, sin, pi

import bpy
from mathutils import Vector

scene = bpy.context.scene
bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.delete(use_global=False)


def surface(name, color, metal, roughness):
    mat = bpy.data.materials.new(name)
    mat.diffuse_color = (*color, 1)
    mat.use_nodes = True
    node = mat.node_tree.nodes.get('Principled BSDF')
    node.inputs['Base Color'].default_value = mat.diffuse_color
    node.inputs['Metallic'].default_value = metal
    node.inputs['Roughness'].default_value = roughness
    return mat


brass = surface('Satin brass', (0.79, 0.39, 0.115), 0.85, 0.23)
gold = surface('Sunlit gold', (0.98, 0.65, 0.23), 0.73, 0.23)
base = surface('Midnight enamel', (0.013, 0.035, 0.061), 0.53, 0.25)
blue = surface('Lagoon', (0.018, 0.34, 0.38), 0.36, 0.24)
pearl = surface('Pearl', (0.9, 0.84, 0.69), 0.13, 0.26)
clay = surface('Coral', (0.82, 0.095, 0.04), 0.3, 0.30)
slate = surface('Slate', (0.024, 0.044, 0.069), 0.05, 0.53)


def finish(name, mat, smooth=True, bevel=0):
    obj = bpy.context.object
    obj.name = name
    obj.data.materials.append(mat)
    if smooth:
        for face in obj.data.polygons:
            face.use_smooth = True
    if bevel:
        edge = obj.modifiers.new('Rounded edge', 'BEVEL')
        edge.width = bevel
        edge.segments = 4
        edge.harden_normals = True
    return obj


def disk(z, radius, height, mat, name, bevel=0.016):
    bpy.ops.mesh.primitive_cylinder_add(vertices=96, radius=radius, depth=height, location=(0, 0, z))
    return finish(name, mat, False, bevel)


def ball(xyz, size, mat, name):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=64, ring_count=32, radius=size, location=xyz)
    return finish(name, mat)


def ring(xyz, radius, wire, mat, tilt=(0, 0, 0)):
    bpy.ops.mesh.primitive_torus_add(major_segments=128, minor_segments=12, location=xyz,
                                    rotation=tilt, major_radius=radius, minor_radius=wire)
    return finish('Orbit', mat)


def rod(a, b, size, mat):
    diff = Vector(b)-Vector(a)
    bpy.ops.mesh.primitive_cylinder_add(vertices=24, radius=size, depth=diff.length,
                                      location=Vector(a)+diff*0.5, rotation=diff.to_track_quat('Z', 'Y').to_euler())
    return finish('Arm', mat)


bpy.ops.mesh.primitive_plane_add(size=80)
finish('Studio', slate, False)
disk(0.135, 1.28, 0.26, base, 'Foot', 0.055)
disk(0.235, 1.3, 0.052, brass, 'Foot trim')
disk(0.34, 1.18, 0.18, base, 'Plinth', 0.042)
disk(0.425, 1.13, 0.035, brass, 'Crown')
disk(0.452, 1.015, 0.028, base, 'Dial', 0.009)
ring((0, 0, 0.472), 0.93, 0.009, gold)
ring((0, 0, 0.472), 0.69, 0.012, gold)
for i in range(36):
    phi = 2*pi*i/36
    r = 0.807
    bpy.ops.mesh.primitive_cube_add(size=1, location=(r*cos(phi), r*sin(phi), 0.471),
                                    rotation=(0, 0, phi))
    bpy.context.object.scale = (0.16 if i%3 == 0 else 0.076, 0.024, 0.011)
    finish('Degree', gold, False)
disk(0.53, 0.45, 0.1, brass, 'Hub')
disk(0.61, 0.35, 0.11, base, 'Hub')
disk(0.72, 0.23, 0.14, gold, 'Bearing')
disk(1.18, 0.095, 0.85, brass, 'Spindle')
disk(1.19, 0.135, 0.56, base, 'Spindle sleeve')
for z in (0.95, 1.1, 1.33, 1.44):
    disk(z, 0.16, 0.038, gold, 'Sleeve trim', 0.009)
center = (0, 0, 2.30)
ball(center, 0.83, blue, 'Planet')
tilt = (0.21, -0.43, -0.18)
for radius, wire, mat in ((0.99, 0.012, gold), (1.08, 0.056, brass),
                          (1.172, 0.021, pearl), (1.27, 0.038, gold)):
    ring(center, radius, wire, mat, tilt)
# The three small bodies sit on arms attached to the spindle.
for x, y, z, rad, pivot, mat in ((1.82, -0.45, 1.65, 0.305, 0.95, clay),
                                 (-1.78, 0.08, 2.25, 0.245, 1.33, pearl),
                                 (1.42, 0.83, 2.93, 0.146, 1.1, gold)):
    rod((0, 0, pivot), (x, y, pivot), 0.027, brass)
    ball((x, y, pivot), 0.07, gold, 'Joint')
    rod((x, y, pivot), (x, y, z), 0.021, gold)
    ball((x, y, z), rad, mat, 'Moon')
    ball((x, y, z+rad), 0.036, brass, 'Cap')
ring(center, 1.61, 0.033, brass, (pi/2, 0, 0.12))
ring(center, 1.53, 0.009, gold, (pi/2, 0, 0.12))
ball((0, 0, 3.91), 0.076, gold, 'Finial')
disk(3.5, 0.022, 0.82, gold, 'Needle', 0)

target = Vector((0, 0, 1.93))


def aim(obj):
    obj.rotation_euler = (target-obj.location).to_track_quat('-Z', 'Y').to_euler()


for xyz, energy, width, tint in (((-3.6, -4.2, 7.1), 780, 4.0, (1, 0.88, 0.72)),
                                 ((4.0, -1.9, 4.6), 480, 3.2, (0.59, 0.78, 1)),
                                 ((-1.0, 3.0, 4.6), 980, 2.8, (0.67, 0.86, 1))):
    bpy.ops.object.light_add(type='AREA', location=xyz)
    light = bpy.context.object
    light.data.shape = 'DISK'
    light.data.energy, light.data.size, light.data.color = energy, width, tint
    aim(light)

bpy.ops.object.camera_add(location=(2.25, -12, 6.65))
scene.camera = cam = bpy.context.object
cam.data.type = 'ORTHO'
cam.data.ortho_scale = 7.16
aim(cam)
scene.world.use_nodes = True
scene.world.node_tree.nodes['Background'].inputs['Color'].default_value = (0.11, 0.17, 0.26, 1)
scene.world.node_tree.nodes['Background'].inputs['Strength'].default_value = 0.38
scene.frame_set(1)
scene.render.engine = 'BLENDER_EEVEE_NEXT'
scene.render.resolution_x, scene.render.resolution_y = 960, 640
scene.render.resolution_percentage = 100
scene.render.threads_mode = 'FIXED'
scene.render.threads = 1
scene.eevee.taa_render_samples = 64
scene.render.image_settings.file_format = 'PNG'
scene.render.filepath = '/tmp/orrery.png'
scene.render.use_stamp_date = False
scene.render.use_stamp_time = False
scene.render.use_stamp_render_time = False
scene['congeal_example'] = 'Orrery'
print('ORRERY CREATED', len(scene.objects), sum(len(o.data.polygons) for o in scene.objects if o.type == 'MESH'), flush=True)
print(bpy.ops.wm.save_as_mainfile(filepath='/tmp/orrery.blend', compress=False, check_existing=False), flush=True)
