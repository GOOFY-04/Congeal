"""Exercise Swift String imports and the original ARM64 PebbleCore.prettify."""
import hashlib
import argparse
import struct
from pathlib import Path

from runtime import BASE, Darwin, executable
from strings_abi import StringABI, RANGE_OF, SELF


def check(ok, reason):
    if not ok:
        raise AssertionError(reason)


def exercise(vm):
    abi = vm.abi
    string = next(x for x in abi.extensions if isinstance(x, StringABI))
    reg = abi.reg
    for sample in ('A','§','あ','🗻','中abc','a long UTF-8 string with 🌱'):
        first = vm.call('_$sSlsE5first7ElementQzSgvgSS17UnicodeScalarViewV_Tg5',*abi.string(sample))
        check(first==ord(sample[0]), 'guest first Unicode scalar')
    print('PASS original ARM64 first Unicode scalar, inline and heap strings')

    for sample, expected in (('1.5', 1.5), ('-7.4E-7', -7.4e-7), ('1.2E+52', 1.2e52),
                             ('1.42458217932142169', 1.42458217932142169), ('0x1.8p+1', 3.0),
                             (' 1', None), ('1abc', None), ('xyz', None), ('', None)):
        bits = vm.call('_$sSdySdSgxcSyRzlufCSS_Tt0g5', *abi.string(sample))
        value = None if reg(1) else struct.unpack('<d', struct.pack('<Q', bits))[0]
        check(value == expected, ('guest Double(String)', sample, value, expected))
    print('PASS original ARM64 Double(String) decimal, exponent, hex and invalid inputs')

    def run(prefix, *args):
        key, = [f for f in string.functions if f.startswith(prefix)]
        return string.call(key, *args)

    def read(lo):
        return abi.swift_string(lo, reg(1))

    text = 'é_家庭_🌱'
    value = abi.string(text)
    check(run('$sSS5count', *value) == 6, 'grapheme count')
    check(read(run('$sSSySJSS5', 15, *value)) == 'é', 'character')
    check(run('$sSS5index5after', 15, *value) == (2 << 16 | 7), 'after')
    check(run('$sSS5index6before', 2 << 16 | 7, *value) == 15, 'before')
    check(run('$sSS5index_8offsetBy07limited', 15, 2, 2 << 16 | 7, *value) == 0 and reg(1) == 1,
          'optional none')
    check(run('$sSS5index_8offsetBy07limited', 15, 1, 2 << 16 | 7, *value) == 2 << 16 | 7
          and reg(1) == 0, 'optional some')
    check(run('$sSS5count', *abi.string('e\u0301\r\n👩‍💻')) == 3, 'grapheme segmentation')
    ptr = vm.alloc(32)
    vm.uc.reg_write(SELF, ptr)
    abi.put(ptr, '4Q', *value, 0, len(text.encode()))
    check(''.join(read(run('$sSS8Iterator')) for _ in range(6)) == text, 'iterator contents')
    check(run('$sSS8Iterator') == 0 and reg(1) == 0, 'iterator nil')
    run('$ss11_StringGutsV4grow', 60)

    def current():
        return abi.swift_string(abi.get(ptr), abi.get(ptr + 8))

    check(current() == text and abi.get(abi.get(ptr+8)+16) >= 61, 'grow native UTF-8 buffer')
    run('$sSS6appendyySSF', *abi.string('landscape'))
    check(current() == text + 'landscape', 'append and release native buffer')
    check(read(run('$sSS10lowercased', *abi.string('Ä😀ABC'))) == 'ä😀abc', 'lowercase')
    try:
        run('$sSSySJSS5', 1 << 16 | 7, *value)
    except ValueError:
        pass
    else:
        raise AssertionError('invalid mid-scalar offset')
    print('PASS String, iterator, grapheme offsets, invalid indices, grow and append')

    buf = vm.alloc(64)
    check(run('$ss11_StringGutsV8copyUTF8', buf, 1, *value) == 0 and reg(1) == 1, 'short buffer')
    n = run('$ss11_StringGutsV8copyUTF8', buf, 64, *value)
    check(reg(1) == 0 and vm.uc.mem_read(buf, n) == text.encode(), 'copy UTF-8')
    abi.put(ptr, 'QQ', *abi.string('a_😄'))
    check(read(run('$sSS6remove2at', (2 << 16) | 7)) == '😄' and current() == 'a_', 'remove at')
    run('$sSS14removeSubrange', 15, (1 << 16) | 7)
    check(current() == '_', 'remove subrange')
    abi.put(buf, 'QQ', *abi.string('good'))
    run('$sSS6insert', buf, 15, abi.meta('SS'))
    run('$ss26DefaultStringInterpolationV13appendLiteral', *abi.string('day'))
    check(current() == 'good_day', 'insert and interpolate')
    for value, expected in [(0.05, '0.05'), (0.1, '0.1'), (-0., '-0.0'), (1.e25, '1e+25')]:
        abi.put(ptr, 'QQ', *abi.string('trees:oak_sparse:0:'))
        vm.kit._return_doubles(value)
        run('$sSd5write', ptr, abi.meta('s26DefaultStringInterpolationV'))
        check(current() == 'trees:oak_sparse:0:' + expected, 'Double interpolation')
    abi.put(ptr, 'q', -35)
    check(read(run('$ss23CustomStringConvertible', abi.meta('Si'))) == '-35', 'signed decimal')
    check(read(run('$sSS_5radix', ptr, 36, 1, abi.meta('Si'))) == '-Z', 'base 36')
    storage = abi.array('s12StaticStringV', 2, 2)
    abi.put(storage + 32, 'QQB', vm.bytes(b'air'), 3, 2)
    abi.put(storage + 56, 'QQB', ord('🙂'), 0, 1)
    for item, expected in [('air', 0), ('🙂', 1), ('unknown', -1)]:
        check(run('$ss21_findStringSwitchCase', storage, *abi.string(item)) == expected,
              'StaticString switch')
    print('PASS UTF-8 copy, editing, interpolation, decimal, radix and static switch')
    locale = vm.alloc(8)
    abi.put(locale, 'Q', 0)
    abi.put(ptr, 'QQ', *abi.string('界§abc'))
    abi.put(buf, 'QQ', *abi.string('§'))
    start = run(RANGE_OF, buf, 0, 0, 0, 1, locale, abi.meta('SS'), abi.meta('SS'))
    check(not reg(2) and (start >> 16, reg(1) >> 16) == (3, 5), 'literal UTF-8 search offsets')
    abi.put(buf, 'QQ', *abi.string('.*'))
    try:
        run(RANGE_OF, buf, 1024, 0, 0, 1, locale, abi.meta('SS'), abi.meta('SS'))
    except NotImplementedError:
        pass
    else:
        raise AssertionError('non-stock pattern must be rejected')

    # Execute real guest split, map, the separator closure, and the join call.
    for s, expect in [
        ('air', 'Air'), ('iron_block', 'Iron Block'), ('__fast__red_', 'Fast Red'), ('', ''),
        ('mossy_golden_tree_leaves', 'Mossy Golden Tree Leaves'), ('é_家庭_🌱', 'É 家庭 🌱'),
        ('e\u0301_👩‍💻_ßeta', 'E\u0301 👩‍💻 SSeta'),
    ]:
        out = read(vm.call('_$s10PebbleCore8prettifyyS2SF', *abi.string(s)))
        check(out == expect, (out, expect))
        print('PASS stock prettify', ascii(s), ascii(out))

    # Calls into the three original ARM64 ItemRegistry helpers, covering
    # all 13 regular expressions with the guest's actual argument layout.
    symbols = '_$s10PebbleCore16registerAllItemsyyF'
    for name, category, seconds, compost in [
        ('stone', 'natural', 0, 0), ('oak_log', 'natural', 300, 0),
        ('blue_carpet', 'colored', 0, 0), ('hopper', 'redstone', 0, 0),
        ('torch', 'functional', 0, 0), ('bricks', 'building', 0, 0),
        ('grass', 'natural', 0, 0.3), ('hay_block', 'building', 0, 0.85),
        ('bamboo_slab', 'building', 150, 0), ('pumpkin', 'natural', 0, 0.65),
        ('cake', 'building', 0, 1), ('crimson_planks', 'building', 0, 0),
        ('oak_sapling', 'natural', 100, 0.3), ('ladder', 'functional', 300, 0),
    ]:
        words = abi.string(name)
        check(read(vm.call(symbols + '16categoryForBlockL_yS2SF', *words)) == category,
              'category ' + name)
        check(vm.call(symbols + '16burnTimeForBlockL_ySiSSF', *words) == seconds,
              'burnTime ' + name)
        vm.call(symbols + '15compostForBlockL_ySdSSF', *words)
        check(vm.kit._doubles(1)[0] == compost, 'compost ' + name)
    print('PASS stock ItemRegistry category, burn time and compost on 14 names,',
          vm.events[RANGE_OF], 'range searches')


