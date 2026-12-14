"""Exercise an actual vertex-only shadow pass with an existing Pebble metallib.

This is a C ABI test. No Swift guest, game build or window is needed. The
pipeline has no fragment stage or color attachment. Inspect D32Float values
after an explicit texture-to-buffer blit to distinguish a draw from a clear.
"""
import argparse
import ctypes as ct
from contextlib import ExitStack
from pathlib import Path
import struct


ROOT = Path(__file__).resolve().parents[1]
U, Q, P, S, B = ct.c_uint32, ct.c_uint64, ct.c_void_p, ct.c_char_p, ct.c_bool
Done = ct.CFUNCTYPE(None, P)


class Graphics(ct.Structure):
    _fields_ = [('pixel', U), ('blend', U), ('factors', U*6),
                ('attributes', U*3*31), ('layouts', U*3*31)]


class Record(ct.Structure):
    _fields_ = [('op', U), ('slot', U), ('a', P), ('b', P), ('args', Q*12),
                ('floats', ct.c_double*6), ('data', P), ('length', ct.c_size_t)]


def api(path):
    if ct.sizeof(Record) != 184 or ct.sizeof(Graphics) != 776:
        raise RuntimeError('64-bit ReverseMolten ABI required')
    lib = ct.CDLL(str(path.resolve()))
    for key, result, args in [
        ('last_error', S, []), ('device', P, [ct.c_int32]), ('name', S, [P]), ('destroy', None, [P]),
        ('library', P, [P, P, Q, U]), ('function', P, [P, S]),
        ('pipeline_depth', P, [P, P, P, ct.POINTER(Graphics), U]),
        ('pipeline_raster', P, [P, P, P, ct.POINTER(Graphics), U, U, U, U]),
        ('object', P, [P, U, U]), ('buffer', P, [P, Q, U, P]), ('contents', P, [P]),
        ('texture', P, [P, U, U, U, U, U, U]), ('record', P, [P, ct.POINTER(Record), Q]),
        ('commit', B, [P, Done, P]), ('wait', B, [P, B]), ('status', U, [P]),
    ]:
        fn = getattr(lib, 'rm_' + key)
        fn.argtypes, fn.restype = args, result
    return lib


def check(cond, reason):
    if not cond:
        raise RuntimeError(reason)


def test(dll, metallib, gpu):
    lib = api(dll)
    with ExitStack() as stack:
        def checked(value):
            if not value:
                raise RuntimeError(lib.rm_last_error().decode(errors='replace'))
            return value

        def own(ptr):
            stack.callback(lib.rm_destroy, checked(ptr))
            return ptr

        for idx in range(8):
            device = lib.rm_device(idx)
            if device and gpu in lib.rm_name(device).decode(errors='replace'):
                own(device)
                break
            if device:
                lib.rm_destroy(device)
        else:
            raise RuntimeError('matching Vulkan GPU not available')
        print('GPU', lib.rm_name(device).decode())
        data = metallib.read_bytes()
        library = own(lib.rm_library(device, data, len(data), 0))
        vs = own(lib.rm_function(library, b'shadow_vs'))
        g = Graphics()
        for i, attr in enumerate([(30, 0, 0), (29, 12, 0), (36, 20, 0), (36, 24, 0)]):
            g.attributes[i][:] = attr
        g.layouts[0][:] = (28, 1, 1)
        check(not lib.rm_pipeline_depth(device, vs, None, ct.byref(g), 0),
              'pipeline accepted with neither color nor depth')
        d32 = 252
        pipeline = own(lib.rm_pipeline_depth(device, vs, None, ct.byref(g), d32))
        raster_args = (device, vs, None, ct.byref(g), d32, 0)
        check(not lib.rm_pipeline_raster(*raster_args, 3, 0), 'accepted unsupported sample count')
        check(not lib.rm_pipeline_raster(*raster_args, 1, 16), 'accepted unknown raster flag')
        disabled = own(lib.rm_pipeline_raster(*raster_args, 1, 1))
        print('PASS shadow_vs pipeline, zero color attachments, no fragment stage')
        w, h = 64, 64
        queue = own(lib.rm_object(device, 1, 4))
        depth = own(lib.rm_texture(device, d32, w, h, 5, 2, 1))
        out = own(lib.rm_buffer(device, w*h*4, 0, None))
        vertices = b''.join(struct.pack('<5fII', x, y, 0.25, 0, 0, 0, 0)
                            for x, y in [(-0.75, -0.75), (0.75, -0.75), (0., 0.75)])
        vertex = own(lib.rm_buffer(device, len(vertices), 0, vertices))
        matrix = struct.pack('<16f', *(float(i % 5 == 0) for i in range(16)))
        shared = own(lib.rm_buffer(device, 192, 0, matrix + matrix + bytes(64)))
        origin = own(lib.rm_buffer(device, 16, 0, bytes(16)))
        render = Record(3, 0, None, depth)
        render.args[3:7] = [2, 1, 1, 1]  # Clear, store, less, write.
        render.floats[4] = 1.
        draw = Record(37, 3)  # Triangle.
        draw.args[:4] = [0, 3, 1, 0]
        read = Record(9, 0, depth, out)
        read.args[:6] = [0, w*4, w*h*4, w, h, 1]
        commands = [render, Record(22, 0, pipeline), Record(23, 0, vertex),
                    Record(23, 1, shared), Record(23, 2, origin), draw, Record(4),
                    Record(1), read, Record(4)]
        records = (Record*len(commands))(*commands)
        cmd = own(lib.rm_record(queue, records, len(records)))
        callback = Done(lambda _: None)
        checked(lib.rm_commit(cmd, callback, None))
        checked(lib.rm_wait(cmd, False))
        check(lib.rm_status(cmd) == 4, 'GPU work incomplete')
        values = struct.unpack('<%df' % (w*h), ct.string_at(checked(lib.rm_contents(out)), w*h*4))
        check(values[w*(h//2) + w//2] == 0.25 and values[0] == 1., 'center/corner depth mismatch')
        drawn = values.count(0.25)
        cleared = values.count(1.)
        check(drawn + cleared == w*h and drawn == 1152, 'unexpected depth coverage')
        print('PASS D32Float readback,', drawn, 'pixels at 0.25 and', cleared, 'at 1.0')
        commands[1] = Record(22, 0, disabled)
        disabled_cmd = own(lib.rm_record(queue, (Record*len(commands))(*commands), len(commands)))
        checked(lib.rm_commit(disabled_cmd, callback, None))
        checked(lib.rm_wait(disabled_cmd, False))
        check(lib.rm_status(disabled_cmd) == 4, 'raster discard submission incomplete')
        after = ct.string_at(checked(lib.rm_contents(out)), w*h*4)
        check(after == struct.pack('<f', 1.) * (w*h), 'rasterization disabled but depth was written')
        print('PASS rasterization disabled, all', w*h, 'depth samples retained the clear value')


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--dll', type=Path, default=ROOT/'target/depth-only-probe/release/reverse_molten.dll')
    p.add_argument('--metallib', type=Path, default=ROOT/'pebble-lab/build/Pebble.metallib')
    p.add_argument('--gpu', default='RTX 4060')
    args = p.parse_args()
    test(args.dll, args.metallib, args.gpu)
