"""Link explicitly supplied application and runtime libraries in the guest.

Never search host library paths or pass a Mach-O to a Windows DLL loader.
Each image maintains its own bytes, fixups and two-level import ordinals.
"""

from pathlib import Path
from image import Image, executable, require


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
        require(len(libraries) <= 16, 'too many guest libraries')
        providers = {}
        for path in libraries:
            path = Path(path)
            require(path.is_file(), 'expected explicit library file')
            lib = Image(executable(path).read_bytes(), dylib=True)
            name = lib.install_name
            require(
                name in main.libs
                and name not in providers
                and (name in ('@rpath/' + path.name, '@executable_path/' + path.name,
                              '@loader_path/' + path.name, '/usr/lib/' + path.name)
                     or (name.startswith(('@rpath/', '@loader_path/', '@executable_path/'))
                         and name.rsplit('/', 1)[-1] == path.name)),
                'unmatched guest library',
            )
            lib.slide(start - lib.base)
            start = (max(s.address + s.size for s in lib.segments) + 0x7FFF) & ~0x3FFF
            require(start < 0x200000000, 'guest library range exhausted')
            self.images.append(lib)
            self.initializers.extend(lib.initializers)
            providers[name] = lib
        self.initializers.extend(main.initializers)
        # Weak definitions are coalesced in load order, including a library's
        # own weak exports. Normal two-level imports never use this fallback.
        weak = {}
        for img in self.images:
            for symbol in img.exports:
                weak.setdefault(symbol, img)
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
                shared = ordinal == -3
                if shared:
                    provider = weak.get(name)
                if ordinal == 0 and name in img.exports:
                    provider = img
                if provider is None:
                    self.binds[addr] = name
                    continue
                # Only direct dependencies. Let the caller diagnose absent
                # imports instead of binding same-name symbols in other images.
                require(shared or img is main or img is provider, 'transitive local dylib unsupported')
                target = provider.exports.get(name)
                if target is None and provider.install_name == '/usr/lib/libc++.1.dylib':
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

    def map(self, uc, stubs):
        for img in self.images:
            img.map(uc, stubs, self.resolved[img])
