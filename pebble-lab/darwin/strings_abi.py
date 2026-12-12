"""Swift 5 String, Character and Substring calls made by Pebble's guest code.

ARM64 passes String in two registers and Substring in four (start, end, base).
Index offsets refer to bytes of the original UTF-8 storage, including for a
substring. Split, map, separator predicates and formatting run in the guest.
"""
import bisect
import ctypes as ct
import hashlib
import math
import re
import struct
import unicodedata
from functools import lru_cache
from pathlib import Path

from unicorn.arm64_const import UC_ARM64_REG_X0 as X, UC_ARM64_REG_X20 as SELF, UC_ARM64_REG_SP
from image import require

RANGE_OF = ('$sSy10FoundationE5range2of7optionsAB6localeSnySS5IndexVGSgqd___'
            'So22NSStringCompareOptionsVAiA6LocaleVSgtSyRd__lF')
NS_RANGE = '$sSo8_NSRangeV10FoundationE_2inABx_q_tcSXRzSyR_SS5IndexV5BoundRtzr0_lufC'
PARTIAL_FROM = 's16PartialRangeFromVySS5IndexVG'

# Only the 13 patterns in ItemRegistry.swift and the GameCore seed check
# are eligible for host regex execution. Match literal bytes by digest to
# avoid reading source files or embedding a second copy of the registry.
_PATTERNS = frozenset({
    '8562bd4fc1a20a05e71623d425bbd3f4a84816a76a2a123a9cf2d8d3cfaa7fce',  # ItemRegistry:54 wool|carpet|con
    '83f9bedb528db517bd04fd1d864182982c6fc830ad2469a835d182a009a369d1',  # ItemRegistry:55 sapling|leaves|
    'e73057d87411d667725601138d31214d281ccc9052a2c866f9090cd2f4a41f7b',  # ItemRegistry:56 piston|observer
    'ae21cf2d5957c57f86cce79e2cc49cd11cb039b3ca8a7007e7b01e498fce9759',  # ItemRegistry:57 table|furnace|s
    '3cc61ef059579735cd036829327fa074d6eb82ba3a10100164f1c636b82b2a49',  # ItemRegistry:61 planks|log$|_wo
    '2816bd33608ace1db84450fbd94e2d087f2a5883a64cd461f390a5c671f0cc8a',  # ItemRegistry:61 crimson|warped
    'ebd284b986fb3af7992d2b5a3a84e6ba9cc636a2f45bc3d612f628958ab5b29a',  # ItemRegistry:62 sapling
    '827eabc28a24f8bbc721398a32a987b833bddf4557f6d0f46cc1e59f3fa5c613',  # ItemRegistry:65 ^(oak|spruce|bi
    '5643f1a80ea9af2d5f8478baf8ba292893c1b020ecabfbb43faa60c4c8b82f2e',  # ItemRegistry:66 slab
    '42f0bf1d30f5f7e0b8e26e8a8a765dfec71fe383c6b6443181fc372d0f558a50',  # ItemRegistry:70 ladder|bowl
    'abd07cbc1d238155cf71adf5f11b14a684be133ad444cb10b2aae35ca32dc269',  # ItemRegistry:74 leaves|sapling|
    '560f1b59788d5ee0610d447d78d3184d8f803e9fdd6ecef2404f96ddad24d77c',  # ItemRegistry:75 pumpkin$|melon$
    'd60474bc6e587bc997a88c5e728224e6f7372622c58b12102ec0527ebd849f08',  # ItemRegistry:76 hay_block|mushr
    '02d5763bf562153e87e9f759fb792fea24b21805107c4615d748a924a4f739ee',  # GameCore:419 ^-?\d+$
})


@lru_cache(maxsize=16)
def _pattern(pattern):
    if hashlib.sha256(pattern.encode()).hexdigest() not in _PATTERNS:
        raise NotImplementedError('regular expression outside the stock Pebble set')
    return re.compile(pattern)


