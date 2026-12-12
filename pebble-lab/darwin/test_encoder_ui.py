"""Exercise stock ARM64 UICanvas.flush with short and ring-buffer vertex lists.

This is an isolated UI geometry test. It doesn't launch the game or replace
the title-screen renderer.
"""
import struct
from runtime import BASE, Darwin, X0
from encoder_abi import D0, SELF
from test_pipeline_abi import APP

CANVAS = '_$s6Pebble8UICanvasC'
INIT = CANVAS + '6deviceACSo9MTLDevice_p_tcfcTf4gn_n'
BEGIN = CANVAS + '5beginyySd_SdtF'
RECT = CANVAS + '10strokeRectyySd_S4dtF'
FLUSH = CANVAS + '5flush_8pipelineySo23MTLRenderCommandEncoder_p_So0E13PipelineState_ptF'


def exercise(vm):
    def msg(p, op, *args):
        return vm.dispatch(False, p, vm.objc.sel(op), *args, *([0] * (6 - len(args))))

    def call(fn, *args, doubles=()):
        for i, x in enumerate(doubles):
            vm.uc.reg_write(D0 + i, struct.unpack('<Q', struct.pack('<d', x))[0])
        vm.uc.reg_write(SELF, canvas)
        return vm.call(fn, *args)

    meta = vm.image.symbols[CANVAS + 'N']
    canvas = vm.abi.allocate(meta, vm.objc.records[meta].instance_size, 15)
    device = vm.service('MTLCreateSystemDefaultDevice', *([0] * 8))
    assert canvas == call(INIT, device)
    # Supply the pipeline argument normally created by WorldRenderer.
    vertex = msg(vm.objc.cls('MTLVertexDescriptor'), 'new')
    for index, (fmt, offset) in enumerate([(29, 0), (29, 8), (31, 16)]):
        attr = msg(msg(vertex, 'attributes'), 'objectAtIndexedSubscript:', index)
        msg(attr, 'setFormat:', fmt)
        msg(attr, 'setOffset:', offset)
    msg(msg(msg(vertex, 'layouts'), 'objectAtIndexedSubscript:', 0), 'setStride:', 32)
    desc = msg(vm.objc.cls('MTLRenderPipelineDescriptor'), 'new')
    msg(desc, 'setVertexDescriptor:', vertex)
    data = (BASE / 'build/Pebble.metallib').read_bytes()
    lib = vm.metal.checked(vm.metal.library(vm.handle(device, 'MTLDevice'), data, len(data), 0))
    try:
        for stage, name in [('Vertex', 'ui_vs'), ('Fragment', 'ui_fs')]:
            fn = vm.obj('MTLFunction', vm.metal.checked(vm.metal.function(lib, name.encode())))
            vm.metal_functions[fn] = name
            msg(desc, 'set' + stage + 'Function:', fn)
    finally:
        vm.metal.destroy(lib)
    color = msg(msg(desc, 'colorAttachments'), 'objectAtIndexedSubscript:', 0)
    msg(color, 'setPixelFormat:', 80)
    pipeline = msg(device, 'newRenderPipelineStateWithDescriptor:error:', desc, 0)
    queue = msg(device, 'newCommandQueue')
    view_class = vm.objc.cls('Pebble.GameView')
    view = vm.objc.alloc_instance(view_class)
    vm.uc.reg_write(X0, view)
    for i, value in enumerate((0, 0, 512, 256)):
        vm.uc.reg_write(D0 + i, struct.unpack('<Q', struct.pack('<d', value))[0])
    assert vm.call(vm.objc.resolve(view, 'initWithFrame:device:'), view,
                   vm.objc.sel('initWithFrame:device:'), device) == view
    previous = None
    for count in (1, 9, 9):
        pool = vm.service('objc_autoreleasePoolPush', *([0] * 8))
        call(BEGIN, doubles=(512, 256))
        for i in range(count):
            call(RECT, doubles=(40 + i * 15, 60 + i * 6, 200, 60, 2))
        drawable = msg(view, 'currentDrawable')
        rpd = msg(view, 'currentRenderPassDescriptor')
        cmd = msg(queue, 'commandBuffer')
        enc = msg(cmd, 'renderCommandEncoderWithDescriptor:', rpd)
        call(FLUSH, enc, pipeline)
        msg(enc, 'endEncoding')
        msg(cmd, 'presentDrawable:', drawable)
        msg(cmd, 'commit')
        vm.service('objc_autoreleasePoolPop', pool, *([0] * 7))
        assert cmd not in vm.objects and enc not in vm.objects and not vm.encoder.active
        report, frame = vm.encoder.last, vm.encoder.frame
        assert len(frame) == 512 * 256 * 4 and len(set(frame[::4])) > 1
        assert report['status'] == report['blitStatus'] == 4
        draw, = report['draws']
        assert draw['count'] == count * 24 and draw['fragment'] == 'ui_fs'
        assert bool(draw['vertexBuffer']) == (count == 9)
        if previous:
            assert frame == previous
        if count == 9:
            previous = frame
        print('PASS stock ARM64 UICanvas.flush', draw['count'], 'vertices,',
              'ring buffer' if draw['vertexBuffer'] else 'inline', 'present', vm.encoder.presented)


if __name__ == '__main__':
    guest = Darwin(APP, diagnostic=True)
    try:
        exercise(guest)
    finally:
        guest.close()
