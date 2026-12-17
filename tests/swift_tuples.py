"""Exercise tuple layouts in ARM64 memory with independent witness and array checks."""
from types import SimpleNamespace
import struct
import unittest

from guest_compares import Guest, LEFT, RIGHT
from swift_abi import SwiftABI
from swift_tuple import split_fields


class TupleTests(unittest.TestCase):
    def setUp(self):
        vm = self.vm = Guest(False, timed=True)
        vm.image = SimpleNamespace(symbols={})
        vm.swift = {}
        vm.cursor = 0x60000
        vm.uc.mem_map(vm.cursor, 65536, 3)

        def alloc(length, align=16):
            result = (vm.cursor+align-1) & -align
            vm.cursor = result + length
            return result

        def store(data):
            p = alloc(len(data))
            vm.uc.mem_write(p, data)
            return p

        vm.alloc, vm.bytes = alloc, store
        self.abi = vm.abi = SwiftABI(vm)
        vm.abi.symbols = {'_lab_vwt_'+key: 0x8000+8*i for i, key in enumerate(vm.abi.vwt_entries)}

    def info(self, name):
        abi = self.abi
        meta = abi.meta(name)
        self.assertEqual(meta, abi.meta(name))
        self.assertEqual(abi.get(meta), 0x301)
        count, pointer = (abi.get(meta+i) for i in (8, 16))
        labels = bytes(self.vm.uc.mem_read(pointer, 128)).split(b'\0')[0] if pointer else None
        elements = [(abi.types[abi.get(meta+24+i*16)], abi.get(meta+32+i*16)) for i in range(count)]
        witness = struct.unpack('<QQII', self.vm.uc.mem_read(abi.get(meta-8)+64, 24))
        self.assertEqual(witness, abi.layout[name])
        return witness, labels, elements

    def test_symbolic_field_and_labeled_integer(self):
        # Simulate a real fixed-size struct descriptor referenced in a typeref.
        abi = self.abi
        field = '4Demo5PointV'
        desc, witness, meta = LEFT+256, LEFT+384, LEFT+640
        abi.local_descriptors[desc] = field
        self.vm.image.symbols.update({'_$s'+field+'WV': witness, '_$s'+field+'N': meta})
        abi.put(witness+64, 'QQII', 24, 24, 7, 0)
        abi.put(meta-8, '3Q', witness, 0x200, desc)
        raw = b'\1'+struct.pack('<i', desc-LEFT-1)+b'3pos_Si1dt'
        self.vm.uc.mem_write(LEFT, raw)
        name = abi.decode_type(LEFT, len(raw))
        self.assertEqual(name, field+'3pos_Si1dt')
        self.assertEqual(self.info(name), ((32, 32, 0x20007, 0), b'pos d ', [(field, 0), ('Si', 24)]))
        self.assertEqual(abi.get(abi.meta(name)+24), meta)
        with self.assertRaisesRegex(NotImplementedError, 'out-of-line'):
            abi.value_op('buffer_copy', RIGHT, LEFT, abi.meta(name), 0)

    def test_padding_partial_labels_and_wide_alignment(self):
        self.assertEqual(self.info('s5UInt8V_Si1ns6UInt16Vt'),
                         ((18, 24, 7, 0), b' n  ', [('s5UInt8V', 0), ('Si', 8), ('s6UInt16V', 16)]))
        self.assertEqual(self.info('s5SIMD4VySfG_Sbt'),
                         ((17, 32, 0x2000F, 254), None, [('s5SIMD4VySfG', 0), ('Sb', 16)]))
        self.assertEqual(self.info('Si_Sdt'), ((16, 16, 7, 0), None, [('Si', 0), ('Sd', 8)]))
        # Cross the original metadata allocation boundary.
        self.assertEqual(self.info('Si_'+'Si'*15+'t')[2], [('Si', i*8) for i in range(16)])

    def test_retained_fields_and_array_stride(self):
        abi = self.abi
        name = 's5UInt8V2id_SS4textSbt'
        self.assertEqual(self.info(name),
                         ((25, 32, 0x30007, 4096), b'id text  ', [('s5UInt8V', 0), ('SS', 8), ('Sb', 24)]))
        self.assertEqual(abi.ref_offsets[name], (16,))
        meta, a, b = abi.meta(name), 0x82000, 0x84000
        self.vm.swift = {a: 1, b: 1}
        abi.put(LEFT, 'B7xQQB7xB7xQQB7x', 1, 2, a, 1, 3, 4, b, 0)
        abi.call('swift_arrayInitWithCopy', RIGHT, LEFT, 2, meta, 0, 0, 0, 0)
        self.assertEqual(self.vm.uc.mem_read(LEFT, 64), self.vm.uc.mem_read(RIGHT, 64))
        self.assertEqual(self.vm.swift, {a: 2, b: 2})
        abi.call('swift_arrayDestroy', RIGHT, 2, meta, 0, 0, 0, 0, 0)
        self.assertEqual(self.vm.swift, {a: 1, b: 1})
        abi.value_op('copy', RIGHT, LEFT, meta, 0)
        abi.value_op('assign_copy', RIGHT, LEFT+32, meta, 0)
        self.assertEqual(self.vm.swift, {a: 1, b: 2})
        abi.value_op('destroy', RIGHT, meta, 0, 0)
        self.assertEqual(self.vm.swift, {a: 1, b: 1})

    def test_nested_and_collection_fields(self):
        abi = self.abi
        inner = 'Si1x_SS1yt'
        abi.meta(inner)
        self.assertEqual(self.info(inner+'4pair_Si1zt')[2], [(inner, 0), ('Si', 24)])
        self.assertEqual(abi.active_offsets(inner+'4pair_Si1zt', LEFT), (16,))
        self.assertEqual(self.info('Si_SaySiGt')[2], [('Si', 0), ('SaySiG', 8)])
        self.assertEqual(abi.active_offsets('Si_SaySiGt', LEFT), (8,))

    def test_unrecognized_or_ambiguous_fields(self):
        abi = self.abi
        abi.layout.update(Unknown=(16, 16, 0x10007, 0), Incomplete=(4, 4, 0x400003, 0),
                          MoveOnly=(4, 4, 0x800003, 0))
        for name in ('Si_Si2xt', 'Si0_Sit', 'Si1?_Sit', 'Si1x_t', 'Si_Unknown1xt',
                     'MoveOnly_Sit', 'Incomplete_Sit', 'Si_'+'Si'*16+'t'):
            with self.assertRaises(NotImplementedError):
                abi.meta(name)
            self.assertNotIn(name, abi.metas)
        self.assertIsNone(split_fields('A_BCt', ('A', 'B', 'BC', 'C')))


if __name__ == '__main__':
    unittest.main()
