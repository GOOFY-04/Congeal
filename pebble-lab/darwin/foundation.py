"""Foundation value types and Pebble's SaveDB imports for an ARM64 guest.

The guest sees a per-VM filesystem and an in-memory SQLite database. The only
host files exposed are fixed read-only resources in the supplied application.
"""
import os
from pathlib import Path
import posixpath
import plistlib
import re
import sqlite3
import stat
import struct
import time

from image import require
from world_codec import WorldCodec
from unicorn.arm64_const import (UC_ARM64_REG_D0 as D0, UC_ARM64_REG_X1 as X1,
    UC_ARM64_REG_X8 as RESULT, UC_ARM64_REG_X20 as SELF, UC_ARM64_REG_X21 as ERROR)

URL = '10Foundation3URLV'
DATE = '10Foundation4DateV'
QOS = '8Dispatch0A3QoSV'
TIME = '8Dispatch0A4TimeV'
FLAGS = '8Dispatch0A13WorkItemFlagsV'
QUEUE = 'So17OS_dispatch_queueC8DispatchE'
ATTR = QUEUE + '10AttributesV'
FREQ = QUEUE + '20AutoreleaseFrequencyO'
ENCODING = 'SS10FoundationE8EncodingV'
CHARSET = '10Foundation12CharacterSetV'
LAYOUT = {
    '10Foundation25NSFastEnumerationIteratorV':(8,8,0x10007,2045),
    URL: (8, 8, 0x10007, 2045), DATE: (8, 8, 7, 0),
    QOS: (16, 16, 7, 250), TIME: (8, 8, 7, 0), FLAGS: (8, 8, 7, 0),
    ATTR: (8, 8, 7, 0), FREQ: (1, 1, 0x200000, 253),
    ENCODING: (8, 8, 7, 0), CHARSET: (8, 8, 7, 0),
}
META = {'$s' + k + 'Ma': k for k in LAYOUT}
QOS_VALUES = {
    '$s' + QOS + '11unspecifiedACvgZ': 0,
    '$s' + QOS + '13userInitiatedACvgZ': 0x19,
    '$s' + QOS + '7utilityACvgZ': 0x11,
}
APPEND = '$s' + URL + '22appendingPathComponentyACSSF'
APPEND_DIR = '$s' + URL + '22appendingPathComponent_11isDirectoryACSS_SbtF'
PATH = '$s' + URL + '4pathSSvg'
FILE_URL = '$s' + URL + '15fileURLWithPathACSSh_tcfC'
PARENT = '$s' + URL + '25deletingLastPathComponentACyF'
EXTENSION = '$s' + URL + '13pathExtensionSSvg'
LAST = '$s' + URL + '17lastPathComponentSSvg'
STEM = '$s' + URL + '21deletingPathExtensionACyF'
ARGUMENTS = '$ss11CommandLineO9argumentsSaySSGvgZ'
NS_NOT_FOUND = '$s10Foundation10NSNotFoundSivg'
BRIDGE_URL = '$s' + URL + '19_bridgeToObjectiveCSo5NSURLCyF'
ARRAY = '$sSa10FoundationE36_unconditionallyBridgeFromObjectiveCySayxGSo7NSArrayCSgFZ'
UTF8 = '$sSS11utf8CStrings15ContiguousArrayVys4Int8VGvg'
ENC_UTF8 = '$s' + ENCODING + '4utf8ACvgZ'
FORMAT = '$sSS10FoundationE6format_S2Sh_s7CVarArg_pdtcfC'
PRINT = '$ss5print_9separator10terminatoryypd_S2StF'
VARARG = {'Sd': '_$sSds7CVarArgsWP', 'Si': '_$sSis7CVarArgsWP'}
SPEC = re.compile(r'%(?:%|@|0?[1-9]?[dx]|(?:\.[0-9])?f)')
SPACES = '$s' + CHARSET + '11whitespacesACvgZ'
TRIM = '$sSy10FoundationE18trimmingCharacters2inSSAA12CharacterSetV_tF'
CONTAINS = '$sSy10FoundationE8containsySbqd__SyRd__lF'
COMPONENTS = '$sSy10FoundationE10components11separatedBySaySSGqd___tSyRd__lF'
REPLACE = ('$sSy10FoundationE20replacingOccurrences2of4with7options5rangeSSqd___qd_0_'
           'So22NSStringCompareOptionsVSnySS5IndexVGSgtSyRd__SyRd_0_r0_lF')
CONTENTS = '$s10Foundation4DataV10contentsOf7optionsAcA3URLVh_So20NSDataReadingOptionsVtKcfC'
TO_DATA = '$s10Foundation4DataV36_unconditionallyBridgeFromObjectiveCyACSo6NSDataCSgFZ'
TO_NSDATA = '$s10Foundation4DataV19_bridgeToObjectiveCSo6NSDataCyF'
STORAGE = '$s10Foundation13__DataStorageC'
DATA_BYTES = STORAGE + '6_bytesSvSgvg'
DATA_LENGTH = STORAGE + '7_lengthSivg'
DATA_OFFSET = STORAGE + '7_offsetSivg'
DATA_INDEX = '$s10Foundation4DataV15_RepresentationOys5UInt8VSicig'
DATA_SLICE = '$s10Foundation4DataV15_RepresentationOyACSnySiGcig'
DATA_ITER = '10Foundation4DataV8IteratorV'
DATA_COPY = '$s10Foundation4DataV13_copyContents12initializingAC8IteratorV_SitSrys5UInt8VG_tF'
SUBDATA = '$s10Foundation4DataV7subdata2inACSnySiG_tF'
DATA_TEXT = '$sSS10FoundationE4data8encodingSSSgAA4DataVh_SSAAE8EncodingVtcfC'
REPLACE_DATA = '$s10Foundation4DataV15_RepresentationO15replaceSubrange_4with5countySnySiG_SVSgSitF'
APPEND_RAW = '$s10Foundation4DataV15_RepresentationO6append10contentsOfySW_tF'
APPEND_DATA = '$s10Foundation4DataV6appendyyACF'
OPTIONS = '$ss10SetAlgebraPyxqd__ncSTRd__7ElementQyd__ACRtzlufCTj'
CONCURRENT = '$s' + ATTR + '10concurrentAEvgZ'
QUEUE_INIT = ('$s' + QUEUE + '5label3qos10attributes20autoreleaseFrequency6target'
              'ABSS_AC0D3QoSVAbCE10AttributesVAbCE011AutoreleaseI0OABSgtcfC')
MAIN_QUEUE = '$s' + QUEUE + '4mainABvgZ'
NOW = '$s' + TIME + '3nowACyFZ'
AFTER = '$s8Dispatch1poiyAA0A4TimeVAD_SdtF'
DATE_NOW = '$s' + DATE + 'ACycfC'
DATE_INIT = '$s' + DATE + '21timeIntervalSince1970ACSd_tcfC'
DATE_EPOCH = '$s' + DATE + '21timeIntervalSince1970Sdvg'
BRIDGE_DATE = '$s' + DATE + '19_bridgeToObjectiveCSo6NSDateCyF'
EPOCH = 978307200.
SUPPORT = '/Users/guest/Library/Application Support'
ROOT = SUPPORT + '/Pebble'
DB = ROOT + '/pebble.db'
BUNDLE = '/Applications/Pebble.app'
RESOURCES = BUNDLE + '/Contents/Resources'
PROGRAM = BUNDLE + '/Contents/MacOS/Pebble'
PACK = 'Faithful 32x - 1.20.1.zip'
PACK_COPY = ROOT + '/resourcepacks/' + PACK
BUNDLE_FILES = {RESOURCES + '/' + name: name for name in ('logo.png', 'title-bg.png', PACK)}
BUNDLE_DIRS = {'/', '/Applications', BUNDLE, BUNDLE + '/Contents', BUNDLE + '/Contents/MacOS', RESOURCES}
SQL = {'sqlite3_' + op for op in """
    open_v2 close exec errmsg prepare_v2 step finalize bind_int bind_text
    bind_blob bind_double column_blob column_bytes column_text column_int
""".split()}

