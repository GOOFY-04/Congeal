"""Exercise the original ARM64 title draws without launching the full app."""
import argparse
import hashlib
import json
from pathlib import Path

from runtime import Darwin, PC, X0, SP, LR, RETURN, STACK, BASE
from encoder_abi import RENDERER, SELF
from test_pipeline_abi import INIT, APP


def prepare(vm):
    # Stop after buildPipelines. The full constructor builds the voxel atlas
    # before the linear sampler, so this isolated test creates that sampler
    # with the same filters and address mode using the real device.
    uc = vm.uc
    meta = vm.image.symbols[RENDERER + 'N']
    info = vm.objc.records[meta]
    renderer = vm.abi.allocate(meta, info.instance_size, 15)
    dev = vm.service('MTLCreateSystemDefaultDevice', *([0] * 8))
    uc.reg_write(SELF, renderer)
    uc.reg_write(X0, dev)
    uc.reg_write(SP, STACK + 0x1fff00)
    uc.reg_write(LR, RETURN)
    init = vm.image.symbols[INIT]
    stop = init + 0x450
    assert vm.abi.get(stop, 'I') == 0x97ffcb8f
    uc.emu_start(init, stop, timeout=150_000_000, count=200_000_000)
    assert uc.reg_read(PC) == stop and len(vm.pipeline.pipelines) == 24
    sampler = vm.pipeline.send(vm.objc.cls('MTLSamplerDescriptor'), 'new', ())
    for op in ('setMinFilter:', 'setMagFilter:'):
        vm.pipeline.send(sampler, op, (1,))
    linear = vm.pipeline.send(dev, 'newSamplerStateWithDescriptor:', (sampler,))
    assert vm.pipeline.native(linear)
    vm.ref(sampler, -1)
    vm.abi.put(renderer + info.ivars['linearSampler'].offset, 'Q', linear)
    print('ARM64 buildPipelines complete. Isolated test supplied native linear sampler.')
    return renderer


def frame(vm, renderer, width, height):
    refs_before = {p: tuple((kind, refs)) for p, (kind, _, refs) in vm.objects.items()}
    sp = vm.uc.reg_read(SP)
    stack = bytes(vm.uc.mem_read(sp - 128, STACK + 0x200000 - (sp - 128)))
    pc = vm.uc.reg_read(PC)
    raw = vm.encoder.render_title(renderer, width, height)
    report = vm.encoder.last.copy()
    report['sha256'] = hashlib.sha256(raw).hexdigest()
    report['device'] = vm.metal.name(vm.handle(vm.abi.get(renderer + 16), 'MTLDevice')).decode()
    draws = report['draws']
    assert report['status'] == report['blitStatus'] == 4
    assert [(d['fragment'], d['count']) for d in draws] == [('title_fs', 3), ('logo_fs', 6)]
    assert draws[0]['texture'] != draws[1]['texture']
    assert all(d['texture'] and d['sampler'] for d in draws)
    assert len(set(raw[::4])) > 20 and len(raw) == width * height * 4
    assert vm.uc.reg_read(SP) == sp and vm.uc.reg_read(PC) == pc
    assert bytes(vm.uc.mem_read(sp - 128, len(stack))) == stack
    assert not vm.encoder.active
    assert refs_before == {p: (kind, refs) for p, (kind, _, refs) in vm.objects.items()}
    print(json.dumps(report, indent=2))
    out = BASE / 'out' / 'objc-encoder'
    out.with_suffix('.bgra').write_bytes(raw)
    out.with_suffix('.json').write_text(json.dumps(report, indent=2))
    save_png(raw, width, height, out.with_suffix('.png'))
    return raw


def save_png(raw, width, height, path):
    from PIL import Image
    Image.frombytes('RGBA', (width, height), raw, 'raw', 'BGRA').save(path)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app', nargs='?', type=Path, default=APP)
    parser.add_argument('--width', type=int, default=1280)
    parser.add_argument('--height', type=int, default=720)
    options = parser.parse_args()
    vm = Darwin(options.app, diagnostic=True)
    try:
        frame(vm, prepare(vm), options.width, options.height)
    except Exception:
        print(vm.trace[-10:], list(vm.recent)[-12:])
        raise
    finally:
        vm.close()
