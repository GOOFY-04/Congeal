"""Translate guest render-encoder selectors to ReverseMolten records.

The Windows host supplies an offscreen equivalent of an MTKView drawable.
The guest selects every pipeline, uniform, source texture, sampler and draw.
"""
import ctypes as ct
import struct
from contextlib import ExitStack

from unicorn.arm64_const import UC_ARM64_REG_D0 as D0, UC_ARM64_REG_X20 as SELF, UC_ARM64_REG_SP as SP
from unicorn.arm64_const import UC_ARM64_REG_S0 as S0
from image import require
from metal_abi import Record, _completed

RENDERER = '_$s6Pebble13WorldRendererC'
TITLE = RENDERER + '11renderTitle3cmd3rpdSo23MTLRenderCommandEncoder_pSo16MTLCommandBuffer_p_So0H14PassDescriptorCtF'
PASS = 'MTLRenderPassDescriptor'
COLOR = 'MTLRenderPassColorAttachmentDescriptor'
DEPTH = 'MTLRenderPassDepthAttachmentDescriptor'
INDEXED = 'drawIndexedPrimitives:indexCount:indexType:indexBuffer:indexBufferOffset:'
ENC = 'MTLRenderCommandEncoder'
CMD = 'MTLCommandBuffer'
DRAWABLE = 'CAMetalDrawable'
VIEWS = ('MTKView', '_TtC6Pebble8GameView', 'Pebble.GameView')

# Op numbers and record field order are the public ReverseMolten ABI (Ops.inc).
BINDINGS = {
    'setVertexTexture:atIndex:': (26, 'MTLTexture'),
    'setFragmentTexture:atIndex:': (31, 'MTLTexture'),
    'setVertexSamplerState:atIndex:': (27, 'MTLSamplerState'),
    'setFragmentSamplerState:atIndex:': (32, 'MTLSamplerState'),
}
BYTES = {'setVertexBytes:length:atIndex:': 24, 'setFragmentBytes:length:atIndex:': 29}
BUFFERS = {'setVertexBuffer:offset:atIndex:': 23, 'setFragmentBuffer:offset:atIndex:': 28}
OFFSETS = {'setVertexBufferOffset:atIndex:': 25, 'setFragmentBufferOffset:atIndex:': 30}


