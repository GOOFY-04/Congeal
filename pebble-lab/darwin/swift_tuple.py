"""Fixed-layout Swift tuples in the 64-bit Apple ABI."""
import re

from image import require

# See Swift's ABI/Mangling.rst, ABI/TypeMetadata.rst, and performBasicLayout
# in the runtime. Symbolic type references have already been resolved.
LABEL = re.compile(r'([1-9][0-9]{0,3})')
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z_0-9]*')
NON_POD, NON_INLINE, NON_BITWISE_TAKABLE = 0x10000, 0x20000, 0x100000
INCOMPLETE, NON_COPYABLE = 0x400000, 0x800000


def split_fields(name, layouts):
    """Recognize an unambiguous list of known types with optional ASCII labels."""
    if not name.endswith('t') or '_' not in name:
        return None
    body = name[:-1]
    keys = tuple(k for k in layouts if k and k in body)
    found = []
    budget = 256

    def visit(start, fields):
        nonlocal budget
        budget -= 1
        require(budget >= 0, 'ambiguous Swift tuple')
        if start == len(body):
            if len(fields) >= 2:
                found.append(fields)
            return
        if len(fields) == 16 or len(found) > 1:
            return
        for key in keys:
            if not body.startswith(key, start):
                continue
            i = start + len(key)
            ends = [(i, '')]
            length = LABEL.match(body, i)
            if length:
                stop = length.end() + int(length[1])
                label = body[length.end():stop]
                if stop <= len(body) and IDENTIFIER.fullmatch(label):
                    ends.append((stop, label))
            for j, label in ends:
                if not fields:
                    if not body.startswith('_', j):
                        continue
                    j += 1
                visit(j, fields + ((key, label),))
    visit(0, ())
    return found[0] if len(found) == 1 else None


def prepare(abi, name):
    fields = split_fields(name, abi.layout)
    if fields is None:
        # A concrete collection can be used before its own metadata request.
        # A collection reference is exactly one pointer in this ABI.
        for key in tuple(abi.layout):
            if name.startswith(key + '_'):
                other = name[len(key)+1:-1]
                if other.startswith(('Say', 'SDy', 'Shy')) and other.endswith('G') and other not in abi.layout:
                    abi.meta(other)
                    fields = split_fields(name, abi.layout)
                    break
    if fields is None:
        return None
    size = alignment = flags = extra = 0
    elements, references = [], []
    for ty, label in fields:
        width, stride, bits, spare = abi.layout[ty]
        mask = bits & 255
        if bits & (NON_BITWISE_TAKABLE | INCOMPLETE | NON_COPYABLE):
            return None
        require(not (mask & (mask+1)) and 0 <= width <= stride, 'invalid Swift field layout')
        offset = (size + mask) & ~mask
        elements.append((ty, label, offset))
        size = offset + width
        alignment = max(alignment, mask)
        flags |= bits & (NON_POD | 0x03000000)
        extra = max(extra, spare)
        if bits & NON_POD:
            offsets = abi.ref_offsets.get(ty, (0,) if width == stride == 8 else None)
            if offsets is None:
                return None
            references.extend(offset + n for n in offsets)
    if size > 24 or alignment > 7:
        flags |= NON_INLINE
    stride = max(1, (size+alignment) & ~alignment)
    require(stride <= 1 << 20, 'oversized Swift tuple')
    abi.layout[name] = size, stride, flags | alignment, extra
    if flags & NON_POD:
        abi.ref_offsets[name] = tuple(references)
    return tuple(elements)


def write_metadata(abi, address, elements):
    labels = 0
    if any(label for _, label, _ in elements):
        text = ''.join(label+' ' for _, label, _ in elements).encode('ascii')
        labels = abi.vm.bytes(text+b'\0')
    abi.put(address+8, 'QQ', len(elements), labels)
    for i, (ty, _, offset) in enumerate(elements):
        abi.put(address+24+i*16, 'QQ', abi.meta(ty), offset)
