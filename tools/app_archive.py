"""Import one macOS app from a ZIP without invoking a shell or making links."""
from pathlib import Path, PureWindowsPath
import os
import shutil
import stat
import sys
import tempfile
import zipfile


def check(ok, message):
    if not ok:
        raise ValueError(message)


def components(name):
    parts = name.removesuffix('/').split('/')
    check(0 < len(parts) <= 72, 'invalid archive depth')
    for part in parts:
        check(part and part not in ('.', '..') and not part.endswith((' ', '.'))
              and len(part.encode('utf-16le')) <= 510
              and not any(c in '<>:"\\|?*' or ord(c) < 32 for c in part)
              and not (os.path.isreserved(part) if sys.version_info >= (3, 13) and os.name == 'nt'
                       else PureWindowsPath(part).is_reserved()), 'unsafe archive path')
    return tuple(parts)


def extract_app(archive, folder, *, budget=12 << 30, validate=None, progress=None):
    """Create a fresh subfolder under folder. Returns the selected .app path."""
    folder = Path(folder).resolve()
    with zipfile.ZipFile(archive) as z:
        entries = z.infolist()
        check(0 < len(entries) <= 131072, 'archive entry count out of range')
        files, candidates = {}, set()
        for item in entries:
            check(item.filename == item.orig_filename, 'truncated archive path')
            parts = components(item.filename)
            if parts[0] == '__MACOSX' or item.is_dir():
                continue
            check(not item.flag_bits & 1, 'encrypted ZIP entries unsupported')
            # Only a top-level app and its Contents tree are imported.
            # Some games ship plug-ins or nested helper applications.
            app = next((i for i, part in enumerate(parts) if part.lower().endswith('.app')), None)
            if app is None or parts[app+1:app+2] != ('Contents',):
                continue
            root = parts[:app+1]
            if parts[app+1:] == ('Contents', 'Info.plist'):
                candidates.add(root)
            check(parts not in files, 'duplicate archive file')
            files[parts] = item
        check(len(candidates) == 1, 'choose an archive containing one application')
        root, = candidates
        files = {key[len(root):]: value for key, value in files.items() if key[:len(root)] == root}
        check(len(files) <= 65536, 'too many bundle files')
        total, plan, names, parents = 0, [], set(), {}
        check(len(root[-1]) > 4, 'missing application name')
        check(not os.path.lexists(folder / root[-1]), 'destination already exists')
        for parts, item in files.items():
            name = '/'.join(parts).casefold()
            check(len(parts) <= 64, 'bundle nesting limit')
            check(name not in names and name not in parents, 'case-insensitive path collision')
            for i in range(1, len(parts)):
                parent = '/'.join(parts[:i])
                folded = parent.casefold()
                check(folded not in names and parents.setdefault(folded, parent) == parent,
                      'ambiguous archive directory')
                check(len(parents)+len(names) < 65536, 'too many bundle entries')
            names.add(name)
            if stat.S_ISLNK(item.external_attr >> 16):
                # Resolve a sibling file alias inside the in-memory index.
                # Never ask Windows to create or follow a link.
                check(0 < item.file_size <= 1024, 'invalid file alias')
                target = components(z.read(item).decode('utf8'))
                check(len(target) == 1, 'only sibling file aliases are supported')
                item = files.get(parts[:-1] + target)
                check(item is not None, 'missing sibling file')
            check(stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG),
                  'only plain files can be imported')
            check(item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                  'unsupported archive compression')
            total += item.file_size
            check(total <= budget, 'expanded bundle exceeds import budget')
            plan.append((parts, item))
        folder.mkdir(parents=True, exist_ok=True)
        check(total + (128 << 20) < shutil.disk_usage(folder).free, 'insufficient space for app')
        with tempfile.TemporaryDirectory(prefix='import-', dir=folder) as stage:
            app = Path(stage) / root[-1]
            done, previous = 0, -1
            for parts, item in plan:
                file = app.joinpath(*parts)
                file.parent.mkdir(parents=True, exist_ok=True)
                with z.open(item) as src, file.open('xb') as dst:
                    shutil.copyfileobj(src, dst, length=1 << 20)
                    check(dst.tell() == item.file_size, 'truncated bundle file')
                done += item.file_size
                percent = done*100//max(total, 1)
                if progress and percent != previous:
                    progress(percent)
                    previous = percent
            if validate:
                validate(app)
            target = folder / root[-1]
            check(not os.path.lexists(target), 'destination already exists')
            app.rename(target)
            return target