# Only SaveDB's literal SQL may enter the host SQLite interpreter. The guest
# still supplies the actual schema and queries. All user data uses bindings.
EXEC = {
    'PRAGMA journal_mode=WAL', 'PRAGMA synchronous=NORMAL', 'PRAGMA busy_timeout=5000',
    'BEGIN', 'COMMIT', 'ROLLBACK',
    'CREATE TABLE IF NOT EXISTS worlds( id TEXT PRIMARY KEY, json TEXT NOT NULL, '
    'lastPlayed REAL NOT NULL DEFAULT 0)',
    'CREATE TABLE IF NOT EXISTS chunks( world TEXT NOT NULL, dim INTEGER NOT NULL, '
    'cx INTEGER NOT NULL, cz INTEGER NOT NULL, data BLOB NOT NULL, '
    'PRIMARY KEY(world, dim, cx, cz)) WITHOUT ROWID',
    'CREATE TABLE IF NOT EXISTS player(world TEXT PRIMARY KEY, json TEXT NOT NULL)',
    'CREATE TABLE IF NOT EXISTS advancements(world TEXT PRIMARY KEY, json TEXT NOT NULL)',
}
PREPARE = {
    'SELECT json FROM worlds', 'SELECT json FROM worlds WHERE id=?',
    'SELECT dim, cx, cz FROM chunks WHERE world=?',
    'SELECT data FROM chunks WHERE world=? AND dim=? AND cx=? AND cz=?',
    'SELECT json FROM player WHERE world=?', 'SELECT json FROM advancements WHERE world=?',
    'INSERT OR REPLACE INTO worlds(id, json, lastPlayed) VALUES(?,?,?)',
    'INSERT OR REPLACE INTO chunks(world, dim, cx, cz, data) VALUES(?,?,?,?,?)',
    'INSERT OR REPLACE INTO player(world, json) VALUES(?,?)',
    'INSERT OR REPLACE INTO advancements(world, json) VALUES(?,?)',
    'DELETE FROM worlds WHERE id=?', 'DELETE FROM chunks WHERE world=?',
    'DELETE FROM player WHERE world=?', 'DELETE FROM advancements WHERE world=?',
}