def _index(raw):
    if raw & 0xc000 or raw & 12 == 8:
        raise NotImplementedError('transcoded or foreign String.Index')
    return raw >> 16


def _encoded(pos):
    return (pos << 16) | (7 if pos else 15)


def _signed(value):
    return value - (1 << 64) if value >= (1 << 63) else value


@lru_cache(maxsize=128)
def _graphemes(s):
    """Byte positions of extended grapheme cluster boundaries."""
    if s.isascii() and '\r\n' not in s:
        return range(len(s) + 1)
    if len(s) > 65536:
        raise NotImplementedError('large Unicode grapheme table')
    try:
        import regex
    except ImportError as exc:
        raise NotImplementedError('Unicode graphemes require the regex package') from exc
    pos = [0]
    for match in regex.finditer(r'\X', s):
        pos.append(pos[-1] + len(match[0].encode('utf-8')))
    return tuple(pos)


def _position(bounds, pos):
    i = bisect.bisect_left(bounds, pos)
    require(i < len(bounds) and bounds[i] == pos, 'Swift index not at a character boundary')
    return i


class StringABI:
    functions = frozenset("""
        $sSSySJSS5IndexVcig $sSsySJSS5IndexVcig
        $sSS5index5afterSS5IndexVAD_tF $sSs5index5afterSS5IndexVAD_tF
        $sSS5index6beforeSS5IndexVAD_tF
        $sSS5index_8offsetBy07limitedC0SS5IndexVSgAE_SiAEtF
        $sSs5index_8offsetBy07limitedC0SS5IndexVSgAE_SiAEtF
        $sSS5index_8offsetBySS5IndexVAD_SitF
        $sSSySsSnySS5IndexVGcig $sSsySsSnySS5IndexVGcig
        $sSS14_fromSubstringySSSshFZ $sSSySSSshcfC
        $sSs10uppercasedSSyF $sSS10lowercasedSSyF $sSS5countSivg
        $sSS6append10contentsOfyx_tSTRzSJ7ElementRtzlF
        $sSS6appendyySSF $sSS6appendyySJF
        $sSS9hasPrefixySbSSF $sSS9hasSuffixySbSSF
        $sSS9repeating5countS2S_SitcfC
        $sSKsSS7ElementRtzrlE6joined9separatorS2S_tF
        $ss11_StringGutsV4growyySiF
        $ss11_StringGutsV8copyUTF84intoSiSgSrys5UInt8VG_tF
        $ss21_findStringSwitchCase5cases6stringSiSays06StaticB0VG_SStF
        $ss22_stringCompareInternal____9expectingSbs11_StringGutsV_SnySiGAdEs01_E16ComparisonResultOtF
        $ss23CustomStringConvertibleP11descriptionSSvgTj
        $ss26DefaultStringInterpolationV13appendLiteralyySSF
        $sSJ5write2toyxz_ts16TextOutputStreamRzlF
        $sSd5write2toyxz_ts16TextOutputStreamRzlF
        $sSJ4hash4intoys6HasherVz_tF
        $sSS_5radix9uppercaseSSx_SiSbtcSzRzlufC
        $sSSySSxcs25LosslessStringConvertibleRzSTRzSJ7ElementSTRtzlufC
        $sSS6insert10contentsOf2atyx_SS5IndexVtSlRzSJ7ElementRtzlF
        $sSS6remove2atSJSS5IndexV_tF
        $sSS14removeSubrangeyySnySS5IndexVGF
        $sSS8IteratorV4nextSJSgyF $sSJ8isNumberSbvg
        $sSS7cStringSSSPys4Int8VG_tcfC $sSS7cStringSSSPys5UInt8VG_tcfC
        $sSS18_uncheckedFromUTF8ySSSRys5UInt8VGFZ
    """.split()) | {RANGE_OF, NS_RANGE}

    def __init__(self, abi):
        self.abi = abi
        self.vm = abi.vm
        abi.layout.setdefault('Ss', (32, 32, 0x30007, 4096))
        abi.layout.setdefault('SJ', abi.layout['SS'])
        abi.layout.setdefault('SS5IndexV', (8, 8, 7, 0))
        abi.layout.setdefault(PARTIAL_FROM, (8, 8, 7, 0))
        abi.layout.setdefault('s15__StringStorageC', (8, 8, 0x10007, 2045))
        abi.layout.setdefault('s12StaticStringV', (17, 24, 7, 0))
        abi.layout.setdefault('s26DefaultStringInterpolationV', abi.layout['SS'])

    def _read(self, args, sub):
        if sub:
            start, end, lo, hi = args[:4]
            s = self.abi.swift_string(lo, hi)
            data = s.encode()
            first, last = _index(start), _index(end)
            require(first <= last <= len(data), 'invalid Swift substring bounds')
            return data[first:last].decode(), first, lo, hi
        lo, hi = args[:2]
        return self.abi.swift_string(lo, hi), 0, lo, hi

    def _result(self, value):
        return self.abi.pair(*self.abi.string(value))

    def _replace(self, addr, value):
        hi = self.abi.get(addr + 8)
        require(len(value.encode()) <= 1 << 20, 'oversize Swift String')
        # Replace the old value with immutable storage. Explicit guest ARC
        # still owns the argument, whereas this routine consumes the old self.
        self.abi.put(addr, 'QQ', *self.abi.string(value))
        if not hi >> 63:
            self.abi.ref(hi, -1)
        return 0

    def _contents(self, addr, meta):
        ty = self.abi.types.get(meta)
        if ty not in ('Ss', 'SS'):
            raise NotImplementedError('String contents of ' + str(ty))
        fmt = '<4Q' if ty == 'Ss' else '<2Q'
        words = struct.unpack(fmt, self.abi.uc.mem_read(addr, struct.calcsize(fmt)))
        return self._read(words, ty == 'Ss')[0]

    def _append(self, addr, text):
        lo, hi = self.abi.get(addr), self.abi.get(addr + 8)
        return self._replace(addr, self.abi.swift_string(lo, hi) + text)

    def _edit(self, name, addr, args):
        abi = self.abi
        text = abi.swift_string(abi.get(addr), abi.get(addr + 8))
        bounds = _graphemes(text)
        raw = text.encode()
        if 'insert' in name:
            at = _index(args[1])
            _position(bounds, at)
            other = self._contents(args[0], args[2])
            return self._replace(addr, raw[:at].decode() + other + raw[at:].decode())
        at = _index(args[0])
        i = _position(bounds, at)
        if 'Subrange' in name:
            end = _index(args[1])
            require(_position(bounds, end) >= i, 'reversed removeSubrange')
        else:
            require(i + 1 < len(bounds), 'remove at endIndex')
            end = bounds[i+1]
        self._replace(addr, (raw[:at] + raw[end:]).decode())
        return 0 if 'Subrange' in name else self._result(raw[at:end].decode())

    def _number(self, addr, meta, radix=10, upper=False):
        ty = self.abi.types.get(meta)
        fmt = {'Si': 'q', 'Su': 'Q', 's5Int32V': 'i', 's6UInt32V': 'I',
               's5Int16V': 'h', 's6UInt16V': 'H', 's4Int8V': 'b', 's5UInt8V': 'B',
               's5Int64V': 'q', 's6UInt64V': 'Q'}.get(ty)
        if fmt is None:
            raise NotImplementedError('integer String conversion ' + str(ty))
        require(2 <= radix <= 36, 'invalid integer radix')
        value = self.abi.get(addr, fmt)
        n = abs(value)
        digits = '0123456789abcdefghijklmnopqrstuvwxyz'
        result = ''
        while n:
            n, digit = divmod(n, radix)
            result = digits[digit] + result
        result = ('-' if value < 0 else '') + (result or '0')
        return self._result(result.upper() if upper else result)

    def _double_text(self, value):
        """Use Swift's scalar formatting routine with a host-owned buffer."""
        if math.isnan(value):
            return 'nan'
        abi = self.abi
        if abi.lib is None:
            abi.lib = ct.CDLL(str(Path(__file__).resolve().parents[1]/'build/swiftCore.dll'))
        fn = abi.lib.swift_float64ToString
        fn.argtypes = [ct.POINTER(ct.c_char), ct.c_size_t, ct.c_double, ct.c_bool]
        fn.restype = ct.c_ssize_t
        buf = ct.create_string_buffer(32)
        n = fn(buf, len(buf), value, False)
        require(0 < n <= len(buf), 'invalid Double representation')
        return buf.raw[:n].decode('ascii')

    def _switch(self, storage, lo, hi):
        abi = self.abi
        count = abi.get(storage + 16)
        require(count <= 65536 and count <= abi.get(storage + 24) >> 1, 'invalid StaticString array')
        needle = unicodedata.normalize('NFC', abi.swift_string(lo, hi))
        for i in range(count):
            pos = storage + 32 + 24*i
            ptr, size, flags = struct.unpack('<QQB', abi.uc.mem_read(pos, 17))
            if flags & 1:
                text = chr(ptr)
            else:
                require(size <= 1 << 20, 'oversize Swift StaticString')
                text = bytes(abi.uc.mem_read(ptr, size)).decode() if size else ''
            if unicodedata.normalize('NFC', text) == needle:
                return i
        return -1

    def _range(self, addr, pattern, options, start, end, nil_range, locale, receiver_ty, pattern_ty):
        """StringProtocol.range(of:options:range:locale:) -> Range<Index>?"""
        abi = self.abi
        if not locale or abi.get(locale):
            raise NotImplementedError('range(of:) requires nil Locale')
        if abi.types.get(receiver_ty) != 'SS' or abi.types.get(pattern_ty) != 'SS':
            raise NotImplementedError('range(of:) requires two Strings')
        query = abi.swift_string(abi.get(pattern), abi.get(pattern+8))
        text = abi.swift_string(abi.get(addr), abi.get(addr+8))
        raw = text.encode()
        lo, hi = (0, len(raw)) if nil_range & 1 else (_index(start), _index(end))
        require(lo <= hi <= len(raw), 'invalid String search range')
        haystack = raw[lo:hi].decode()
        if options == 1024:
            hit = _pattern(query).search(haystack)
            left, right = hit.span() if hit else (-1, -1)
        elif options == 0:
            # The stock resource-pack lookups use simple literal delimiters.
            if not all(unicodedata.is_normalized('NFC', s) for s in [query, haystack]):
                raise NotImplementedError('non-NFC literal range search')
            left = haystack.find(query) if query else -1
            right = left + len(query)
        else:
            raise NotImplementedError('unsupported NSStringCompareOptions ' + str(options))
        abi.uc.reg_write(X+2, int(left < 0))
        if left < 0:
            return abi.pair(0, 0)
        first = lo + len(haystack[:left].encode())
        last = first + len(haystack[left:right].encode())
        return abi.pair(_encoded(first), _encoded(last))

    def _grow(self, addr, n):
        abi = self.abi
        lo, hi = abi.get(addr), abi.get(addr + 8)
        raw = abi.swift_string(lo, hi).encode()
        capacity = max(n, len(raw))
        require(capacity <= 1 << 20, 'oversize UTF-8 buffer')
        # Native, unique storage has a two-word heap header, two storage
        # fields and the UTF-8 tail. Raw capacity includes the terminating NUL.
        storage = abi.allocate(abi.meta('s15__StringStorageC'), 32 + capacity + 1, 15)
        flags = ((0xd if raw.isascii() else 1) << 60) | len(raw)
        abi.put(storage + 16, 'QQ', capacity + 1, flags)
        abi.uc.mem_write(storage + 32, raw + b'\0')
        abi.put(addr, 'QQ', flags, storage)
        if not hi >> 63:
            abi.ref(hi, -1)
        return 0

    def _join(self, addr, lo, hi, meta):
        abi = self.abi
        ty = abi.types.get(meta)
        if ty != 'SaySSG':
            raise NotImplementedError('joined(separator:) expects [String], got ' + str(ty))
        sep = abi.swift_string(lo, hi)
        storage = abi.get(addr)
        count = abi.get(storage + 16)
        require(count <= 65536 and count <= abi.get(storage + 24) >> 1, 'invalid String array')
        size = max(0, count - 1) * len(sep.encode())
        pieces = []
        for i in range(count):
            word = storage + 32 + 16*i
            piece = abi.swift_string(abi.get(word), abi.get(word+8))
            size += len(piece.encode())
            require(size <= 1 << 20, 'oversize joined string')
            pieces.append(piece)
        return self._result(sep.join(pieces))

    def call(self, name, *args):
        if name not in self.functions:
            raise NotImplementedError(name)
        abi = self.abi
        sub = name.startswith('$sSs')
        this = abi.uc.reg_read(SELF)
        if name == RANGE_OF:
            return self._range(this, *args)
        if name == NS_RANGE:
            lower, addr, bound, ty = args[:4]
            if abi.types.get(bound) != PARTIAL_FROM or abi.types.get(ty) != 'SS':
                raise NotImplementedError('NSRange requires PartialRangeFrom<String.Index> in String')
            start = _index(abi.get(lower))
            text = abi.swift_string(abi.get(addr), abi.get(addr + 8))
            data = text.encode()
            require(start <= len(data), 'NSRange start beyond end')
            offset = len(data[:start].decode().encode('utf-16le'))//2
            return abi.pair(offset, len(text.encode('utf-16le'))//2 - offset)
        if 'Iterator' in name:
            lo, hi, pos, end = struct.unpack('<4Q', abi.uc.mem_read(this, 32))
            if pos == end:
                return abi.pair(0, 0)
            s = abi.swift_string(lo, hi)
            data = s.encode()
            require(pos < end <= len(data), 'invalid String.Iterator bounds')
            bounds = _graphemes(s)
            after = bounds[_position(bounds, pos) + 1]
            require(after <= end, 'partial character in String.Iterator')
            abi.put(this + 16, 'Q', after)
            return self._result(data[pos:after].decode())
        a = args[0]
        if 'joined9separator' in name:
            return self._join(this, *args[:3])
        if '4grow' in name:
            return self._grow(this, a)
        if 'descriptionSSvg' in name:
            return self._number(this, a)
        if 'radix' in name:
            return self._number(a, args[3], args[1], args[2] & 1)
        if 'copyUTF8' in name:
            data = abi.swift_string(*args[2:4]).encode()
            if len(data) > args[1]:
                return abi.pair(0, 1)
            if data:
                abi.uc.mem_write(a, data)
            return abi.pair(len(data), 0)
        if 'findStringSwitchCase' in name:
            return self._switch(*args[:3])
        if 'stringCompareInternal' in name:
            def part(lo, hi, start, end):
                raw = abi.swift_string(lo, hi).encode()
                require(start <= end <= len(raw), 'invalid String comparison bounds')
                return unicodedata.normalize('NFC', raw[start:end].decode())
            x, y = part(*args[:4]), part(*args[4:8])
            # First eight arguments use x0...x7. The comparison enum is on the stack.
            op = abi.get(abi.uc.reg_read(UC_ARM64_REG_SP), 'B')
            require(op < 2, 'unknown string comparison')
            return int(x == y if op == 0 else x < y)
        if 'LosslessStringConvertible' in name:
            return self._result(self._contents(a, args[1]))
        if 'appendLiteral' in name:
            return self._append(this, abi.swift_string(a, args[1]))
        if 'SJ5write' in name:
            if abi.types.get(args[3]) != 's26DefaultStringInterpolationV':
                raise NotImplementedError('Character.write(to:) requires DefaultStringInterpolation')
            return self._append(a, abi.swift_string(*args[1:3]))
        if 'Sd5write' in name:
            if abi.types.get(args[1]) != 's26DefaultStringInterpolationV':
                raise NotImplementedError('Double.write(to:) requires DefaultStringInterpolation')
            return self._append(a, self._double_text(self.vm.kit._doubles(1)[0]))
        if 'SJ4hash' in name:
            return abi.call('$sSS4hash4intoys6HasherVz_tF', *args)
        if 'remove' in name or 'insert' in name:
            return self._edit(name, this, args)
        if '5index' in name or 'ySJSS5Index' in name:
            limited = 'limited' in name
            n = 3 if limited else 2 if 'offsetBy' in name else 1
            s, base, _, _ = self._read(args[n:], sub)
            bounds = _graphemes(s)
            i = _position(bounds, _index(a) - base)
            if 'ySJSS5Index' in name:
                require(i + 1 < len(bounds), 'String subscript past end')
                return self._result(s.encode()[bounds[i]:bounds[i+1]].decode())
            delta = _signed(args[1]) if n > 1 else (-1 if 'before' in name else 1)
            j = i + delta
            if limited:
                limit = _position(bounds, _index(args[2]) - base)
                if i <= limit < j or j < limit <= i:
                    return abi.pair(0, 1)
            require(0 <= j < len(bounds), 'String index out of bounds')
            raw = _encoded(base + bounds[j])
            return abi.pair(raw, 0) if limited else raw
        if 'ySsSnySS5Index' in name:
            s, base, lo, hi = self._read(args[2:], sub)
            start, end = _index(a), _index(args[1])
            require(base <= start <= end <= base + len(s.encode()), 'invalid subscript range')
            s.encode()[start-base:end-base].decode()
            if not hi >> 63:
                abi.ref(hi, 1)
            abi.uc.reg_write(X+2, lo)
            abi.uc.reg_write(X+3, hi)
            return abi.pair(a, args[1])
        if 'uppercased' in name or 'SSSsh' in name:
            text = self._read(args, True)[0]
            return self._result(text.upper() if 'uppercased' in name else text)
        if '6append' in name:
            if 'contentsOf' in name:
                text = self._contents(a, args[1])
            else:
                text = abi.swift_string(a, args[1])
            return self._append(this, text)
        if 'cString' in name:
            return self._result(self.vm.text(a))
        if '_uncheckedFromUTF8' in name:
            n = args[1]
            require(n <= 1 << 20, 'oversize UnsafeBufferPointer')
            return self._result(bytes(abi.uc.mem_read(a, n)).decode() if n else '')
        s = abi.swift_string(a, args[1])
        if 'lowercased' in name:
            return self._result(s.lower())
        if '5count' in name:
            return len(_graphemes(s)) - 1
        if 'isNumber' in name:
            return int(s[0].isnumeric())
        if 'repeating' in name:
            n = args[2]
            require(n <= 1 << 20 and n * len(s.encode()) <= 1 << 20, 'String(repeating:count:)')
            return self._result(s * n)
        if 'hasPrefix' in name or 'hasSuffix' in name:
            prefix = unicodedata.normalize('NFC', s)
            subject = unicodedata.normalize('NFC', abi.swift_string(*args[2:4]))
            if 'hasPrefix' in name:
                return int(subject.startswith(prefix) and len(prefix.encode()) in _graphemes(subject))
            size = len(subject.encode()) - len(prefix.encode())
            return int(subject.endswith(prefix) and size in _graphemes(subject))
        raise NotImplementedError(name)
