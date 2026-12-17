"""Exclusive local output directories for private, opt-in captures."""
from pathlib import Path

from image import require
from msl import local_directory


def checked_directory(path):
    lexical = Path(path).absolute()
    path = local_directory(str(lexical), 'private capture').resolve()
    require(not any(p.suffix.lower() == '.app' for root in (lexical, path) for p in (root, *root.parents))
            and not lexical.is_symlink() and not path.exists(), 'choose a new directory outside app bundles')
    return path


def new_directory(path):
    path = checked_directory(path)
    path.mkdir(mode=0o700, parents=True)
    with (path/'.gitignore').open('x', encoding='ascii') as out:
        out.write('*\n')
    return path
