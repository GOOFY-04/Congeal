"""Bounded ARM64 pointer streams from LC_DYLD_INFO[_ONLY].

Decode before mapping. Lazy imports are resolved eagerly, just as for chained
fixups. A lazy pointer may have both an initial rebase and a later bind.
"""
from image import get, require, span, string


def fixups(image, fields):
    image.weak_imports = set()
    for group in range(4):
        offset, length = fields[2 * group:2 * group + 2]
        if length:
            require(length <= 32 << 20, 'oversized dyld stream')
            _decode(image, span(image.raw, offset, length), group)


def _decode(image, data, group):
    rebasing, weak, lazy = group == 0, group == 2, group == 3
    index = 0
    segment = symbol = None
    cursor = addend = 0
    optional = False
    ordinal = -3 if weak else 0
    budget = 1 << 20

    def leb(signed=False):
        nonlocal index
        value = 0
        for shift in range(0, 70, 7):
            require(index < len(data), 'truncated dyld integer')
            byte = data[index]
            index += 1
            value |= (byte & 127) << shift
            if not byte & 128:
                if signed and byte & 64:
                    value -= 1 << (shift + 7)
                require(-(1 << 63) <= value < (1 << (63 if signed else 64)), 'dyld integer overflow')
                return value
        raise ValueError('oversized dyld integer')

    def select(number):
        require(number < len(image.segment_table), 'bad dyld segment')
        s = image.segment_table[number]
        require(s.prot & 2, 'dyld fixup outside data')
        return s

    def apply(count=1, skip=0):
        nonlocal cursor, budget
        require(segment is not None and count <= budget, 'invalid dyld fixup run')
        budget -= count
        for _ in range(count):
            require(cursor + 8 <= segment.filesz, 'dyld fixup outside segment')
            slot = segment.address + cursor
            if rebasing:
                image.rebases[slot] = get(image.raw, segment.offset + cursor, 'Q')[0]
            else:
                require(symbol, 'missing dyld symbol')
                image.binds[slot] = symbol
                image.ordinals[slot] = ordinal
                image.addends[slot] = addend
                if optional:
                    image.weak_imports.add(slot)
                else:
                    image.weak_imports.discard(slot)
            # dyld encodes backwards steps as unsigned 64-bit deltas.
            cursor = (cursor + 8 + skip) & 0xffffffffffffffff

    while index < len(data):
        op, arg = divmod(data[index], 16)
        index += 1
        if op == 0:
            require(not arg, 'invalid dyld done opcode')
            if not lazy:
                require(not any(data[index:]), 'trailing dyld bytes')
                return
            segment = symbol = None
            cursor = ordinal = addend = 0
            optional = False
        elif (rebasing and op == 1) or (not rebasing and op == 5):
            require(arg == 1, 'unsupported dyld relocation type')
        elif (rebasing and op == 2) or (not rebasing and op == 7):
            segment, cursor = select(arg), leb()
        elif (rebasing and op == 3) or (not rebasing and op == 8):
            cursor = (cursor + leb()) & 0xffffffffffffffff
        elif rebasing:
            if op == 4:
                cursor += arg * 8
            elif op in (5, 6):
                apply(arg if op == 5 else leb())
            elif op == 7:
                apply(skip=leb())
            elif op == 8:
                apply(leb(), leb())
            else:
                raise ValueError('unsupported rebase opcode')
        elif op in (1, 2, 3):
            ordinal = leb() if op == 2 else arg - 16 if op == 3 and arg else arg
        elif op == 4:
            # Weak symbol coalescing (ordinal -3) is independent of weak imports.
            optional = bool(arg & 1)  # BIND_SYMBOL_FLAGS_WEAK_IMPORT
            symbol = string(data, index)
            index += len(symbol.encode('utf-8')) + 1
        elif op == 6:
            addend = leb(signed=True)
        elif op == 9:
            apply()
        elif op == 10:
            apply(skip=leb())
        elif op == 11:
            apply(skip=arg * 8)
        elif op == 12:
            apply(leb(), leb())
        else:
            raise ValueError('unsupported bind opcode')
