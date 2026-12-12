"""Stop before image decode by default, or after all pipelines with --full-pipelines."""
import argparse
from pathlib import Path

from runtime import Darwin, X0, PC, SP, LR, RETURN, STACK
from pipeline_abi import DEPTH, SAMPLER


APP = Path(__file__).resolve().parents[1] / 'input/actions-48993928041/Pebble.app'
RENDERER = '_$s6Pebble13WorldRendererC'
INIT = RENDERER + '6deviceACSo9MTLDevice_p_tcfcTf4gn_n'
DECODE = '_$s6Pebble9decodePNGyAA9RGBAImageVSg10Foundation4DataVF'


def renderer_prefix(vm, device, full=False):
    # Stop at the actual BL to CGImageSourceCreateWithData, without
    # pretending that the constructor returned or that PNG decoding worked.
    uc, symbols = vm.uc, vm.image.symbols
    if full:
        stop = symbols[INIT] + 0x450
        assert vm.abi.get(stop, 'I') == 0x97ffcb8f, 'unexpected ARM64 buildAtlas'
    else:
        stop = symbols[DECODE] + 0x28
        assert vm.abi.get(stop, 'I') == 0x940e19ee, 'unexpected ARM64 decodePNG'
    meta = symbols[RENDERER + 'N']
    instance = vm.abi.allocate(meta, vm.objc.records[meta].instance_size, 15)
    uc.reg_write(X0 + 20, instance)
    uc.reg_write(X0, device)
    uc.reg_write(SP, STACK + 0x1fff00)
    uc.reg_write(LR, RETURN)
    uc.emu_start(symbols[INIT], stop, timeout=120_000_000 if full else 30_000_000,
                 count=200_000_000 if full else 3_000_000)
    assert uc.reg_read(PC) == stop, 'renderer did not reach ' + hex(stop)
    pipe = vm.pipeline
    if full:
        print('ARM64 WorldRenderer.init stopped before buildAtlas', hex(stop))
        depths = [pipe.depth_args(p) for p, (kind, _, _) in vm.objects.items()
                  if kind == 'MTLDepthStencilState']
        assert depths == [(3, 1), (3, 0), (7, 0)]
        print('ARM64 depth states', depths)
    else:
        vm.handle(uc.reg_read(X0), 'NSData')
        print('ARM64 WorldRenderer.init stopped before CGImageSourceCreateWithData', hex(stop))
    assert len(pipe.pipelines) == (24 if full else 21)
    assert len(set(pipe.pipelines.values())) == len(pipe.pipelines)
    shadows = 0
    for ptr, native in pipe.pipelines.items():
        assert pipe.native(ptr) == native and native
        state = vm.handle(ptr, 'MTLRenderPipelineState')
        vs = vm.metal_functions[state['vertexFunction']]
        fs = vm.metal_functions.get(state['fragmentFunction'])
        g = state['graphics']
        if vs == 'chunk_vs':
            assert [list(a) for a in g.attributes[:4]] == [[30, 0, 0], [29, 12, 0],
                                                          [36, 20, 0], [36, 24, 0]]
            assert list(g.layouts[0]) == [28, 1, 1]
            assert state['depthAttachmentPixelFormat'] == 252 and g.pixel == 80
            if g.blend:
                assert (g.srcRGB, g.dstRGB, g.srcAlpha, g.dstAlpha) == (4, 5, 1, 5)
        if vs == 'particle_vs':
            assert list(g.layouts[1]) == [48, 2, 1]
        if vs == 'ui_vs':
            assert list(g.layouts[0]) == [32, 1, 1] and g.blend == 1 and fs == 'ui_fs'
        if vs == 'shadow_vs':
            assert fs is None and g.pixel == 0 and state['depthAttachmentPixelFormat'] == 252
            shadows += 1
        print('READY', vs, fs, 'pixel', g.pixel, 'depth', state['depthAttachmentPixelFormat'])
    assert shadows == 1
    print('PASS real pipelines', len(pipe.pipelines), 'including depth-only shadow')


def states(vm, device):
    def msg(p, selector, *args):
        return vm.dispatch(False, p, vm.objc.sel(selector), *args, *([0] * (6 - len(args))))

    sampler = msg(vm.objc.cls(SAMPLER), 'new')
    for op, value in [('setMinFilter:', 1), ('setMagFilter:', 1), ('setSAddressMode:', 2),
                      ('setTAddressMode:', 2), ('setCompareFunction:', 3)]:
        msg(sampler, op, value)
    ptr = msg(device, 'newSamplerStateWithDescriptor:', sampler)
    assert vm.pipeline.native(ptr)
    msg(sampler, 'setMagFilter:', 0)
    assert vm.handle(ptr, 'MTLSamplerState')['magFilter'] == 1
    depth = msg(vm.objc.cls(DEPTH), 'new')
    msg(depth, 'setDepthCompareFunction:', 3)
    msg(depth, 'setDepthWriteEnabled:', 1)
    dw = msg(device, 'newDepthStencilStateWithDescriptor:', depth)
    msg(depth, 'setDepthWriteEnabled:', 0)
    dr = msg(device, 'newDepthStencilStateWithDescriptor:', depth)
    assert vm.pipeline.depth_args(dw) == (3, 1)
    assert vm.pipeline.depth_args(dr) == (3, 0)
    print('PASS native sampler, frozen RMRecord depth state and descriptor mutation')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app', nargs='?', type=Path, default=APP)
    parser.add_argument('--full-pipelines', action='store_true')
    opts = parser.parse_args()
    vm = Darwin(opts.app, diagnostic=True)
    try:
        device = vm.service('MTLCreateSystemDefaultDevice', *([0] * 8))
        print(vm.metal.name(vm.handle(device, 'MTLDevice')).decode())
        renderer_prefix(vm, device, opts.full_pipelines)
        states(vm, device)
    finally:
        vm.close()
