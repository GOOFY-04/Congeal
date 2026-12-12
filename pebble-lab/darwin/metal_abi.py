"""ObjC Metal texture and buffer calls from the ARM64 guest to ReverseMolten.

Guest objects store only descriptors and guest IDs. Native handles and data
pointers used by the C ABI always come from this process.
"""
import ctypes as ct
import struct
from contextlib import ExitStack

from unicorn import UC_QUERY_PAGE_SIZE, UC_PROT_READ, UC_PROT_WRITE
from unicorn.arm64_const import UC_ARM64_REG_SP as SP
from image import require

P, U, Q, B = ct.c_void_p, ct.c_uint32, ct.c_uint64, ct.c_bool
Done = ct.CFUNCTYPE(None, P)
PIXEL_BYTES = {70: 4, 80: 4, 115: 8, 252: 4}
BLIT = 'MTLBlitCommandEncoder'
UPLOAD = ('copyFromBuffer:sourceOffset:sourceBytesPerRow:sourceBytesPerImage:'
          'sourceSize:toTexture:destinationSlice:destinationLevel:destinationOrigin:')


@Done
def _completed(user):
    # The library requires a live callback. rm_wait/status verify completion.
    pass


class Record(ct.Structure):
    """include/ReverseMolten/API.hpp RMRecord, 64-bit host ABI."""
    _fields_ = [('op', U), ('slot', U), ('a', P), ('b', P), ('args', Q*12),
                ('floats', ct.c_double*6), ('data', P), ('length', ct.c_size_t)]