class EncoderABI:
    def __init__(self, vm):
        self.vm = vm
        self.last = {}
        self.active = {}
        self.frame = None
        self.presented = 0
        self.drawables = {}

    def close(self):
        for cmd in list(self.active):
            self._cancel(cmd)
        for view in list(self.drawables):
            self._discard(view)

    def _discard(self, view):
        current = self.drawables.pop(view)
        for name in ('drawable', 'rpd', 'colors', 'color', 'texture'):
            self.vm.ref(current[name], -1)

    def _current(self, view, info, op):
        """A view owns one drawable at a time. Present is synchronous here."""
        vm = self.vm
        width, height = map(int, info['drawableSize'])
        if not width or not height or not info['device']:
            return 0
        require(info['colorPixelFormat'] == 80, 'drawable requires BGRA8Unorm')
        key = info['device'], width, height
        current = self.drawables.get(view)
        if current and current['key'] != key:
            self._discard(view)
            current = None
        if not current:
            desc = vm.obj('MTLTextureDescriptor', dict(pixelFormat=80, width=width, height=height,
                          usage=5, mipmapLevelCount=1, storageMode=0))
            try:
                target = vm.metal_abi.send(info['device'], 'newTextureWithDescriptor:', (desc,))
            finally:
                vm.ref(desc, -1)
            color = vm.obj(COLOR, dict(texture=target, clearColor=(0., 0., 0., 1.),
                                       loadAction=2, storeAction=1))
            colors = vm.obj(COLOR + 'Array', [color])
            rpd = vm.obj(PASS, dict(colorAttachments=colors))
            drawable = vm.obj(DRAWABLE, dict(texture=target, view=view))
            current = self.drawables[view] = dict(key=key, texture=target, color=color,
                                                 colors=colors, rpd=rpd, drawable=drawable)
        return current['drawable' if op == 'currentDrawable' else 'rpd']

    def _hold(self, cmd, ptr):
        refs = self.active[cmd]
        if ptr not in refs:
            refs.add(self.vm.ref(ptr, 1))

    def _command(self, device):
        state = dict(device=device, status=0, records=[], data=[], draws=[], encoder=0,
                     pipeline=0, textures={}, samplers={}, uniforms={}, buffers={},
                     targets=set(), present=0)
        cmd = self.vm.obj(CMD, state)
        self.active[cmd] = set()
        self._hold(cmd, device)
        return cmd

    def _pass(self, p):
        vm = self.vm
        color = vm.obj(COLOR, dict(texture=0, clearColor=(0.,0.,0.,0.), loadAction=0, storeAction=0))
        colors = vm.obj(COLOR+'Array', [color])
        depth = vm.obj(DEPTH, dict(texture=0, clearDepth=1., loadAction=0, storeAction=0))
        vm.objects[p][1] = dict(colorAttachments=colors, depthAttachment=depth)
        vm.objc.owned_arrays[p] = (colors, depth)
        vm.objc.owned_arrays[colors] = (color,)
        return p

    def _begin(self, cmd, state, rpd):
        vm = self.vm
        require(not state['status'] and not state['encoder'], 'render encoder already active')
        desc = vm.handle(rpd, PASS)
        array = desc['colorAttachments']
        color = vm.handle(vm.handle(array, COLOR + 'Array')[0], COLOR)
        depth = vm.handle(desc['depthAttachment'], DEPTH) if 'depthAttachment' in desc else {}
        target = color['texture']
        z = depth.get('texture', 0)
        require(target or z, 'missing render target')
        dimensions = set()
        for ptr in (target, z):
            if not ptr:continue
            tex = vm.handle(ptr, 'MTLTexture')
            require(tex['device'] == state['device'] and tex['usage'] & 4, 'invalid render target')
            require((ptr==z)==(tex['pixelFormat']==252), 'wrong attachment format')
            self._hold(cmd, ptr)
            dimensions.add((tex['width'],tex['height']))
        require(len(dimensions)==1, 'attachment dimensions differ')
        if target:state['targets'].add(target)
        start = Record(op=3, a=vm.metal_abi.textures.get(target), b=vm.metal_abi.textures.get(z))
        start.args[:2] = color['loadAction'], color['storeAction']
        start.floats[:4] = color['clearColor']
        if z:
            start.args[3:7] = depth['loadAction'], depth['storeAction'], 7, 0
            start.floats[4] = depth['clearDepth']
        viewport = Record(op=33)
        viewport.floats[:] = (0, 0, tex['width'], tex['height'], 0, 1)
        state['records'].extend([start, viewport])
        state['pipeline'] = 0
        state['textures'].clear()
        state['samplers'].clear()
        state['uniforms'].clear()
        state['buffers'].clear()
        state['encoder'] = vm.obj(ENC, cmd, True)
        return state['encoder']

    def _encode(self, cmd, state, op, args):
        vm = self.vm
        records = state['records']
        require(len(records) < 65536, 'too many render records')
        if op == 'setRenderPipelineState:':
            ptr = args[0]
            require(vm.handle(ptr, 'MTLRenderPipelineState')['device'] == state['device'],
                    'pipeline belongs to another device')
            self._hold(cmd, ptr)
            records.append(Record(op=22, a=vm.pipeline.native(ptr)))
            state['pipeline'] = ptr
        elif op == 'setDepthStencilState:':
            ptr = args[0]
            if ptr:
                require(vm.handle(ptr,'MTLDepthStencilState')['device']==state['device'],'wrong depth device')
                self._hold(cmd,ptr)
            record = Record(op=43)
            record.args[:2] = vm.pipeline.depth_args(ptr) if ptr else (7,0)
            records.append(record)
        elif op == 'setDepthBias:slopeScale:clamp:':
            record = Record(op=44)
            record.floats[:3] = struct.unpack('<3f',struct.pack('<3I',*(vm.uc.reg_read(S0+i) for i in range(3))))
            records.append(record)
        elif op in ('setCullMode:', 'setFrontFacingWinding:'):
            cull = op == 'setCullMode:'
            require(args[0] <= (2 if cull else 1), 'invalid raster state')
            records.append(Record(op=35 if cull else 36, slot=args[0]))
        elif op in BYTES:
            src, n, slot = args[:3]
            require(src and 0 < n <= 4096 and slot < 31, 'invalid inline shader arguments')
            raw = bytes(vm.uc.mem_read(src, n))
            buf = ct.create_string_buffer(raw)
            state['data'].append(buf)
            records.append(Record(op=BYTES[op], slot=slot, data=ct.addressof(buf), length=n))
            state['uniforms'][BYTES[op], slot] = raw
        elif op in BUFFERS:
            ptr, offset, slot = args[:3]
            require(slot < 31, 'invalid buffer slot')
            native = None
            if ptr:
                desc = vm.handle(ptr, 'MTLBuffer')
                require(desc['device'] == state['device'] and offset < desc['length'],
                        'invalid buffer device or offset')
                self._hold(cmd, ptr)
                native = vm.metal_abi.buffers[ptr]['handle']
            state['buffers'][BUFFERS[op], slot] = ptr
            record = Record(op=BUFFERS[op], slot=slot, a=native)
            record.args[0] = offset
            records.append(record)
        elif op in OFFSETS:
            offset, slot = args[:2]
            code = OFFSETS[op]
            ptr = state['buffers'].get((code - 2, slot))
            require(ptr and offset < vm.handle(ptr, 'MTLBuffer')['length'], 'invalid buffer offset')
            record = Record(op=code, slot=slot)
            record.args[0] = offset
            records.append(record)
        elif op in BINDINGS:
            ptr, slot = args[:2]
            opcode, typ = BINDINGS[op]
            require(slot < (128 if typ == 'MTLTexture' else 16), 'bad render binding index')
            native = None
            if ptr:
                require(vm.handle(ptr, typ)['device'] == state['device'], 'cross-device binding')
                self._hold(cmd, ptr)
                native = vm.metal_abi.textures[ptr] if typ == 'MTLTexture' else vm.pipeline.native(ptr)
            state['textures' if typ == 'MTLTexture' else 'samplers'][opcode, slot] = ptr
            records.append(Record(op=opcode, slot=slot, a=native))
        elif op in (INDEXED, 'drawPrimitives:vertexStart:vertexCount:', 'drawPrimitives:vertexStart:vertexCount:instanceCount:'):
            if op == INDEXED:
                primitive, count, typ, buf, offset = args[:5]
                desc = vm.handle(buf, 'MTLBuffer')
                require(typ in (0,1) and desc['device']==state['device'] and offset%(2<<typ)==0
                        and offset+count*(2<<typ)<=desc['length'], 'bad index buffer range')
                self._hold(cmd, buf)
                first, instances = 0, 1
                record = Record(op=38, slot=primitive, a=vm.metal_abi.buffers[buf]['handle'])
                record.args[:4] = count, typ, offset, instances
            else:
                primitive, first, count = args[:3]
                instances = args[3] if 'instanceCount:' in op else 1
                record = Record(op=37, slot=primitive)
                record.args[:3] = first, count, instances
            require(primitive <= 4 and first + count <= 2**24 and instances <= 2**20,
                    'unsupported primitive or draw size')
            pipeline = vm.handle(state['pipeline'], 'MTLRenderPipelineState')
            records.append(record)
            state['draws'].append(dict(vertex=vm.metal_functions[pipeline['vertexFunction']],
                                       indexed=op==INDEXED,
                                       fragment=vm.metal_functions.get(pipeline['fragmentFunction']),
                                       primitive=primitive, start=first, count=count, instances=instances,
                                       vertexBuffer=state['buffers'].get((23, 0), 0),
                                       texture=state['textures'].get((31, 0), 0),
                                       sampler=state['samplers'].get((32, 0), 0)))
        elif op == 'endEncoding':
            records.append(Record(op=4))
            state['encoder'] = 0
        else:
            return NotImplemented
        return 0

    def _submit(self, cmd, state):
        vm, lib = self.vm, self.vm.metal_abi.lib
        require(not state['status'] and not state['encoder'] and state['records'], 'invalid render commit')
        records = (Record * len(state['records']))(*state['records'])
        device = vm.handle(state['device'], 'MTLDevice')
        with ExitStack() as stack:
            queue = vm.metal.checked(lib.rm_object(device, 1, 64))
            stack.callback(vm.metal.destroy, queue)
            cb = vm.metal.checked(lib.rm_record(queue, records, len(records)))
            stack.callback(vm.metal.destroy, cb)
            vm.metal.checked(lib.rm_commit(cb, _completed, None))
            vm.metal.checked(lib.rm_wait(cb, False))
            state['status'] = lib.rm_status(cb)
            require(state['status'] == 4, 'GPU render command did not complete')
        if state['present']:
            target = vm.handle(state['present'], DRAWABLE)['texture']
            desc = vm.handle(target, 'MTLTexture')
            raw = vm.metal_abi.blit_readback(target)
            require(len(raw) == desc['width'] * desc['height'] * 4, 'incomplete drawable')
            self.frame = raw
            self.presented += 1
            self.last = dict(width=desc['width'], height=desc['height'], draws=state['draws'],
                             records=len(records), status=state['status'], presented=self.presented,
                             passes=[dict(color=bool(r.a),depth=bool(r.b)) for r in records if r.op==3],
                             blitStatus=vm.metal_abi.blit_status,
                             clearColor=next((list(r.floats[:4]) for r in records
                                              if r.op == 3 and r.a == vm.metal_abi.textures[target]), None))
            vm.trace.append('CAMetalDrawable presented %dx%d' % (desc['width'], desc['height']))
        self._cancel(cmd)
        vm.trace.append('Metal GPU completed %d records, %d guest draws' %
                        (len(records), len(state['draws'])))
        return 0

    def send(self, p, op, args):
        obj = self.vm.objects.get(p)
        if not obj:
            return NotImplemented
        kind, value, _ = obj
        if kind in VIEWS and op in ('currentDrawable', 'currentRenderPassDescriptor'):
            return self._current(p, value, op)
        if kind == DRAWABLE and op == 'texture':
            return value['texture']
        if kind == 'MTLCommandQueue' and op == 'commandBuffer':
            return self.vm.autorelease(self._command(value))
        if kind == 'Class' and value == PASS and op in ('renderPassDescriptor','new'):
            ptr = self._pass(self.vm.objc.alloc_instance(p))
            return self.vm.autorelease(ptr) if op=='renderPassDescriptor' else ptr
        if kind == PASS and op == 'init' and not value:
            return self._pass(p)
        if kind == PASS and value and op in ('colorAttachments','depthAttachment') and op in value:
            return value[op]
        if kind == COLOR + 'Array' and op == 'objectAtIndexedSubscript:':
            require(args[0] < len(value), 'invalid render attachment')
            return value[args[0]]
        if kind in (COLOR,DEPTH):
            if op == 'setTexture:':
                vm = self.vm
                if args[0]:vm.handle(args[0], 'MTLTexture')
                old = vm.objc.owned_arrays.pop(p, ())
                if args[0]:vm.objc.owned_arrays[p] = (vm.ref(args[0],1),)
                for child in old:vm.ref(child,-1)
                value['texture'] = args[0]
                return 0
            if kind == DEPTH and op == 'setClearDepth:':
                value['clearDepth'] = self.vm.kit._doubles(1)[0]
                return 0
            if kind == COLOR and op == 'setClearColor:':
                # MTLClearColor is four doubles passed as a homogeneous aggregate.
                bits = [self.vm.uc.reg_read(D0 + i) for i in range(4)]
                value['clearColor'] = struct.unpack('<4d', struct.pack('<4Q', *bits))
                return 0
            if op in ('setLoadAction:', 'setStoreAction:'):
                value['loadAction' if op == 'setLoadAction:' else 'storeAction'] = args[0]
                return 0
            if op in ('texture', 'loadAction', 'storeAction'):
                return value[op]
        if kind == CMD and 'records' in value:
            if op == 'renderCommandEncoderWithDescriptor:':
                return self._begin(p, value, args[0])
            if op == 'presentDrawable:':
                target = self.vm.handle(args[0], DRAWABLE)['texture']
                require(not value['present'] and not value['status'] and not value['encoder']
                        and target in value['targets'], 'drawable is not a completed target')
                self._hold(p, args[0])
                value['present'] = args[0]
                return 0
            if op == 'commit':
                return self._submit(p, value)
            if op == 'waitUntilCompleted':
                require(value['status'] == 4, 'GPU command incomplete')
                return 0
            if op == 'status':
                return value['status']
        if kind == ENC and isinstance(value, int) and op not in (
                'retain', 'release', 'autorelease', 'class', 'retainCount'):
            state = self.vm.handle(value, CMD)
            require(state['encoder'] == p, 'render encoder no longer active')
            return self._encode(value, state, op, args)
        return NotImplemented

    def _invoke(self, pc, renderer, cmd, rpd):
        # vm.call starts on the lab's fixed guest stack. Save any live Swift
        # frames (including the Darwin red zone) when invoked after LC_MAIN.
        from runtime import STACK
        vm, uc = self.vm, self.vm.uc
        sp, top = uc.reg_read(SP), STACK + 0x200000
        low = max(STACK, sp - 128)
        stack = bytes(uc.mem_read(low, top - low)) if STACK <= sp < top else None
        context, status = uc.context_save(), vm.exit_status
        try:
            uc.reg_write(SELF, renderer)
            return vm.call(pc, cmd, rpd)
        finally:
            uc.context_restore(context)
            if stack:
                uc.mem_write(low, stack)
            vm.exit_status = status

    def render_title(self, renderer, width, height):
        """Call the original Swift method and read the submitted BGRA target."""
        vm = self.vm
        self.last = {}
        require(0 < width <= 4096 and 0 < height <= 4096, 'invalid render dimensions')
        cls = vm.image.symbols[RENDERER + 'N']
        require(vm.abi.get(renderer) == cls, 'expected a live WorldRenderer')
        fields = vm.objc.records[cls].ivars
        device = vm.abi.get(renderer + fields['device'].offset)
        vm.handle(device, 'MTLDevice')
        pc = vm.image.symbols[TITLE]
        with ExitStack() as stack:
            def own(ptr):
                stack.callback(vm.ref, ptr, -1)
                return ptr

            pool = vm.service('objc_autoreleasePoolPush', *([0] * 8))
            stack.callback(vm.service, 'objc_autoreleasePoolPop', pool, *([0] * 7))
            descriptor = own(vm.obj('MTLTextureDescriptor', dict(pixelFormat=80, width=width,
                             height=height, usage=5, mipmapLevelCount=1, storageMode=0)))
            target = own(vm.metal_abi.send(device, 'newTextureWithDescriptor:', (descriptor,)))
            color = own(vm.obj(COLOR, dict(texture=target, clearColor=(0., 0., 0., 0.),
                                           loadAction=0, storeAction=1)))
            colors = own(vm.obj(COLOR + 'Array', [color]))
            rpd = own(vm.obj(PASS, dict(colorAttachments=colors)))
            cmd = own(self._command(device))
            stack.callback(self._cancel, cmd)
            encoder = own(self._invoke(pc, renderer, cmd, rpd))
            require(vm.handle(encoder, ENC) == cmd, 'guest returned an unrelated encoder')
            self.send(encoder, 'endEncoding', ())
            self.send(cmd, 'commit', ())
            self.send(cmd, 'waitUntilCompleted', ())
            state = vm.handle(cmd, CMD)
            raw = vm.metal_abi.blit_readback(target)
            require(len(raw) == width * height * 4, 'invalid GPU readback')
            self.last = dict(function=hex(pc), width=width, height=height, draws=state['draws'],
                             records=len(state['records']), status=state['status'],
                             blitStatus=vm.metal_abi.blit_status,
                             clearColor=list(state['records'][0].floats[:4]))
            return raw

    def _cancel(self, cmd):
        for ptr in self.active.pop(cmd, ()):
            self.vm.ref(ptr, -1)
