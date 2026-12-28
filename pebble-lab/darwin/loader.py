"""Link explicitly supplied application and runtime libraries in the guest.

Never search host library paths or pass a Mach-O to a Windows DLL loader.
Each image maintains its own bytes, fixups and two-level import ordinals.
"""

from dataclasses import dataclass
import hashlib
from pathlib import Path
from image import Image, executable, require

# Count only resolved guest providers. The slide limit below independently
# bounds their combined mapped extent, including gaps between images.
MAX_LIBRARIES = 64


@dataclass
class GuestLibrary:
    """Parse and hash the same file bytes once, before applying the guest slide."""
    path: Path
    image: Image
    sha256: str
    preload: str = ''

    @classmethod
    def read(cls, path, *, preload=''):
        path = Path(path)
        require(path.is_file(), 'expected explicit library file')
        raw = executable(path).read_bytes()
        image = Image(raw, dylib=True)
        name = image.install_name
        relative = (preload and name and not name.startswith(('/', '@'))
                    and not any(c in name for c in ':\\\0')
                    and all(part not in ('', '.', '..') for part in name.split('/'))
                    and name.rsplit('/', 1)[-1] == path.name)
        require(name and (relative or name == '/usr/lib/' + path.name or
                         (name.startswith(('@rpath/', '@loader_path/', '@executable_path/'))
                          and name.rsplit('/', 1)[-1] == path.name)),
                'unmatched guest library')
        return cls(path, image, hashlib.sha256(raw).hexdigest(), preload)


def initialization_order(main, providers, preloads=()):
    """Dependency-first constructors, preserving load order for independent siblings."""
    seen, active, ordered = set(), set(), []

    def visit(image):
        key = id(image)
        require(key not in active, 'cyclic guest library dependency')
        if key in seen:
            return
        active.add(key)
        for ref in image.libs:
            provider = providers.get(ref)
            if provider is not None:
                visit(provider)
        active.remove(key)
        seen.add(key)
        ordered.append(image)

    for ref in preloads:
        require(ref in providers, 'missing preloaded library')
        visit(providers[ref])
    visit(main)
    require(len(seen) == len(providers) + 1, 'unreferenced guest library')
    return ordered


class LinkedImage:
    def __init__(self, main, libraries):
        self.main = main
        self.images = [main]
        self.entry, self.base = main.entry, main.base
        self.binds, self.symbols, self.sections = {}, {}, {}
        self.segments = []
        self.resolved = {}
        self.initializers = []
        self.libs = main.libs
        self.style = 'linked'
        start = 0x140000000
        require(
            main.style in ('chained', 'dyld') and max(s.address + s.size for s in main.segments) <= start,
            'expected a relocatable executable below the dylib range',
        )
        require(len(libraries) <= MAX_LIBRARIES, 'too many guest libraries')
        providers = {}
        preloads = []
        for source in libraries:
            item = source if isinstance(source, GuestLibrary) else GuestLibrary.read(source)
            lib = item.image
            name = lib.install_name
            require(name not in providers, 'duplicate guest library')
            lib.slide(start - lib.base)
            start = (max(s.address + s.size for s in lib.segments) + 0x7FFF) & ~0x3FFF
            require(start < 0x200000000, 'guest library range exhausted')
            self.images.append(lib)
            providers[name] = lib
            if item.preload:
                preloads.append(name)
        for img in initialization_order(main, providers, preloads):
            self.initializers.extend(img.initializers)
        # Only dynamic lookup (-2) and coalesced weak imports (-3) can
        # consult every image, in main-first load order. A dependency
        # ordinal must still bind to its named provider.
        global_exports = {}
        for img in self.images:
            for symbol in img.exports:
                global_exports.setdefault(symbol, img)
        for i, img in enumerate(self.images):
            self.segments.extend(img.segments)
            for (seg, section), v in img.sections.items():
                self.sections[(seg if not i else str(i) + ':' + seg, section)] = v
            for key, value in img.symbols.items():
                self.symbols.setdefault(key, value)
            self.resolved[img] = {}
            for addr, name in img.binds.items():
                ordinal = img.ordinals.get(addr, 0)
                origin = img.libs[ordinal - 1] if 0 < ordinal <= len(img.libs) else None
                provider = providers.get(origin)
                # The optional guest libc++ build statically links LLVM
                # libunwind. Apple's libSystem normally reexports these.
                if origin == '/usr/lib/libSystem.B.dylib' and name.startswith('__Unwind_'):
                    runtime = providers.get('/usr/lib/libc++.1.dylib')
                    if runtime and name in runtime.exports:
                        provider = runtime
                if ordinal in (-2, -3):
                    provider = global_exports.get(name)
                elif ordinal == -1 and name in main.exports:
                    provider = main
                if ordinal == 0 and name in img.exports:
                    provider = img
                if provider is None:
                    self.binds[addr] = name
                    continue
                # The ordinal belongs to the importing image. A symbol of
                # the same name in a sibling must never override its provider.
                target = provider.exports.get(name)
                if target is None and (addr in img.weak_imports or provider.install_name == '/usr/lib/libc++.1.dylib'):
                    # Old and new SDK versions use different libc++ exports.
                    # Keep missing ones visible to the runtime's import trap.
                    self.binds[addr] = name
                    continue
                require(
                    target is not None
                    and any(s.address <= target < s.address + s.size for s in provider.segments),
                    'missing guest export ' + name,
                )
                self.resolved[img][addr] = target

    def map(self, uc, stubs, traps=None):
        for img in self.images:
            img.map(uc, stubs, self.resolved[img], traps)