class Foundation:
    functions = SQL | set(META) | set(QOS_VALUES) | WorldCodec.functions | {
        APPEND, APPEND_DIR, BRIDGE_URL, PATH, ARRAY, UTF8, ENC_UTF8, CONTENTS, OPTIONS,
        SPACES, TRIM, CONTAINS, COMPONENTS, REPLACE, FORMAT, PRINT,
        FILE_URL, PARENT, EXTENSION, LAST, STEM, ARGUMENTS, NS_NOT_FOUND,
        TO_DATA, TO_NSDATA, DATA_BYTES, DATA_LENGTH, DATA_OFFSET, DATA_INDEX,
        SUBDATA, DATA_SLICE, DATA_TEXT, DATA_COPY, '$s'+DATA_ITER+'Ma', 'compression_decode_buffer',
        REPLACE_DATA, APPEND_RAW, APPEND_DATA,
        STORAGE+'Ma', STORAGE+'6lengthACSi_tcfc', STORAGE+'5bytes6lengthACSVSg_Sitcfc',
        CONCURRENT, QUEUE_INIT, MAIN_QUEUE, NOW, AFTER, DATE_NOW, DATE_INIT,
        DATE_EPOCH, BRIDGE_DATE,
        '$ss27_bridgeAnythingToObjectiveCyyXlxlF',
        '$sSD10FoundationE19_bridgeToObjectiveCSo12NSDictionaryCyF',
    }

    def __init__(self, vm):
        self.vm = vm
        self.abi = vm.abi
        self.world = WorldCodec(self)
        self.abi.layout.update(LAYOUT)
        self.abi.layout.setdefault('s4Int8V', (1, 1, 0, 0))
        self.data = {'_$s' + FREQ + '7inherityA2EmFWC': vm.bytes(bytes(4))}
        self.data.update(self.world.data)
        # Opaque identities consumed only by _format. Never call through these.
        self.data.update({name: vm.alloc(8) for name in VARARG.values()})
        self.manager = self.main_queue = self.defaults = 0
        self.registered_defaults = {}
        system = getattr(vm, 'extension', None)
        if not getattr(system, 'process_files', False):
            system = None
        self.files = system.files if system else {}
        self.data_ptrs = {}
        self.mutable_data = {}
        self.storage_class=vm.alloc(96)
        self.abi.put(self.storage_class+48,'IH',32,7)
        self.queues = []
        self.dirs = system.dirs if system else {SUPPORT}
        self.db = None
        self.handle = 0
        self.statements = {}
        self.error = 'not an error'

    def _new(self, kind, value, auto=False):
        p = self.vm.objc.alloc_instance(self.vm.objc.cls(kind))
        self.vm.objects[p][1] = value
        return self.vm.autorelease(p) if auto else p

    def _read(self, ptr, fmt='Q'):
        return struct.unpack('<' + fmt, self.vm.uc.mem_read(ptr, struct.calcsize('<' + fmt)))[0]

    def _write(self, ptr, value, fmt='Q'):
        self.vm.uc.mem_write(ptr, struct.pack('<' + fmt, value))

    def _return(self, value, fmt='Q'):
        self._write(self.vm.uc.reg_read(RESULT), value, fmt)
        return 0

    def _double(self):
        return struct.unpack('<d', struct.pack('<Q', self.vm.uc.reg_read(D0)))[0]

    def _string(self, addr):
        return self.abi.swift_string(*struct.unpack('<QQ', self.vm.uc.mem_read(addr, 16)))

    def _return_string(self, text):
        lo, hi = self.abi.string(text)
        self.vm.uc.reg_write(X1, hi)
        return lo

    def _format(self, text, buf):
        # [any CVarArg] has a three-word inline buffer, type and witness.
        count = self._read(buf + 16)
        require(count <= 64 and len(text) <= 4096, 'format limit')
        out, start, i = [], 0, 0
        while True:
            pos = text.find('%', start)
            if pos < 0:
                out.append(text[start:])
                break
            out.append(text[start:pos])
            match = SPEC.match(text, pos)
            if not match:
                return NotImplemented
            start, spec = match.end(), match.group()
            if spec == '%%':
                out.append('%')
                continue
            require(i < count, 'missing format argument')
            ptr = buf + 32 + 40*i
            ty = self.abi.types.get(self._read(ptr + 24))
            if ty in VARARG and self._read(ptr + 32) != self.data[VARARG[ty]]:
                return NotImplemented
            if ty == 'Sd' and spec.endswith('f'):
                out.append(spec % self._read(ptr, 'd'))
            elif ty == 'Si' and spec[-1] in 'dx':
                out.append(spec % self._read(ptr, 'i' if spec[-1] == 'd' else 'I'))
            elif ty == 'SS' and spec == '%@':
                out.append(self._string(ptr))
            else:
                return NotImplemented
            i += 1
        result = self._return_string(''.join(out))
        self.abi.ref(buf, -1)  # variadic arguments are consumed
        return result

    def _print(self, buf, sep, end):
        # [Any] uses 32-byte existential containers with no witness slot.
        count = self._read(buf + 16)
        require(count <= 64, 'print argument limit')
        values = []
        for i in range(count):
            ptr = buf + 32 + 32*i
            ty = self.abi.types.get(self._read(ptr + 24))
            if ty == 'SS':
                values.append(self._string(ptr))
            elif ty in ('Si', 'Sd'):
                values.append(str(self._read(ptr, 'q' if ty == 'Si' else 'd')))
            else:
                return NotImplemented
        data = (sep.join(values) + end).encode()
        require(len(self.vm.stdout) + len(data) <= 1024**2, 'guest stdout limit')
        self.vm.stdout.extend(data)
        return 0

    def _path(self, path):
        system = getattr(self.vm, 'extension', None)
        if getattr(system, 'process_files', False):
            require(len(path) <= 4096 and not any(ch in path for ch in '\0\\:'),
                    'invalid guest path')
            return posixpath.normpath(posixpath.join(system.cwd, path))
        if path in BUNDLE_DIRS or path == PROGRAM:
            return path
        # bundleResourcePath also tries ancestor/packaging/<filename> while
        # looking for a Swift development tree. Never map those probes to disk.
        packaging = any(path.startswith(base.rstrip('/') + '/packaging/') for base in BUNDLE_DIRS)
        require(path == SUPPORT or path == ROOT or path.startswith(ROOT + '/') or
                path.startswith(RESOURCES + '/') or packaging, 'path outside guest namespace')
        require(len(path) <= 4096 and not any(ch in path for ch in '\0\\:') and
                all(part not in ('', '.', '..') for part in path[1:].split('/')),
                'invalid guest path')
        return path

    @staticmethod
    def _writable(system, path):
        return (path.startswith(('/Users/guest/', '/tmp/')) and path not in system.readonly
                and not any(part.lower().endswith('.app') for part in path.split('/')))

    def _mkdir(self, system, path, parents, error):
        """Stage every component before updating the guest-only directory index."""
        pending = []
        current = path
        code = 0
        if current in system.dirs and not parents:
            code = 516
        while current not in system.dirs:
            if (current in system.files or current in system.readonly
                    or (current == DB and self.db is not None)):
                code = 516
                break
            if not self._writable(system, current):
                code = 513
                break
            if pending and not parents:
                code = 4
                break
            pending.append(current)
            current = posixpath.dirname(current)
        if code:
            if error:
                self._write(error, self._new('NSError', dict(domain='NSCocoaErrorDomain',
                                                              path=path, code=code), True))
            return 0
        system.dirs.update(pending)
        return 1

    def _url(self, address):
        return self._path(self.vm.handle(self._read(address), 'NSURL'))

    def _file(self, path):
        system = getattr(self.vm, 'extension', None)
        if getattr(system, 'process_files', False):
            if path in system.files:
                return bytes(system.files[path])
            source = system.readonly.get(path)
            if source is None:
                return None
            require(source.resolve(strict=True) == source and source.is_file(),
                    'guest resource changed')
            size = source.stat().st_size
            require(size <= 64 << 20, 'oversized Foundation data')
            with source.open('rb') as stream:
                data = stream.read(size + 1)
            require(len(data) == size, 'guest resource size changed')
            return data
        if path in self.files:
            return self.files[path]
        filename = BUNDLE_FILES.get(path)
        if not filename:
            return None
        # The filename and intermediate components are host-side constants.
        # Check every path component before resolving or opening the leaf.
        source = Path(self.vm.path)
        if source.parts[-3:] == ('Contents', 'MacOS', 'Pebble'):
            source = source.parents[2]
        if source.suffix != '.app' or '..' in source.parts:
            return None
        source = source.absolute()
        if source.drive.startswith('\\'):
            return None
        file = source / 'Contents' / 'Resources' / filename
        try:
            for entry in (*reversed(file.parents), file):
                info = entry.lstat()
                require(not stat.S_ISLNK(info.st_mode) and not (
                    getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT),
                    'linked application resource')
                if entry != file:
                    require(stat.S_ISDIR(info.st_mode), 'invalid bundle directory')
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'non-regular bundle resource')
            limit = 16 * 1024**2
            require(0 < info.st_size <= limit and file.resolve(strict=True) == file,
                    'invalid bundle resource path or size')
            with file.open('rb') as f:
                opened = os.fstat(f.fileno())
                require(os.path.samestat(info, opened), 'resource changed during open')
                data = f.read(limit + 1)
                require(len(data) == info.st_size, 'resource changed during read')
        except FileNotFoundError:
            return None
        self.files[path] = data
        self.vm.trace.append('Bundle read %s %d bytes' % (filename, len(data)))
        return data

    def _data_ptr(self, ptr):
        if ptr in self.mutable_data:return self.mutable_data[ptr][0]
        data = self.vm.handle(ptr, 'NSData')
        if ptr not in self.data_ptrs:
            self.data_ptrs[ptr] = self.vm.bytes(data) if data else 0
        return self.data_ptrs[ptr]

    def _swift_data(self, ptr):
        if not ptr:
            return self.abi.pair(0, 3 << 62)
        data = self.vm.handle(ptr, 'NSData')
        # Swift Data's small slice has two Int32 indices and a retained
        # storage pointer tagged 01. Its destruction runs in the guest.
        require(len(data) < 2**31, 'oversized Data slice')
        return self.abi.pair(len(data) << 32, self.vm.ref(ptr, 1) | (1 << 62))

    def _slice(self, lo, hi):
        if hi >> 62 == 3 and hi == 3 << 62 and not lo:
            return b'', 0, 0
        if hi >> 62 == 0:
            count = (hi >> 48) & 255
            require(count <= 14, 'invalid inline Data')
            return struct.pack('<QQ', lo, hi)[:count], 0, count
        if hi >> 62 != 1:
            raise NotImplementedError('large Data slice')
        ptr=hi & ((1 << 62)-1)
        if ptr in self.mutable_data:
            start,count=self.mutable_data[ptr]
            data=bytes(self.vm.uc.mem_read(start,count))
        else:data = self.vm.handle(ptr, 'NSData')
        first, last = lo & 0xffffffff, lo >> 32
        require(first <= last <= len(data), 'invalid Data bounds')
        return data, first, last

    def _edit_data(self,name,a,b,c,d):
        # A Swift Data can be a 14-byte inline value or a tagged storage
        # reference. Copy before mutating for overlapping and shared slices.
        vm,abi=self.vm,self.abi
        dest=vm.uc.reg_read(SELF)
        lo,hi=abi.get(dest),abi.get(dest+8)
        raw,start,end=self._slice(lo,hi)
        if name==APPEND_DATA:
            src,first,last=self._slice(a,b)
            new=src[first:last]
            left=right=end
        else:
            if name==REPLACE_DATA:
                left,right,ptr,n=a,b,c,d
                require(start<=left<=right<=end,'invalid Data replacement range')
            else:
                left=right=end
                ptr,n=a,b-a
            require(0<=n<=16<<20 and (ptr or not n),'invalid Data input')
            new=bytes(vm.uc.mem_read(ptr,n)) if n else b''
        size=left-start+len(new)+end-right
        require(start==0 and size<=16<<20,'unsupported mutable Data bounds')
        result=raw[:left]+new+raw[right:end]
        if size<=14:
            vm.uc.mem_write(dest,result.ljust(14,b'\0')+bytes((size,0)))
        else:
            obj=abi.allocate(self.storage_class,32,7)
            self.mutable_data[obj]=(vm.bytes(result),size)
            abi.put(dest,'QQ',size<<32,obj|(1<<62))
        if hi>>62==1:abi.ref(hi&((1<<62)-1),-1)
        return 0

    def _plist_object(self, value, depth=0, budget=None):
        """Bridge a bounded property list to a +1 Foundation object graph."""
        from datetime import datetime, timezone
        if budget is None:
            budget = [16384]
        budget[0] -= 1
        require(depth < 32 and budget[0] >= 0, 'oversized property list')
        if isinstance(value, str):
            return self._new('NSString', value)
        if isinstance(value, (int, float)):
            return self._new('NSNumber', value)
        if isinstance(value, bytes):
            return self._new('NSData', value)
        if isinstance(value, datetime):
            ref = datetime(2001, 1, 1, tzinfo=timezone.utc)
            seconds = ((value if value.tzinfo else value.replace(tzinfo=timezone.utc)) - ref).total_seconds()
            return self._new('NSDate', seconds)
        require(isinstance(value, (dict, list, tuple)), 'unsupported property list value')
        items = []
        try:
            for child in value.values() if isinstance(value, dict) else value:
                items.append(self._plist_object(child, depth+1, budget))
            if isinstance(value, dict):
                require(all(isinstance(k, str) for k in value), 'invalid property list key')
                return self.vm.kit._dictionary(dict(zip(value, items)), False)
            result = self.vm.objc.array_taking_ownership(items)
            items = []
            return result
        finally:
            for item in items:
                self.vm.ref(item, -1)

    def json_object(self,p,depth=0):
        require(depth<24,'nested JSON object')
        kind,value,_=self.vm.objects[p]
        if kind=='NSNull':return None
        if kind in ('NSString','NSDictionary'):return value
        if kind=='NSArray':return [self.json_object(child,depth+1) for child in value]
        raise NotImplementedError('JSON object '+kind)

    def _request(self, obj, op, a, b, c):
        """Model a disconnected Foundation client. No calls to host networking."""
        vm = self.vm
        kind, value, _ = obj
        if kind == 'Class' and value == 'NSURL' and op == 'URLWithString:':
            raw = vm.handle(a, 'NSString')
            if not raw or any(ch in raw for ch in '\0\r\n'):
                return 0
            return self._new('NSURL', raw, True)
        if kind == 'NSURL' and op == 'absoluteString':
            return self._new('NSString', value, True)
        if kind == 'Class' and value in ('NSURLRequest', 'NSMutableURLRequest') and op == 'requestWithURL:':
            url = vm.handle(a, 'NSURL')
            return self._new(value, dict(url=url, method='GET', headers={}, body=None), True)
        if kind == 'NSMutableURLRequest':
            if op == 'setHTTPMethod:':
                value['method'] = vm.handle(a, 'NSString') if a else 'GET'
                return 0
            if op in ('addValue:forHTTPHeaderField:', 'setValue:forHTTPHeaderField:'):
                key = vm.handle(b, 'NSString').lower()
                if a:
                    text = vm.handle(a, 'NSString')
                    if op.startswith('add') and key in value['headers']:
                        text = value['headers'][key] + ',' + text
                    value['headers'][key] = text
                else:
                    value['headers'].pop(key, None)
                return 0
            if op == 'setHTTPBody:':
                if a in self.mutable_data:
                    address, n = self.mutable_data[a]
                    value['body'] = bytes(vm.uc.mem_read(address, n))
                else:
                    value['body'] = vm.handle(a, 'NSData') if a else None
                return 0
        if (kind == 'Class' and value == 'NSURLConnection'
                and op == 'sendSynchronousRequest:returningResponse:error:'):
            require(vm.objects.get(a, [None])[0] in ('NSMutableURLRequest', 'NSURLRequest'),
                    'expected URL request')
            if b:
                self._write(b, 0)
            if c:
                error = dict(domain='NSURLErrorDomain', code=-1009, reason='The Internet connection appears to be offline.')
                self._write(c, self._new('NSError', error, True))
            return 0
        return NotImplemented

    def message(self, p, op, a=0, b=0, c=0, d=0, *rest):
        vm = self.vm
        if p==vm.cls('NSJSONSerialization') and op=='dataWithJSONObject:options:error:':
            import json
            require(b in (0,4),'unsupported JSON serialization options')
            try:
                raw=json.dumps(self.json_object(a),ensure_ascii=False,allow_nan=False,
                               separators=(',',':')).encode('utf-8')
            except (ValueError,TypeError,RecursionError):
                if c:self._write(c,self._new('NSError',dict(code=3840),True))
                return 0
            require(len(raw)<=1<<20,'oversized serialized JSON')
            return self._new('NSData',raw,True)
        if p==vm.cls('NSJSONSerialization') and op=='JSONObjectWithData:options:error:':
            import json
            raw=vm.handle(a,'NSData')
            require(b in (0,4) and len(raw)<=1<<20,'unsupported JSON options or size')
            try:value=json.loads(raw.decode('utf-8-sig'))
            except (ValueError,UnicodeError):
                if c:self._write(c,self._new('NSError',dict(code=3840),True))
                return 0
            if isinstance(value,list):
                require(len(value)<=16384,'oversized JSON array')
                values=[]
                for item in value:
                    if item is None:values.append(self._new('NSNull',{}))
                    elif type(item)==str:values.append(vm.kit.nsstring(item))
                    elif type(item)==dict:values.append(self._new('NSDictionary',item))
                    else:raise NotImplementedError('unsupported JSON array item')
                return vm.autorelease(vm.objc.array_taking_ownership(values))
            if not isinstance(value,dict):raise NotImplementedError('unsupported JSON root')
            return self._new('NSDictionary',value,True)
        obj = vm.objects.get(p)
        if not obj:
            return NotImplemented
        if not isinstance(op, str):
            op = vm.text(op)
        if (obj[1] if obj[0] == 'Class' else obj[0]) in (
                'NSURL', 'NSMutableURLRequest', 'NSURLRequest', 'NSURLConnection'):
            result = self._request(obj, op, a, b, c)
            if result is not NotImplemented:
                return result
        factory = obj[:2] == ['Class', 'NSString'] and op == 'stringWithFormat:'
        if vm.extension and (factory or (obj[0] == 'NSString' and op in (
                'initWithFormat:', 'initWithFormat:arguments:', 'initWithFormat:locale:',
                'initWithFormat:locale:arguments:'))):
            from unicorn.arm64_const import UC_ARM64_REG_SP as SP
            if 'locale:' in op:
                require(not b, 'unsupported format locale')
            args = (c if 'locale:' in op else b) if op.endswith('arguments:') else vm.uc.reg_read(SP)
            data = vm.extension.format(vm.handle(a, 'NSString'), args, objective_c=True)
            text = data.decode('utf-8')
            if factory:
                return self._new('NSString', text, True)
            obj[1] = text
            return p
        if obj[0] in ('NSData', 'NSMutableData') and op == 'initWithBytes:length:':
            require(obj[1] is None and b <= 64 << 20 and (a or not b), 'invalid data initializer')
            data = bytes(vm.uc.mem_read(a, b)) if b else b''
            obj[1] = data
            if obj[0] == 'NSMutableData':
                self.mutable_data[p] = (vm.bytes(data) if b else 0, b)
            return p
        if obj[0] == 'Class' and obj[1] in ('NSData', 'NSMutableData') and op in (
                'dataWithBytes:length:', 'dataWithLength:'):
            size = b if op == 'dataWithBytes:length:' else a
            require(size <= 64 << 20, 'oversized Foundation data')
            data = bytes(vm.uc.mem_read(a, size)) if op == 'dataWithBytes:length:' and size else bytes(size)
            ptr = self._new(obj[1], data, True)
            if obj[1] == 'NSMutableData':
                self.mutable_data[ptr] = (vm.bytes(data) if size else 0, size)
            return ptr
        if obj[0] == 'NSMutableData' and p in self.mutable_data:
            address, size = self.mutable_data[p]
            if op == 'length':
                return size
            if op in ('bytes', 'mutableBytes'):
                return address
        if obj[:2] == ['Class', 'NSOperationQueue'] and op == 'mainQueue':
            if not getattr(self, 'operation_queue', 0):
                self.operation_queue = self._new('NSOperationQueue', {'main': True})
            return self.operation_queue
        if obj[0] == 'NSNull' and op == 'isEqual:':
            return int(vm.objects.get(a, (None,))[0] == 'NSNull')
        if obj[:2] == ['Class', 'NSNull'] and op == 'null':
            if not getattr(self, 'null', 0):
                self.null = self._new('NSNull', {})
            return self.null
        if obj[:2] == ['Class', 'NSDictionary'] and vm.extension and op in (
                'dictionaryWithContentsOfURL:', 'dictionaryWithContentsOfFile:'):
            path = vm.handle(a, 'NSURL' if op.endswith('URL:') else 'NSString') if a else ''
            file = vm.extension.readonly.get(path)
            if not file or file.stat().st_size > 2 << 20:
                return 0
            try:
                items = plistlib.loads(file.read_bytes())
            except (plistlib.InvalidFileException, ValueError):
                return 0
            if not isinstance(items, dict) or len(items) > 4096:
                return 0
            if not all(isinstance(x, (str, int, float)) for x in items.values()):
                return NotImplemented
            return vm.kit._dictionary({
                k: self._new('NSString' if isinstance(x, str) else 'NSNumber', x, True)
                for k, x in items.items()}, True)
        if obj[:2] == ['Class', 'NSUserDefaults'] and op == 'standardUserDefaults':
            if not self.defaults:
                domain = getattr(getattr(vm, 'extension', None), 'user_defaults', {})
                self.defaults = self._new('NSUserDefaults', domain)
            return self.defaults
        if obj[0] == 'NSUserDefaults':
            # Registered fallbacks are never part of the application domain.
            values = obj[1]
            if op == 'registerDefaults:':
                for key, ptr in vm.handle(a, 'NSDictionary').items():
                    if ptr not in vm.objects or vm.objects[ptr][0] not in ('NSString', 'NSNumber'):
                        return NotImplemented
                    self.registered_defaults[key] = vm.objects[ptr][1]
                return 0
            if op in ('setFloat:forKey:', 'setDouble:forKey:'):
                # The FP parameter uses S0/D0, so the key is in X2.
                key = vm.handle(a, 'NSString')
                values[key] = vm.kit._float() if op == 'setFloat:forKey:' else self._double()
                return 0
            if op in ('floatForKey:', 'doubleForKey:'):
                key = vm.handle(a, 'NSString')
                try:
                    number = float(values.get(key, self.registered_defaults.get(key, 0)))
                except (ValueError, OverflowError):
                    number = 0.
                if op == 'floatForKey:':
                    return vm.kit._return_float(number)
                return vm.kit._return_doubles(number)
            if op in ('objectForKey:', 'valueForKey:', 'stringForKey:', 'boolForKey:', 'integerForKey:'):
                key = vm.handle(a, 'NSString')
                value = values.get(key, self.registered_defaults.get(key))
                if value is None:
                    return 0
                if op == 'boolForKey:':
                    return int(value.lower() in ('true', 'yes', '1') if isinstance(value, str) else bool(value))
                if op == 'integerForKey:':
                    try:
                        return int(value)
                    except ValueError:
                        return 0
                if isinstance(value, str) or op == 'stringForKey:':
                    return self._new('NSString', str(value), True)
                return self._new('NSNumber', value, True)
            if op == 'removeObjectForKey:':
                values.pop(vm.handle(a, 'NSString'), None)
                return 0
            if op in ('setObject:forKey:', 'setValue:forKey:', 'setBool:forKey:', 'setInteger:forKey:'):
                key = vm.handle(b, 'NSString')
                if op in ('setObject:forKey:', 'setValue:forKey:'):
                    if not a:
                        values.pop(key, None)
                        return 0
                    if vm.objects[a][0] not in ('NSString', 'NSNumber'):
                        return NotImplemented
                    values[key] = vm.objects[a][1]
                else:
                    values[key] = bool(a & 255) if op == 'setBool:forKey:' else (a ^ (1 << 63)) - (1 << 63)
                return 0
            if op == 'synchronize':
                return 1
        if obj[:2] == ['Class', 'NSFileManager'] and op == 'defaultManager':
            if not self.manager:
                self.manager = self._new('NSFileManager', {})
            return self.manager
        if obj[:2] == ['Class', 'NSURL'] and op in ('fileURLWithPath:', 'fileURLWithPath:isDirectory:') and vm.extension:
            return self._new('NSURL', vm.handle(a, 'NSString'), True)
        if (obj[:2] == ['Class', 'NSBundle'] and op in ('bundleWithPath:', 'bundleWithURL:')
                and getattr(vm.extension, 'process_files', False)):
            if not a:
                return 0
            path = vm.handle(a, 'NSURL' if op.endswith('URL:') else 'NSString')
            if not path or len(path) > 4096 or any(c in path for c in '\0\\:'):
                return 0
            path = self._path(path)
            system = vm.extension
            if path == system.bundle:
                return vm.kit.message(p, 'mainBundle')
            for executable in getattr(system, 'preloads', ()):
                if posixpath.dirname(executable) == path:
                    return self._new('NSBundle', dict(bundleRoot=path, resourceRoot=path+'/Resources',
                                                       executablePath=executable), True)
            # Other nested bundles are resources only.
            if (not system.bundle or not path.startswith(system.bundle + '/Contents/')
                    or not path.endswith('.bundle') or path not in system.dirs):
                return 0
            root = path + '/Contents/Resources'
            return self._new('NSBundle', dict(bundleRoot=path, resourceRoot=root if root in system.dirs else path), True)
        if (obj[:2] == ['Class', 'NSData'] and op in ('dataWithContentsOfFile:', 'dataWithContentsOfURL:')
                and getattr(vm.extension, 'process_files', False)):
            path = vm.handle(a, 'NSURL' if op.endswith('URL:') else 'NSString')
            if '://' in path:
                return 0
            data = self._file(self._path(path))
            return self._new('NSData', data, True) if data is not None else 0
        if obj[0] == 'NSBundle':
            system = getattr(vm, 'extension', None)
            bundle = getattr(system, 'bundle', None)
            if bundle:
                info = obj[1] if isinstance(obj[1], dict) else {}
                nested = 'bundleRoot' in info
                if not nested and p != vm.kit.bundle:
                    return 0
                bundle = info.get('bundleRoot', bundle)
                root = info.get('resourceRoot', bundle + '/Contents/Resources')
                paths = {'resourcePath': root, 'bundlePath': bundle}
                if nested and op in ('bundleIdentifier', 'objectForInfoDictionaryKey:'):
                    return 0
                if nested and op in ('executablePath', 'executableURL'):
                    if 'executablePath' not in info:
                        return 0
                    paths['executablePath'] = info['executablePath']
                if not nested:
                    paths['executablePath'] = getattr(system, 'executable', vm.argv[0])
                if op in paths:
                    return self._new('NSString', paths[op], True)
                if op in ('resourceURL', 'bundleURL', 'executableURL'):
                    return self._new('NSURL', paths[op[:-3] + 'Path'], True)
                if op == 'infoDictionary' and not nested:
                    return vm.autorelease(self._plist_object(system.bundle_info))
                if op == 'localizedStringForKey:value:table:':
                    # No matching localization in this bundle. AppKit uses
                    # the supplied default, falling back to the key.
                    return b if b and vm.handle(b, 'NSString') else a
                if op in ('bundleIdentifier', 'objectForInfoDictionaryKey:'):
                    key = 'CFBundleIdentifier' if op == 'bundleIdentifier' else vm.handle(a, 'NSString')
                    result = system.bundle_info.get(key)
                    if result is None or (op == 'bundleIdentifier' and not isinstance(result, str)):
                        return 0
                    return vm.autorelease(self._plist_object(result))
                if op in ('pathForResource:ofType:', 'pathForResource:ofType:inDirectory:',
                          'URLForResource:withExtension:', 'URLForResource:withExtension:subdirectory:'):
                    label = vm.handle(a, 'NSString') if a else ''
                    suffix = vm.handle(b, 'NSString') if b else ''
                    folder = vm.handle(c, 'NSString') if op.endswith(('inDirectory:', 'subdirectory:')) and c else ''
                    path = root + '/' + (folder + '/' if folder else '') + label + ('.' + suffix if suffix else '')
                    kind = 'NSURL' if op.startswith('URL') else 'NSString'
                    return self._new(kind, path, True) if path in system.readonly or path in getattr(system, 'dirs', ()) else 0
            if op == 'resourcePath' and system is None:
                return self._new('NSString', RESOURCES, True)
        if obj[0] == 'NSData':
            if op == 'length':
                return len(obj[1])
            if op == 'bytes':
                return self._data_ptr(p)
        if (obj[0] == 'NSURL' and vm.extension and op ==
                'initFileURLWithFileSystemRepresentation:isDirectory:relativeToURL:'):
            base = vm.handle(c, 'NSURL') if c else vm.extension.cwd
            obj[1] = posixpath.normpath(posixpath.join(base, vm.text(a)))
            return p
        if obj[0] == 'NSURL' and vm.extension and op in (
                'getResourceValue:forKey:error:', 'resourceValuesForKeys:error:'):
            path = obj[1]
            system = vm.extension
            props = {'NSURLIsAliasFileKey': False, 'NSURLIsReadableKey': True,
                     'NSURLIsWritableKey': path in system.files or path.startswith(('/tmp/', system.env['HOME']+'/')),
                     'NSURLIsHiddenKey': posixpath.basename(path).startswith('.')}
            exists = path in system.dirs or path in system.readonly or path in system.files
            if op == 'resourceValuesForKeys:error:':
                if b:
                    system.put(b, 'Q', 0 if exists else vm.obj('NSError', {'code': 4}, True))
                if not exists:
                    return 0
                keys = {vm.handle(k, 'NSString') for k in vm.handle(a, 'NSArray')}
                return vm.kit._dictionary({k: self._new('NSNumber', props[k], True)
                                           for k in keys if k in props}, True)
            key = vm.handle(b, 'NSString')
            found = key in props and exists
            if a:
                system.put(a, 'Q', self._new('NSNumber', props[key], True) if found else 0)
            if c:
                system.put(c, 'Q', 0 if found else vm.obj('NSError', {'code': 4}, True))
            return int(found)
        if obj[0] == 'NSURL' and vm.extension and obj[1] and obj[1].startswith('/'):
            path = obj[1].rstrip('/') or '/'
            if op == 'lastPathComponent':
                return self._new('NSString', posixpath.basename(path) or '/', True)
            if op == 'pathExtension':
                return self._new('NSString', posixpath.splitext(path)[1][1:], True)
            if op == 'URLByDeletingLastPathComponent':
                return self._new('NSURL', posixpath.dirname(path), True)
            if op == 'URLByDeletingPathExtension':
                return self._new('NSURL', posixpath.splitext(path)[0], True)
            if op in ('URLByAppendingPathComponent:', 'URLByAppendingPathComponent:isDirectory:'):
                component = vm.handle(a, 'NSString').lstrip('/')
                return self._new('NSURL', posixpath.join(path, component), True)
            if op == 'URLByStandardizingPath':
                return self._new('NSURL', posixpath.normpath(path), True)
        if obj[0] == 'NSURL' and op == 'fileSystemRepresentation':
            return vm.bytes(obj[1].encode()+bytes(1)) if obj[1].startswith('/') else 0
        if obj[0] == 'NSURL' and op == 'isFileURL':
            return int(obj[1].startswith('/'))
        if obj[0] == 'NSURL' and op == 'path' and vm.extension:
            return self._new('NSString', obj[1], True)
        if obj[0] == 'NSURL' and op == 'path':
            return self._new('NSString', self._path(obj[1]), True)
        if obj[0] != 'NSFileManager':
            return NotImplemented
        if getattr(vm.extension, 'process_files', False):
            system = vm.extension
            if op == 'changeCurrentDirectoryPath:':
                path = self._path(vm.handle(a, 'NSString')) if a else None
                if path not in system.dirs:
                    return 0
                system.cwd = path
                return 1
            if op == 'currentDirectoryPath':
                return self._new('NSString', system.cwd, True)
            if op in ('fileExistsAtPath:', 'fileExistsAtPath:isDirectory:'):
                if not a or not vm.handle(a, 'NSString'):
                    if op.endswith('isDirectory:') and b:
                        self._write(b, 0, 'B')
                    return 0
                path = self._path(vm.handle(a, 'NSString'))
                folder = path in system.dirs
                if op.endswith('isDirectory:') and b:
                    self._write(b, int(folder), 'B')
                return int(folder or path in system.files or path in system.readonly
                           or (path == DB and self.db is not None))
            if op in ('createDirectoryAtURL:withIntermediateDirectories:attributes:error:',
                      'createDirectoryAtPath:withIntermediateDirectories:attributes:error:'):
                if c:
                    return NotImplemented
                path = self._path(vm.handle(a, 'NSURL' if 'AtURL:' in op else 'NSString'))
                return self._mkdir(system, path, bool(b), d)
            if op in ('contentsOfDirectoryAtURL:includingPropertiesForKeys:options:error:',
                      'contentsOfDirectoryAtPath:error:'):
                urls = op.startswith('contentsOfDirectoryAtURL:')
                if urls and (b or c):
                    return NotImplemented
                folder = self._path(vm.handle(a, 'NSURL' if urls else 'NSString'))
                if folder not in system.dirs:
                    error = d if urls else b
                    if error:
                        self._write(error, self._new('NSError', dict(domain='NSCocoaErrorDomain',
                                                                      path=folder, code=260), True))
                    return 0
                names = system.dirs.union(system.files, system.readonly)
                if self.db is not None:
                    names.add(DB)
                children = sorted(path for path in names if path != folder and posixpath.dirname(path) == folder)
                items = (self._new('NSURL', path) if urls else self._new('NSString', posixpath.basename(path))
                         for path in children)
                return vm.autorelease(vm.objc.array_taking_ownership(items))
            if op == 'contentsAtPath:':
                data = self._file(self._path(vm.handle(a, 'NSString')))
                return self._new('NSData', data, True) if data is not None else 0
            if op in ('copyItemAtPath:toPath:error:', 'copyItemAtURL:toURL:error:'):
                kind = 'NSURL' if 'AtURL:' in op else 'NSString'
                src, dst = (self._path(vm.handle(ptr, kind)) for ptr in (a, b))
                if src in system.dirs:
                    return NotImplemented
                if not self._writable(system, dst):
                    code = 513
                elif dst in system.files or dst in system.dirs or (dst == DB and self.db is not None):
                    code = 516
                elif posixpath.dirname(dst) not in system.dirs:
                    code = 4
                else:
                    data = self._file(src)
                    if data is not None:
                        system.files[dst] = bytes(data)
                        return 1
                    code = 260
                if c:
                    self._write(c, self._new('NSError', dict(domain='NSCocoaErrorDomain',
                                                              path=src if code == 260 else dst, code=code), True))
                return 0
            if op != 'URLsForDirectory:inDomains:':
                return NotImplemented
        if op == 'URLsForDirectory:inDomains:' and (a, b) == (14, 1):
            return self._new('NSArray', [self._new('NSURL', SUPPORT)], True)
        if op == 'contentsOfDirectoryAtURL:includingPropertiesForKeys:options:error:':
            folder = self._path(vm.handle(a, 'NSURL'))
            if b or c or not folder.startswith(ROOT+'/'):return NotImplemented
            if folder not in self.dirs:
                if d:self._write(d, self._new('NSError', dict(path=folder,code=260),True))
                return 0
            children = sorted(p for p in set(self.files).union(self.dirs)
                              if posixpath.dirname(p)==folder)
            urls = (self._new('NSURL', p) for p in children)
            return vm.autorelease(vm.objc.array_taking_ownership(urls))
        if op in ('createDirectoryAtURL:withIntermediateDirectories:attributes:error:',
                  'createDirectoryAtPath:withIntermediateDirectories:attributes:error:'):
            path = self._path(vm.handle(a, 'NSURL' if 'AtURL:' in op else 'NSString'))
            require(path == ROOT or path.startswith(ROOT + '/'), 'read-only bundle')
            if c:
                return NotImplemented
            if (not b and (path in self.dirs or posixpath.dirname(path) not in self.dirs)
                    or path == DB and self.db is not None):
                if d:
                    self._write(d, self._new('NSError', dict(path=path, code=516), True))
                return 0
            while path not in self.dirs:
                self.dirs.add(path)
                path = posixpath.dirname(path)
            return 1
        if op in ('fileExistsAtPath:', 'fileExistsAtPath:isDirectory:'):
            path = self._path(vm.handle(a, 'NSString'))
            folder = path in self.dirs or path in BUNDLE_DIRS
            if op.endswith('isDirectory:') and b:
                self._write(b, int(folder), 'B')
            return int(folder or (path == DB and self.db is not None) or self._file(path) is not None)
        if op == 'contentsAtPath:':
            data = self._file(self._path(vm.handle(a, 'NSString')))
            return self._new('NSData', data, True) if data is not None else 0
        if op == 'copyItemAtPath:toPath:error:':
            src = self._path(vm.handle(a, 'NSString'))
            dst = self._path(vm.handle(b, 'NSString'))
            require(src == RESOURCES + '/' + PACK and dst == PACK_COPY, 'unsupported bundle copy')
            data = self._file(src)
            if data is None or dst in self.files or dst in self.dirs or posixpath.dirname(dst) not in self.dirs:
                if c:
                    self._write(c, self._new('NSError', dict(path=dst, code=516), True))
                return 0
            self.files[dst] = data
            return 1
        return NotImplemented

    def call(self, name, a=0, b=0, c=0, d=0, e=0, f=0, *rest):
        vm, abi = self.vm, self.abi
        if name in (REPLACE_DATA,APPEND_RAW,APPEND_DATA):
            return self._edit_data(name,a,b,c,d)
        if name=='$sSD10FoundationE19_bridgeToObjectiveCSo12NSDictionaryCyF':
            require(abi.types.get(b)=='SS' and abi.types.get(c)=='yp','expected [String: Any]')
            return self._new('NSDictionary',self.world._mapping(a,'yp'))
        if name=='$ss27_bridgeAnythingToObjectiveCyyXlxlF':
            ty=abi.types.get(b)
            if ty=='SDySSypG':
                return self._new('NSDictionary',self.world._mapping(abi.get(a),'yp'))
            if ty=='SayypG':
                ptr=abi.get(a)
                n=abi.get(ptr+16)
                require(n<=16384,'oversized JSON array')
                items=[self.world._any(ptr+32+32*i,0) for i in range(n)]
                if not all(isinstance(v,dict) or v is None for v in items):
                    raise NotImplementedError('expected JSON object array')
                return vm.objc.array_taking_ownership(self._new('NSDictionary',v) if v is not None
                                                      else self._new('NSNull',{}) for v in items)
            if ty=='SaySSG':
                ptr=abi.get(a)
                n=abi.get(ptr+16)
                require(n<=16384,'oversized NSString array')
                return vm.objc.array_taking_ownership(
                    vm.kit.nsstring(self._string(ptr+32+16*i)) for i in range(n))
            raise NotImplementedError('Objective-C bridge '+str(ty))
        if name in self.world.functions:
            return self.world.call(name, a, b, c, d, e)
        if name in SQL:
            return self._sqlite(name[8:], a, b, c, d, e)
        if name in META:
            vm.uc.reg_write(X1, 0)
            return abi.meta(META[name])
        if name == NS_NOT_FOUND:
            return (1 << 63) - 1
        if name == ARGUMENTS:
            argv = (vm.argv if getattr(vm.extension, 'process_files', False)
                    else [PROGRAM, *getattr(vm, 'argv', ())[1:]])
            buf = abi.array('SS', len(argv), len(argv))
            for i, text in enumerate(argv):
                vm.uc.mem_write(buf + 32 + 16*i, struct.pack('<QQ', *abi.string(text)))
            return buf
        if name == FILE_URL:
            return self._return(self._new('NSURL', self._path(abi.swift_string(a, b))))
        if name in (PARENT, EXTENSION, LAST, STEM):
            path = self._url(vm.uc.reg_read(SELF))
            if name == EXTENSION:
                return self._return_string(posixpath.splitext(path)[1][1:])
            if name == LAST:
                return self._return_string(posixpath.basename(path) if path != '/' else '/')
            target = posixpath.dirname(path) if name == PARENT else posixpath.splitext(path)[0]
            return self._return(self._new('NSURL', self._path(target)))
        if name == ARRAY:
            if abi.types.get(b) != URL:
                return NotImplemented
            urls = vm.handle(a, 'NSArray') if a else []
            if not urls:
                return abi.empty['array']
            buf = abi.array(URL, len(urls), len(urls))
            for i, url in enumerate(urls):
                self._path(vm.handle(url, 'NSURL'))
                self._write(buf + 32 + i * 8, vm.ref(url,1))
            return buf
        if name in (APPEND, APPEND_DIR):
            new_path = self._url(vm.uc.reg_read(SELF)).rstrip('/') + '/' + abi.swift_string(a, b)
            return self._return(self._new('NSURL', self._path(new_path)))
        if name == BRIDGE_URL:
            ptr = self._read(vm.uc.reg_read(SELF))
            self._path(vm.handle(ptr, 'NSURL'))
            return vm.ref(ptr, 1)
        if name == PATH:
            return self._return_string(self._url(vm.uc.reg_read(SELF)))
        if name == UTF8:
            data = abi.swift_string(a, b).encode('utf-8') + bytes(1)
            buf = abi.array('s4Int8V', len(data), len(data))
            vm.uc.mem_write(buf + 32, data)
            return buf
        if name == ENC_UTF8:
            return self._return(4)  # NSUTF8StringEncoding
        if name == FORMAT:
            return self._format(abi.swift_string(a, b), c)
        if name == PRINT:
            return self._print(a, abi.swift_string(b, c), abi.swift_string(d, e))
        if name == SPACES:
            return self._return(1)  # Private tag for this CharacterSet value
        if name == TRIM:
            if abi.types.get(b) != 'SS' or self._read(a) != 1:
                return NotImplemented
            # CharacterSet.whitespaces is TAB plus Unicode category Zs.
            import unicodedata
            text = self._string(vm.uc.reg_read(SELF))
            chars = ''.join(ch for ch in set(text) if ch == '\t' or unicodedata.category(ch) == 'Zs')
            return self._return_string(text.strip(chars) if chars else text)
        if name in (CONTAINS, COMPONENTS, REPLACE):
            if name==CONTAINS and abi.types.get(b)=='Ss' and abi.types.get(c)=='SS':
                from strings_abi import _index
                ptr=vm.uc.reg_read(SELF)
                first,last=_index(self._read(ptr)),_index(self._read(ptr+8))
                data=self._string(ptr+16).encode()
                require(first<=last<=len(data),'substring bounds')
                text,needle=data[first:last].decode(),self._string(a)
                if not text.isascii() or not needle.isascii():return NotImplemented
                return int(bool(needle) and needle in text)
            if name == REPLACE:
                if c or f != 1 or len(rest) < 2 or any(abi.types.get(x) != 'SS' for x in rest[:2]):
                    return NotImplemented
            elif b != c or abi.types.get(b) != 'SS':
                return NotImplemented
            text, needle = self._string(vm.uc.reg_read(SELF)), self._string(a)
            # Pebble's registry uses ASCII identifiers. NSString searches on
            # non-ASCII text need canonical-equivalence-aware matching.
            if not text.isascii() or not needle.isascii():
                return NotImplemented
            if name == CONTAINS:
                return int(bool(needle) and needle in text)
            if name == REPLACE:
                new = self._string(b)
                if needle:
                    length = len(text) + text.count(needle) * (len(new.encode()) - len(needle))
                    require(length <= 1024**2, 'oversized replacement string')
                    text = text.replace(needle, new)
                return self._return_string(text)
            count = text.count(needle) + 1 if needle else 1
            require(count <= 65536, 'too many string components')
            buf = abi.array('SS', count, count)
            for i, part in enumerate(text.split(needle) if needle else [text]):
                vm.uc.mem_write(buf + 32 + 16*i, struct.pack('<QQ', *abi.string(part)))
            return buf
        if name == CONTENTS:
            path = self._url(a)
            if b not in (0,1) or path in self.dirs or (path == DB and self.db is not None):
                return NotImplemented
            data = self._file(path)
            if data is not None:
                vm.uc.reg_write(ERROR, 0)
                ptr = self._new('NSData', data)
                lo = self._swift_data(ptr)
                vm.ref(ptr, -1)
                return lo
            # A fresh guest has no settings. Swift try? consumes this NSError.
            err = self._new('NSError', dict(domain='NSCocoaErrorDomain', code=260, path=path))
            vm.uc.reg_write(ERROR, err)
            vm.trace.append('Data(contentsOf:) missing ' + path)
            return 0
        if name == TO_DATA:
            return self._swift_data(a)
        if name == TO_NSDATA:
            raw, first, last = self._slice(a, b)
            return self._new('NSData', raw[first:last])
        if name==STORAGE+'Ma':return abi.pair(self.storage_class,0)
        if name in (STORAGE+'6lengthACSi_tcfc',STORAGE+'5bytes6lengthACSVSg_Sitcfc'):
            obj=vm.uc.reg_read(SELF)
            require(obj in vm.swift and self._read(obj)==self.storage_class,'unowned DataStorage')
            n=a if name==STORAGE+'6lengthACSi_tcfc' else b
            require(0<=n<=32<<20,'DataStorage size')
            ptr=vm.alloc(max(n,1))
            if name!=STORAGE+'6lengthACSi_tcfc' and n:
                vm.uc.mem_write(ptr,bytes(vm.uc.mem_read(a,n)))
            self.mutable_data[obj]=(ptr,n)
            return obj
        if name=='$s'+DATA_ITER+'Ma':
            # The specialized [UInt8](data) only destroys its exhausted
            # opaque iterator. A cursor at end has no remaining ownership.
            abi.layout[DATA_ITER]=(8,8,7,0)
            return abi.pair(abi.meta(DATA_ITER),0)
        if name==DATA_COPY:
            raw,first,last=self._slice(d,e)
            require(c>=last-first and c<=32<<20,'partial Data iterator unsupported')
            if first!=last:vm.uc.mem_write(b,raw[first:last])
            abi.put(a,'Q',last)
            return last-first
        if name == DATA_SLICE:
            # Data[range] retains the original indices, unlike subdata(in:).
            raw,first,last=self._slice(c,d)
            require(first<=a<=b<=last,'invalid Data slice range')
            if d>>62==1:
                abi.ref(d&((1<<62)-1),1)
                return abi.pair((b<<32)|a,d)
            if not raw:return abi.pair(0,3<<62)
            ptr=self._new('NSData',raw)
            return abi.pair((b<<32)|a,ptr|(1<<62))
        if name == SUBDATA:
            raw, first, last = self._slice(c, d)
            require(first<=a<=b<=last, 'invalid subdata range')
            ptr=self._new('NSData',raw[a:b])
            result=self._swift_data(ptr)
            vm.ref(ptr,-1)
            return result
        if name == DATA_TEXT:
            if self._read(c)!=4:raise NotImplementedError('Data string encoding')
            raw, first, last = self._slice(a,b)
            try:return self._return_string(raw[first:last].decode('utf-8-sig'))
            except UnicodeDecodeError:return abi.pair(0,0)
        if name == 'compression_decode_buffer':
            import zlib
            require(0<b<=32<<20 and 0<d<=32<<20 and not e and f==0x205,'unsupported decompression')
            dec=zlib.decompressobj(-15)
            try:raw=dec.decompress(bytes(vm.uc.mem_read(c,d)),b)
            except zlib.error:return 0
            if not dec.eof or dec.unconsumed_tail:return 0
            vm.uc.mem_write(a,raw)
            return len(raw)
        if name == DATA_INDEX:
            raw, first, last = self._slice(b, c)
            require(first <= a < last, 'Data index out of bounds')
            return raw[a]
        if name in (DATA_BYTES, DATA_LENGTH, DATA_OFFSET):
            ptr = vm.uc.reg_read(SELF)
            if ptr in self.mutable_data:
                data,n=self.mutable_data[ptr]
                return data if name==DATA_BYTES else n if name==DATA_LENGTH else 0
            data = vm.handle(ptr, 'NSData')
            if name == DATA_BYTES:
                return self._data_ptr(ptr)
            return len(data) if name == DATA_LENGTH else 0
        if name in QOS_VALUES:
            return self._return(QOS_VALUES[name], 'Q8x')
        if name == CONCURRENT:
            return self._return(1)
        if name == OPTIONS:
            if abi.types.get(d) not in (ATTR, FLAGS):
                return NotImplemented
            array = self._read(a)
            count = self._read(array + 16)
            require(count <= 64, 'oversized Dispatch option set')
            flags = 0
            for i in range(count):
                flags |= self._read(array + 32 + 8*i)
            return self._return(flags)
        if name == QUEUE_INIT:
            label, qos, attr, freq = (abi.swift_string(a, b), self._read(c),
                                      self._read(d), self._read(e, 'B'))
            if f or attr & ~1 or freq or qos not in QOS_VALUES.values():
                return NotImplemented
            p = self._new('OS_dispatch_queue', dict(label=label, qos=qos, concurrent=bool(attr)))
            self.queues.append(p)
            vm.trace.append('DispatchQueue ' + label)
            return p
        if name == MAIN_QUEUE:
            if not self.main_queue:
                self.main_queue = self._new('OS_dispatch_queue', dict(
                    label='com.apple.main-thread', qos=0, concurrent=False))
            return vm.ref(self.main_queue, 1)
        if name == NOW:
            return self._return(time.monotonic_ns())
        if name == AFTER:
            return self._return(max(1, min((1 << 64) - 1, self._read(a) + int(self._double()*1e9))))
        if name in (DATE_NOW, DATE_INIT):
            return self._return((time.time() if name == DATE_NOW else self._double()) - EPOCH, 'd')
        if name in (BRIDGE_DATE, DATE_EPOCH):
            ref = self._read(vm.uc.reg_read(SELF), 'd')
            if name == BRIDGE_DATE:
                return self._new('NSDate', ref)
            vm.uc.reg_write(D0, struct.unpack('<Q', struct.pack('<d', ref + EPOCH))[0])
            return 0
        return NotImplemented

    def _fail(self, code, message):
        self.error = message
        return code

    def _bound_text(self, ptr):
        # World JSON can be larger than the VM's selector/path string limit.
        data = bytearray()
        while len(data) <= 1024**2:
            n = min(4096 - (ptr & 4095), 1024**2 + 1 - len(data))
            block = self.vm.uc.mem_read(ptr, n)
            end = block.find(0)
            if end >= 0:
                return (data + block[:end]).decode()
            data.extend(block)
            ptr += n
        return None

    def _sqlite(self, op, a, b, c, d, e):
        vm = self.vm
        if op == 'open_v2':
            self._write(b, 0)
            if (vm.text(a) != DB or ROOT not in self.dirs or DB in self.dirs
                    or c != 0x10006 or d or self.handle):
                return self._fail(14, 'cannot open guest database')
            self.db = sqlite3.connect(':memory:', isolation_level=None)
            self.db.execute('PRAGMA temp_store=MEMORY')
            self.db.execute('PRAGMA max_page_count=4096')
            self.handle = vm.alloc(8)
            self._write(b, self.handle)
            vm.trace.append('SQLite in-memory ' + DB)
            return 0
        if op == 'errmsg':
            return vm.bytes(self.error.encode() + bytes(1))
        if not a and op in ('close', 'finalize'):
            return 0
        if self.db is None:
            return self._fail(21, 'closed guest database')
        if op in ('exec', 'close', 'prepare_v2') and a != self.handle:
            return self._fail(21, 'invalid database handle')
        if op == 'close':
            if self.statements:
                return self._fail(5, 'unfinalized statements')
            self.close()
            return 0
        try:
            if op in ('exec', 'prepare_v2'):
                if op == 'prepare_v2':
                    if c & 0xffffffff != 0xffffffff or e:
                        return NotImplemented
                    self._write(d, 0)
                elif c or d or e:
                    return NotImplemented
                sql = ' '.join(vm.text(b).split())
                if sql not in (EXEC if op == 'exec' else PREPARE):
                    return self._fail(23, 'query outside SaveDB')
                if op == 'exec':
                    self.db.execute(sql).close()
                    vm.trace.append('SQLite ' + sql.partition('(')[0])
                else:
                    bindings = [None] * sql.count('?')
                    self.db.execute('EXPLAIN ' + sql, bindings).close()
                    stmt = vm.alloc(8)
                    self.statements[stmt] = dict(cursor=self.db.cursor(), sql=sql,
                                                 bindings=bindings, started=False, row=None)
                    self._write(d, stmt)
                return 0
            state = self.statements.get(a)
            if not state:
                return self._fail(21, 'invalid statement')
            cur = state['cursor']
            if op == 'finalize':
                cur.close()
                del self.statements[a]
                return state.get('error', 0)
            if op == 'step':
                if not state['started']:
                    cur.execute(state['sql'], state['bindings'])
                    state['started'] = True
                state['row'] = cur.fetchone()
                return 100 if state['row'] is not None else 101
            if op.startswith('bind_'):
                if state['started']:
                    return self._fail(21, 'already stepped')
                if not 1 <= b <= len(state['bindings']):
                    return self._fail(25, 'parameter index out of range')
                if op == 'bind_int':
                    value = (c & 0x7fffffff) - (c & 0x80000000)
                elif op == 'bind_double':
                    value = self._double()
                elif not c:
                    value = None
                elif e not in (0, 0xffffffffffffffff):
                    return NotImplemented
                elif op == 'bind_text' and d & 0xffffffff == 0xffffffff:
                    value = self._bound_text(c)
                    if value is None:
                        return self._fail(18, 'guest text exceeds 1 MiB')
                else:
                    if d > 1024**2:
                        return self._fail(18, 'guest binding exceeds 1 MiB')
                    raw = bytes(vm.uc.mem_read(c, d)) if d else b''
                    value = raw.decode() if op == 'bind_text' else raw
                state['bindings'][b - 1] = value
                return 0
            if op.startswith('column_'):
                row = state['row']
                require(row is not None and 0 <= b < len(row), 'invalid column access')
                value = row[b]
                if value is None:
                    return 0
                if op == 'column_int':
                    return int(value) & 0xffffffff
                raw = value if isinstance(value, bytes) else str(value).encode()
                if op == 'column_bytes':
                    return len(raw)
                return vm.bytes(raw + bytes(1)) if raw or op == 'column_text' else 0
        except sqlite3.Error as exc:
            code = getattr(exc, 'sqlite_errorcode', 1) & 255
            if op == 'step':
                self.statements[a]['error'] = code
            return self._fail(code, str(exc))
        return NotImplemented

    def close(self):
        for statement in self.statements.values():
            statement['cursor'].close()
        self.statements.clear()
        if self.db is not None:
            self.db.close()
            self.db = None
        self.handle = 0
