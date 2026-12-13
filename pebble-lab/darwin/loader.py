"""Link explicitly allowed @rpath libraries inside the translated address space.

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
            main.style == 'chained' and max(s.address + s.size for s in main.segments) <= start,
            'expected a chained executable below the dylib range',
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
                and name
                in ('@rpath/' + path.name, '@executable_path/' + path.name, '@loader_path/' + path.name),
                'unmatched guest library',
            )
            lib.slide(start - lib.base)
            start = (max(s.address + s.size for s in lib.segments) + 0x7FFF) & ~0x3FFF
            require(start < 0x200000000, 'guest library range exhausted')
            self.images.append(lib)
            self.initializers.extend(lib.initializers)
            providers[name] = lib
        for i, img in enumerate(self.images):
            self.segments.extend(img.segments)
            for (seg, section), v in img.sections.items():
                self.sections[(seg if not i else str(i) + ':' + seg, section)] = v
            for key, value in img.symbols.items():
                self.symbols.setdefault(key, value)
            self.resolved[img] = {}
            for addr, name in img.binds.items():
                ordinal = img.ordinals[addr]
                provider = providers.get(img.libs[ordinal - 1]) if 0 < ordinal <= len(img.libs) else None
                if provider is None:
                    self.binds[addr] = name
                    continue
                # Only direct dependencies. Let the caller diagnose absent
                # imports instead of binding same-name symbols in other images.
                require(img is main, 'transitive local dylib unsupported')
                target = provider.exports.get(name)
                require(
                    target is not None
                    and any(s.address <= target < s.address + s.size for s in provider.segments),
                    'missing guest export ' + name,
                )
                self.resolved[img][addr] = target

    def map(self, uc, stubs):
        for img in self.images:
            img.map(uc, stubs, self.resolved[img])