def biomes(vm):
    """Run the actual prerequisite and registration routines, without LC_MAIN."""
    abi = vm.abi
    symbols = vm.image.symbols
    vm.call('_$s10PebbleCore17registerAllBlocksyyF')
    blocks = abi.get(symbols['_$s10PebbleCore9blockDefsSayAA8BlockDefCGvp'])
    check(abi.get(blocks + 16) == 879, 'expected 879 stock blocks')
    print('PASS stock registerAllBlocks, 879 blocks')
    vm.call('_$s10PebbleCore17registerAllBiomesyyF')
    storage = abi.get(symbols['_$s10PebbleCore6BIOMESSayAA8BiomeDefCSgGvp'])
    count = abi.get(storage + 16)
    check(count == 63, 'unexpected stock biome count ' + str(count))
    def field(label):
        return abi.get(symbols['_$s10PebbleCore8BiomeDefC' + label + 'vpWvd'])
    def string(addr):
        return abi.swift_string(abi.get(addr), abi.get(addr + 8))
    name_offset = field('4nameSS')
    display_offset = field('11displayNameSS')
    features_offset = field('8featuresSaySSG')
    names = set()
    trees = set()
    for i in range(count):
        obj = abi.get(storage + 32 + 8*i)
        check(obj != 0, 'uninitialized biome ' + str(i))
        name = string(obj + name_offset)
        check(name and name not in names, 'invalid biome ' + name)
        names.add(name)
        expected = ' '.join(word.capitalize() for word in name.split('_'))
        check(string(obj + display_offset) == expected, 'biome display name ' + name)
        array = abi.get(obj + features_offset)
        n = abi.get(array + 16)
        check(n < 512, 'invalid feature count')
        for j in range(n):
            feature = string(array + 32 + 16*j)
            if feature.startswith('trees:'):
                trees.add(feature)
    check({'ocean', 'plains', 'end_barrens'} <= names, 'missing stock biomes')
    check({'trees:oak_sparse:0:0.05', 'trees:spruce:0:0.08', 'trees:oak_birch:10:0.1'} <= trees,
          'tree feature interpolation')
    print('PASS stock registerAllBiomes,', len(names), 'display names,', len(trees), 'tree features')


def test(guest, include_biomes=False):
    path = executable(guest)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    vm = Darwin(guest, diagnostic=True)
    try:
        exercise(vm)
        if include_biomes:
            biomes(vm)
    finally:
        vm.close()
    check(hashlib.sha256(path.read_bytes()).hexdigest() == sha, 'original executable changed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('guest', nargs='?', type=Path, default=BASE/'input/actions-48993928041/Pebble.app')
    parser.add_argument('--biomes', action='store_true', help='also run stock block and biome registration')
    options = parser.parse_args()
    test(options.guest, options.biomes)
