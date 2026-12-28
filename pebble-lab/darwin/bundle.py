"""Resolve a guest entry, resources and direct dylibs without searching host paths."""
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import os
import hashlib
import plistlib
import posixpath
import stat

from image import FAT_MAGIC, MACH_MAGIC, Image, arm_executable, executable, require
from loader import GuestLibrary, MAX_LIBRARIES, initialization_order

MAGIC = {MACH_MAGIC, *FAT_MAGIC}


def _regular(path):
    info = path.lstat()
    return (not stat.S_ISLNK(info.st_mode)
            and not getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _index(root, prefix):
    """Read only plain files in Contents. Skip aliases and Windows junctions."""
    pending = [root]
    files = {}
    count = 0
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as children:
            for item in children:
                count += 1
                require(count <= 65536, 'too many bundle entries')
                p = Path(item.path)
                if not _regular(p) or ':' in item.name or '\\' in item.name:
                    continue
                rel = p.relative_to(root)
                require(len(rel.parts) <= 64, 'bundle nesting limit')
                if item.is_dir(follow_symlinks=False):
                    pending.append(p)
                elif item.is_file(follow_symlinks=False):
                    files[prefix + '/' + rel.as_posix()] = p
    return files


def entry_path(value):
    require(isinstance(value, str) and value and not any(c in value for c in ':\0'),
            'invalid bundle entry')
    name = value.replace('\\', '/')
    require(all(p not in ('', '.', '..') for p in name.split('/')),
            'entry must be relative to Contents')
    return name


def guest_fonts(paths):
    """Mount only individually selected, read-only fonts at the guest's standard search path."""
    fonts = {}
    names = set()
    for path in paths:
        require(path.is_file() and _regular(path) and path.suffix.lower() in ('.ttf', '.otf', '.ttc'),
                'expected a regular font file')
        name = entry_path(path.name)
        require('/' not in name and len(name.encode()) <= 255 and name.casefold() not in names,
                'invalid or duplicate font filename')
        names.add(name.casefold())
        fonts['/System/Library/Fonts/Supplemental/' + name] = path.resolve(strict=True)
    return fonts


def guest_inputs(paths):
    """Explicit read-only data, separate from the bundle and executable search paths."""
    inputs = {}
    for path in paths:
        require(path.is_file() and _regular(path), 'expected a regular input file')
        name = entry_path(path.name)
        require('/' not in name and len(name.encode()) <= 255, 'invalid input filename')
        target = '/Inputs/' + name
        require(target not in inputs, 'duplicate guest input filename')
        inputs[target] = path.resolve(strict=True)
    return inputs


@dataclass
class Program:
    entry: str
    files: dict
    info: dict
    bundle: str | None = None

    @classmethod
    def open(cls, path, entry=None, *, discover=False):
        given = Path(path).resolve(strict=True)
        if given.is_file():
            require(entry is None, '--entry needs an app bundle')
            folder = next((p for p in given.parents if p.name == 'Contents'
                           and p.parent.suffix.lower() == '.app'), None)
            if folder is None:
                name = '/Applications/' + entry_path(given.name)
                return cls(name, {name: given}, {})
            entry = given.relative_to(folder).as_posix()
            given = folder.parent
        require(given.is_dir() and given.suffix.lower() == '.app', 'expected an app bundle or Mach-O')
        root = given / 'Contents'
        require(_regular(root) and root.is_dir(), 'invalid Contents directory')
        bundle = '/Applications/' + entry_path(given.name)
        prefix = bundle + '/Contents'
        files = _index(root, prefix)
        plist = files.get(prefix + '/Info.plist')
        require(plist and 0 < plist.stat().st_size <= 4 << 20, 'missing or invalid Info.plist')
        info = plistlib.loads(plist.read_bytes())
        require(isinstance(info, dict), 'invalid Info.plist root')
        if entry is None and not discover:
            name = entry_path(info.get('CFBundleExecutable'))
            require('/' not in name, 'invalid CFBundleExecutable')
            entry = 'MacOS/' + name
        elif entry is None:
            # Discovery does not require a usable GUI entry. An indexed
            # companion may be the only executable on this architecture.
            name = info.get('CFBundleExecutable')
            if (not isinstance(name, str) or not name or name in ('.', '..')
                    or any(c in name for c in '/\\:\0') or prefix+'/MacOS/'+name not in files):
                return cls('', files, info, bundle)
            entry = 'MacOS/' + name
        selected = prefix + '/' + entry_path(entry)
        require(selected in files, 'requested bundle entry is not a regular file in Contents')
        return cls(selected, files, info, bundle)

    def candidates(self):
        """Discover Mach-O candidates without executing a bundle wrapper script."""
        if not self.bundle:
            return []
        result = []
        for guest, path in sorted(self.files.items()):
            rel = guest[len(self.bundle+'/Contents/'):]
            if (not rel.startswith(('MacOS/', 'Resources/', 'Helpers/'))
                    or path.suffix.lower() in ('.dylib', '.so', '.bundle')):
                continue
            if arm_executable(path):
                result.append(rel)
        return result

    def cli_entry(self, candidates):
        """Resolve a single companion named after the bundle executable.

        Require an exact name after case and separator normalization. Never
        guess from arbitrary helper binaries or interpreter scripts.
        """
        if not self.bundle:
            return None

        def key(name):
            return ''.join(ch for ch in name.casefold() if ch not in ' ._-')

        executable_name = self.info.get('CFBundleExecutable')
        if not isinstance(executable_name, str) or any(c in executable_name for c in '/\\:\0'):
            return None
        label = key(executable_name)
        matches = [name for name in candidates
                   if name.startswith(('Resources/', 'Helpers/')) and name.count('/') == 1
                   and label and key(PurePosixPath(name).name) == label]
        return matches[0] if len(matches) == 1 else None

    def select_cli(self):
        relative = self.cli_entry(self.candidates())
        require(relative, 'no unique CLI companion, inspect the bundle and choose --entry')
        self.entry = self.bundle + '/Contents/' + relative

    def image(self, name):
        require(name in self.files, 'unindexed executable')
        path = self.files[name]
        if self.bundle:
            require(path.resolve(strict=True) == path and _regular(path) and path.is_file(),
                    'bundle executable changed')
        with path.open('rb') as stream:
            require(stream.read(4) in MAGIC,
                    'entry is not Mach-O, choose a binary using --entry relative to Contents')
        return Image(executable(path).read_bytes())

    def framework(self, entry):
        """Resolve a flat embedded framework by its own executable declaration."""
        require(self.bundle, 'preloading requires an app bundle')
        path = entry_path(entry)
        require(path.startswith('Frameworks/') and path.endswith('.framework') and
                path.count('/') == 1, 'expected Frameworks/<name>.framework')
        folder = self.bundle + '/Contents/' + path
        plist = self.files.get(folder + '/Resources/Info.plist')
        require(plist and _regular(plist) and plist.resolve(strict=True) == plist and
                0 < plist.stat().st_size <= 4 << 20, 'missing or invalid framework plist')
        info = plistlib.loads(plist.read_bytes())
        require(isinstance(info, dict), 'invalid framework metadata')
        name = entry_path(info.get('CFBundleExecutable'))
        require('/' not in name, 'invalid framework executable')
        guest = folder + '/' + name
        file = self.files.get(guest)
        require(file and _regular(file) and file.resolve(strict=True) == file,
                'missing framework executable')
        item = GuestLibrary.read(file, preload=guest)
        require(not item.image.install_name.startswith('/'), 'absolute framework install name')
        return item

    def embedded_dylib(self, entry):
        """Resolve an opt-in dlopen target in the indexed bundle only."""
        require(self.bundle, 'preloading requires an app bundle')
        path = entry_path(entry)
        require(path.startswith('Frameworks/') and path.endswith('.dylib'),
                'expected Frameworks/<name>.dylib')
        guest = self.bundle + '/Contents/' + path
        file = self.files.get(guest)
        require(file and _regular(file) and file.resolve(strict=True) == file, 'missing embedded dylib')
        return GuestLibrary.read(file, preload=guest)

    def embedded_module(self, entry):
        """MH_BUNDLE has no install name. Use only the exact virtual path."""
        require(self.bundle, 'preloading requires an app bundle')
        path = entry_path(entry)
        require(path.startswith(('Resources/', 'Frameworks/', 'PlugIns/')) and path.endswith('.so'),
                'expected an embedded .so module')
        guest = self.bundle + '/Contents/' + path
        file = self.files.get(guest)
        require(file and _regular(file) and file.resolve(strict=True) == file, 'missing embedded module')
        raw = file.read_bytes()
        image = Image(raw, module=True)
        require(not image.install_name, 'unexpected module install name')
        image.install_name = guest
        return GuestLibrary(file, image, hashlib.sha256(raw).hexdigest(), preload=guest)

    def libraries(self, name, image, explicit=(), libcxx=None, preloads=(), dylibs=(), modules=()):
        """Follow install names in the bundle and explicit guest files only."""
        base = posixpath.dirname(name)
        by_name = {}
        for path in explicit:
            path = Path(path).resolve(strict=True)
            require(path.name not in by_name and path.is_file(), 'invalid or duplicate guest library')
            by_name[path.name] = path

        def expand(s, loader):
            key, _, tail = s.partition('/')
            root = base if key == '@executable_path' else loader if key == '@loader_path' else None
            if root and not tail.startswith('/'):
                return posixpath.normpath(posixpath.join(root, tail))
            return None

        indexed = {p: key for key, p in self.files.items()}
        resolved = {}
        pending = [(image, base, ())]
        loaders = ((preloads, self.framework), (dylibs, self.embedded_dylib), (modules, self.embedded_module))
        for keys, load in loaders:
            for key in keys:
                require(len(resolved) < MAX_LIBRARIES, 'too many guest libraries')
                item = load(key)
                ref = item.image.install_name
                require(ref not in resolved, 'duplicate preloaded image')
                resolved[ref] = item
                pending.append((item.image, posixpath.dirname(item.preload), ()))
        # Breadth-first discovery keeps direct imports ahead of their children.
        # Expand each run path in its declaring image's guest directory.
        for parent, loader, inherited in pending:
            own = [d for item in parent.rpaths if (d := expand(item, loader))]
            roots = tuple(dict.fromkeys([*own, *inherited]))
            require(len(roots) <= 1024, 'too many guest run paths')
            for ref in parent.libs:
                path = by_name.get(PurePosixPath(ref).name)
                if path is None and libcxx is not None and ref == '/usr/lib/libc++.1.dylib':
                    path = Path(libcxx)
                if path is None:
                    if ref.startswith('@rpath/') and not ref[7:].startswith('/'):
                        paths = (posixpath.normpath(posixpath.join(d, ref[7:])) for d in roots)
                    else:
                        paths = [expand(ref, loader)]
                    path = next((self.files[p] for p in paths if p in self.files), None)
                if path is None:
                    continue
                if ref in resolved:
                    require(path == resolved[ref].path, 'ambiguous guest library')
                    continue
                require(len(resolved) < MAX_LIBRARIES, 'too many guest libraries')
                if path in indexed:
                    require(_regular(path) and path.resolve(strict=True) == path, 'bundle library changed')
                item = GuestLibrary.read(path)
                require(item.image.install_name == ref, 'unmatched guest library')
                resolved[ref] = item
                directory = posixpath.dirname(indexed[path]) if path in indexed else None
                pending.append((item.image, directory, roots))
        initialization_order(image, {ref: lib.image for ref, lib in resolved.items()},
                             (ref for ref, lib in resolved.items() if lib.preload))
        return list(resolved.values())