class MetalABI:
    def __init__(self, vm):
        self.vm = vm
        # Swift pendingAtlasUploads holds a strong MTLBuffer and a slice index.
        staged = 'So9MTLBuffer_p3buf_Si5slicet'
        vm.abi.layout[staged] = (16, 16, 0x10007, 0)
        vm.abi.ref_offsets[staged] = (0,)
        self.textures = {}
        self.texture_sizes = {}
        self.texture_bytes = 0
        self.buffers = {}
        self.buffer_bytes = 0
        self.page_size = vm.uc.query(UC_QUERY_PAGE_SIZE)
        self.mapping_top = 0x600000000
        self.devices = {}
        self.lib = None
        self.uploads = []
        self.blit_status = None

    def _bind(self):
        if self.lib is not None:
            return
        require(ct.sizeof(Record) == 184, 'wrong ReverseMolten record ABI')
        lib = self.vm.metal.lib
        for name, result, args in (
            ('texture', P, [P, U, U, U, U, U, U]),
            ('texture_layers', P, [P, U, U, U, U, U, U, U]),
            ('region', B, [P, B, U, U, U, U, U, Q, P, Q]),
            ('region_slice', B, [P, B, U, U, U, U, U, Q, P, Q, U]),
            ('object', P, [P, U, U]),
            ('buffer', P, [P, Q, U, P]),
            ('contents', P, [P]),
            ('record', P, [P, ct.POINTER(Record), Q]),
            ('commit', B, [P, Done, P]),
            ('wait', B, [P, B]),
            ('status', U, [P]),
        ):
            fn = getattr(lib, 'rm_' + name)
            fn.restype = result
            fn.argtypes = args
        self.lib = lib

    def close(self):
        for ptr in tuple(self.buffers):
            self.release_buffer(ptr)
        for ptr in tuple(self.textures):
            self.release_texture(ptr)
        self.devices.clear()

    def _buffer(self, device, length, options, source=0):
        """Allocate a single native buffer, with no duplicate guest allocation."""
        if options not in (0, 1, 2 << 4) or (source and options == 2 << 4):
            return NotImplemented
        storage = options >> 4
        require(0 < length <= 128 << 20, 'invalid Metal buffer length')
        # A guest mapping must never expose bytes belonging to a neighbouring
        # allocation. Reserve the complete last page, even for a 48-byte quad.
        size = (length + self.page_size - 1) & -self.page_size
        require(self.buffer_bytes + size <= 256 << 20 and len(self.buffers) < 2048,
                'lab Metal buffer limit')
        vm = self.vm
        native = vm.handle(device, 'MTLDevice')
        self._bind()
        handle = vm.metal.checked(self.lib.rm_buffer(native, size, storage, None))
        try:
            if source:
                # Copy in bounded chunks. The source is always a guest VA.
                dst = vm.metal.checked(self.lib.rm_contents(handle))
                chunk = 256 << 10
                for off in range(0, length, chunk):
                    n = min(chunk, length-off)
                    ct.memmove(dst + off, bytes(vm.uc.mem_read(source + off, n)), n)
            ptr = vm.obj('MTLBuffer', dict(length=length, storageMode=storage,
                         resourceOptions=options, cpuCacheMode=options & 15, device=device))
            self.devices[ptr] = vm.ref(device, 1)
            self.buffers[ptr] = dict(handle=handle, size=size, address=0)
            self.buffer_bytes += size
            vm.trace.append('Metal buffer %d bytes, storage %d' % (length, storage))
            return ptr
        except BaseException:
            vm.metal.destroy(handle)
            raise

    def _contents(self, buffer):
        vm = self.vm
        if vm.handle(buffer, 'MTLBuffer')['storageMode'] == 2:
            return 0
        entry = self.buffers[buffer]
        if not entry['address']:
            # Map the host-visible Vulkan allocation directly and lazily.
            # Non-executable virtual addresses have a guard page between them.
            address = self.mapping_top
            end = address + entry['size'] + self.page_size
            require(end < 0x10000000000, 'guest Metal address range exhausted')
            native = vm.metal.checked(self.lib.rm_contents(entry['handle']))
            vm.uc.mem_map_ptr(address, entry['size'], UC_PROT_READ | UC_PROT_WRITE, native)
            entry['address'] = address
            self.mapping_top = end
        return entry['address']

    def release_buffer(self, ptr):
        if ptr not in self.buffers:
            return
        entry = self.buffers[ptr]
        if entry['address']:
            self.vm.uc.mem_unmap(entry['address'], entry['size'])
        self.vm.metal.destroy(entry['handle'])
        self.buffer_bytes -= entry['size']
        del self.buffers[ptr]
        self.vm.ref(self.devices.pop(ptr), -1)

    def destroy_staged(self, array):
        """Release the references owned by a dying pendingAtlasUploads array.

        The command buffer has independent holds until submission completes.
        A Swift move into larger storage leaves the old array's count at zero.
        """
        vm = self.vm
        count = vm.abi.get(array+16)
        require(32+16*count <= vm.sizes[array], 'invalid staged atlas storage')
        for i in range(count):
            ptr = vm.abi.get(array+32+i*16)
            vm.handle(ptr, 'MTLBuffer')
            vm.ref(ptr, -1)

    def _texture(self, device, descriptor):
        vm = self.vm
        desc = vm.handle(descriptor, 'MTLTextureDescriptor').copy()
        native = vm.handle(device, 'MTLDevice')
        self._bind()
        w, h = desc['width'], desc['height']
        layers = desc.get('arrayLength', 1)
        array = desc.get('textureType', 2) == 3
        require(1 <= layers <= 2048 and (array or layers == 1), 'invalid layer count')
        require(1 <= w <= 4096 and 1 <= h <= 4096 and w*h <= 2**23, 'invalid texture size')
        require(desc['pixelFormat'] in PIXEL_BYTES, 'unsupported texture format')
        size = PIXEL_BYTES[desc['pixelFormat']] * layers * sum(
            max(1, w >> m) * max(1, h >> m) for m in range(desc['mipmapLevelCount']))
        require(len(self.textures) < 128 and self.texture_bytes + size <= 256 << 20,
                'lab texture limit')
        args = (native, desc['pixelFormat'], w, h, desc['usage'], desc['storageMode'],
                desc['mipmapLevelCount'])
        handle = vm.metal.checked(self.lib.rm_texture_layers(*args, layers) if array
                                  else self.lib.rm_texture(*args))
        try:
            ptr = vm.obj('MTLTexture', dict(desc, device=device))
            self.devices[ptr] = vm.ref(device, 1)
            self.textures[ptr] = handle
            self.texture_sizes[ptr] = size
            self.texture_bytes += size
            return ptr
        except BaseException:
            vm.metal.destroy(handle)
            raise

    def release_texture(self, ptr):
        if ptr in self.textures:
            self.vm.metal.destroy(self.textures.pop(ptr))
            self.texture_bytes -= self.texture_sizes.pop(ptr)
            self.vm.ref(self.devices.pop(ptr), -1)

    def _region(self, texture, region, level, address, pitch, write, layer=0, image_pitch=0):
        # MTLRegion is a six-word aggregate passed indirectly on Darwin ARM64.
        vm = self.vm
        desc = vm.handle(texture, 'MTLTexture')
        require(texture in self.textures, 'unknown Metal texture')
        require(desc['storageMode'] == 0, 'private texture needs a blit')
        require(level < desc['mipmapLevelCount'], 'invalid texture level')
        require(0 <= layer < desc.get('arrayLength', 1), 'invalid texture slice')
        x, y, z, w, h, depth = region
        require(z == 0 and depth == 1 and w and h and
                x+w <= max(1, desc['width'] >> level) and
                y+h <= max(1, desc['height'] >> level), 'invalid 2D region')
        row = w*PIXEL_BYTES[desc['pixelFormat']]
        length = (h-1)*pitch + row
        require(row <= pitch <= 2**21 and length <= 2**25, 'invalid texture pitch')
        require(not image_pitch or image_pitch >= length, 'invalid bytes per image')
        require(address or not write, 'missing source bytes')
        # The title image is about 28 MiB. Bound each transfer to a stripe
        # of at most 2 MiB rather than mirroring the entire image in Python.
        rows = (2 << 20) // pitch
        result = bytearray() if not address else None
        for start in range(0, h, rows):
            n = min(rows, h-start)
            size = (n-1)*pitch + row
            if address:
                # Preserve the caller's row padding on getBytes:.
                data = vm.uc.mem_read(address + start*pitch, size)
            else:
                data = bytearray(size)
            ptr = (ct.c_ubyte * size).from_buffer(data)
            args = (self.textures[texture], write, level, x, y+start, w, n, pitch, ptr, size)
            vm.metal.checked(self.lib.rm_region_slice(*args, layer)
                             if desc.get('textureType') == 3 else self.lib.rm_region(*args))
            if result is not None:
                result.extend(data)
            elif not write:
                vm.uc.mem_write(address + start*pitch, bytes(data))
        if write:
            self.uploads.append((texture, level, address, pitch, length))
            if not layer:
                vm.trace.append('Metal replaceRegion %dx%d level=%d pitch=%d' % (w, h, level, pitch))
        return bytes(result) if result is not None else None

    def readback(self, texture, layer=0):
        desc = self.vm.handle(texture, 'MTLTexture')
        w, h = desc['width'], desc['height']
        row = w*PIXEL_BYTES[desc['pixelFormat']]
        return self._region(texture, (0, 0, 0, w, h, 1), 0, 0, row, False, layer)

    def blit_readback(self, texture, layer=0):
        """A host verification transfer, independent of the guest's replaceRegion."""
        vm = self.vm
        desc = vm.handle(texture, 'MTLTexture')
        require(texture in self.textures, 'unowned texture')
        require(0 <= layer < desc.get('arrayLength', 1), 'invalid texture slice')
        device = vm.handle(desc['device'], 'MTLDevice')
        w, h = desc['width'], desc['height']
        row = w*PIXEL_BYTES[desc['pixelFormat']]
        pitch = (row + 255) & ~255
        n = h*pitch
        def encode(r, dst):
            r.op, r.a, r.b = 9, self.textures[texture], dst
            r.args[:6] = (0, pitch, n, w, h, 1)
            r.args[10] = layer

        raw = self._download(device, n, encode)
        vm.trace.append('GPU texture download completed %dx%d' % (w, h))
        return raw if pitch == row else b''.join(raw[i:i+row] for i in range(0, n, pitch))

    def blit_buffer(self, buffer, offset, size):
        """Verify a bounded slice by copying it through a GPU blit encoder."""
        desc = self.vm.handle(buffer, 'MTLBuffer')
        require(0 <= offset and 0 < size <= 1 << 20 and offset + size <= desc['length'],
                'invalid Metal buffer readback range')
        require((offset | size) & 3 == 0, 'unaligned buffer copy')

        def encode(r, dst):
            r.op, r.a, r.b = 5, self.buffers[buffer]['handle'], dst
            r.args[:3] = (offset, 0, size)

        return self._download(self.vm.handle(desc['device'], 'MTLDevice'), size, encode)

    def _download(self, device, n, encode):
        vm, lib = self.vm, self.lib
        self.blit_status = None
        with ExitStack() as cleanup:
            def own(handle):
                vm.metal.checked(handle)
                cleanup.callback(vm.metal.destroy, handle)
                return handle

            queue = own(lib.rm_object(device, 1, 64))
            dst = own(lib.rm_buffer(device, n, 0, None))
            # Ops.inc: Blit, Download or CopyBuffer, End.
            records = (Record * 3)()
            records[0].op, records[2].op = 1, 4
            encode(records[1], dst)
            cmd = own(lib.rm_record(queue, records, len(records)))
            vm.metal.checked(lib.rm_commit(cmd, _completed, None))
            vm.metal.checked(lib.rm_wait(cmd, False))
            self.blit_status = lib.rm_status(cmd)
            require(self.blit_status == 4, 'GPU download failed')
            return ct.string_at(vm.metal.checked(lib.rm_contents(dst)), n)

    def _blit(self, receiver, cmd, op, args):
        vm = self.vm
        state = vm.handle(cmd, 'MTLCommandBuffer')
        require(state['encoder'] == receiver and not state['status'], 'inactive blit encoder')
        records = state['records']
        require(len(records) < 65536, 'too many blit records')
        if op == 'endEncoding':
            records.append(Record(op=4))
            state['encoder'] = 0
            return 0
        if op != UPLOAD:
            return NotImplemented
        # Darwin arm64 passes MTLSize and MTLOrigin indirectly. The last
        # three arguments follow x7 on the caller's guest stack.
        buf, off, pitch, image_pitch, size, tex = args[:6]
        layer, level, origin = struct.unpack('<3Q', vm.uc.mem_read(vm.uc.reg_read(SP), 24))
        w, h, depth = struct.unpack('<3Q', vm.uc.mem_read(size, 24))
        x, y, z = struct.unpack('<3Q', vm.uc.mem_read(origin, 24))
        src, dst = vm.handle(buf, 'MTLBuffer'), vm.handle(tex, 'MTLTexture')
        require(src['device'] == dst['device'] == state['device'], 'cross-device blit')
        require(buf in self.buffers and tex in self.textures, 'unknown blit resource')
        require(layer < dst.get('arrayLength', 1) and level < dst['mipmapLevelCount'],
                'invalid texture slice or level')
        require(w and h and depth == 1 and z == 0 and
                x+w <= max(1, dst['width'] >> level) and
                y+h <= max(1, dst['height'] >> level), 'invalid blit region')
        bpp = PIXEL_BYTES[dst['pixelFormat']]
        length = (h-1)*pitch + w*bpp
        require(not (off % bpp or pitch % bpp) and w*bpp <= pitch <= 2**21 and
                off+length <= src['length'] and (not image_pitch or image_pitch >= length),
                'invalid blit buffer layout')
        vm.encoder._hold(cmd, buf)
        vm.encoder._hold(cmd, tex)
        upload = Record(op=8, a=self.buffers[buf]['handle'], b=self.textures[tex])
        upload.args[:11] = off, pitch, image_pitch, w, h, depth, x, y, z, level, layer
        records.append(upload)
        return 0

    def send(self, receiver, selector, args):
        vm = self.vm
        obj = vm.objects.get(receiver)
        if not obj:
            return NotImplemented
        kind, value, _ = obj
        if kind not in ('Class', 'MTLTextureDescriptor', 'MTLDevice', 'MTLTexture', 'MTLBuffer',
                        'MTLCommandBuffer', BLIT):
            return NotImplemented
        op = selector if isinstance(selector, str) else vm.text(selector)
        if kind == 'MTLCommandBuffer' and op == 'blitCommandEncoder' and 'records' in value:
            require(not value['status'] and not value['encoder'] and receiver in vm.encoder.active,
                    'command buffer unavailable for blit')
            require(len(value['records']) < 65535, 'too many blit records')
            value['records'].append(Record(op=1))
            value['encoder'] = vm.obj(BLIT, receiver, True)
            return value['encoder']
        if kind == BLIT:
            return self._blit(receiver, value, op, args)
        if kind == 'MTLDevice' and op == 'newBufferWithLength:options:':
            return self._buffer(receiver, args[0], args[1])
        if kind == 'MTLDevice' and op == 'newBufferWithBytes:length:options:':
            require(args[0], 'missing buffer contents')
            return self._buffer(receiver, args[1], args[2], args[0])
        if kind == 'MTLBuffer' and receiver in self.buffers:
            if op == 'contents':
                return self._contents(receiver)
            if op in value:
                return value[op]
        if kind == 'Class' and value == 'MTLTextureDescriptor':
            if op != 'texture2DDescriptorWithPixelFormat:width:height:mipmapped:':
                return NotImplemented
            pixel, w, h, mip = args[:4]
            if pixel not in PIXEL_BYTES:
                return NotImplemented
            require(1 <= w <= 4096 and 1 <= h <= 4096 and w*h <= 2**23, 'invalid texture size')
            levels = max(w, h).bit_length() if mip & 1 else 1
            p = vm.objc.alloc_instance(receiver)
            vm.objects[p][1] = dict(pixelFormat=pixel, width=w, height=h,
                                    mipmapLevelCount=levels, storageMode=0, usage=1)
            return vm.autorelease(p)
        if kind == 'MTLTextureDescriptor':
            if op == 'init':
                require(value is None, 'descriptor already initialized')
                obj[1] = dict(pixelFormat=70, width=1, height=1, mipmapLevelCount=1,
                              textureType=2, arrayLength=1, storageMode=0, usage=1)
                return receiver
            setters = {'setUsage:': ('usage', range(8)), 'setStorageMode:': ('storageMode', (0, 2)),
                       'setTextureType:': ('textureType', (2, 3)),
                       'setPixelFormat:': ('pixelFormat', PIXEL_BYTES),
                       'setWidth:': ('width', range(1, 4097)), 'setHeight:': ('height', range(1, 4097)),
                       'setArrayLength:': ('arrayLength', range(1, 2049))}
            if op in setters:
                key, valid = setters[op]
                require(value is not None and args[0] in valid, 'unsupported texture ' + key)
                value[key] = args[0]
                return 0
        if kind == 'MTLDevice' and op == 'newTextureWithDescriptor:':
            return self._texture(receiver, args[0])
        if kind in ('MTLTextureDescriptor', 'MTLTexture') and isinstance(value, dict) and op in value:
            return value[op]
        if kind == 'MTLTexture':
            if op == 'arrayLength':
                return value.get(op, 1)
            if op == 'textureType':
                return value.get(op, 2)
            if op == 'replaceRegion:mipmapLevel:slice:withBytes:bytesPerRow:bytesPerImage:':
                ptr, level, layer, source, pitch, image_pitch = args[:6]
                region = struct.unpack('<6Q', vm.uc.mem_read(ptr, 48))
                require(source, 'missing texture bytes')
                self._region(receiver, region, level, source, pitch, True, layer, image_pitch)
                return 0
            if op == 'getBytes:bytesPerRow:bytesPerImage:fromRegion:mipmapLevel:slice:':
                dest, pitch, image_pitch, ptr, level, layer = args[:6]
                region = struct.unpack('<6Q', vm.uc.mem_read(ptr, 48))
                require(dest, 'missing output bytes')
                self._region(receiver, region, level, dest, pitch, False, layer, image_pitch)
                return 0
            if op == 'replaceRegion:mipmapLevel:withBytes:bytesPerRow:':
                ptr, level, source, pitch = args[:4]
                region = struct.unpack('<6Q', vm.uc.mem_read(ptr, 48))
                require(source, 'missing texture bytes')
                self._region(receiver, region, level, source, pitch, True)
                return 0
            if op == 'getBytes:bytesPerRow:fromRegion:mipmapLevel:':
                dest, pitch, ptr, level = args[:4]
                region = struct.unpack('<6Q', vm.uc.mem_read(ptr, 48))
                require(dest, 'missing output bytes')
                self._region(receiver, region, level, dest, pitch, False)
                return 0
        return NotImplemented
