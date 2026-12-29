"""Small read-only SFNT name index for explicitly mounted guest fonts."""
import struct

ROOT = '/System/Library/Fonts/Supplemental/'


def _names(path):
    def get(at, n):
        f.seek(at)
        data = f.read(n)
        if len(data) != n:
            raise ValueError('truncated font')
        return data

    with path.open('rb') as f:
        offset = 0
        if get(0, 4) == b'ttcf':
            # A URL identifies a collection. Index its first face.
            offset, = struct.unpack('>I', get(12, 4))
        signature, count = struct.unpack('>4sH', get(offset, 6))
        if signature not in (b'\x00\x01\x00\x00', b'OTTO', b'true') or count > 512:
            return {}
        table = get(offset+12, count*16)
        for tag, _, start, size in struct.iter_unpack('>4sIII', table):
            if tag == b'name' and 6 <= size <= 1 << 20:
                break
        else:
            return {}
        data = get(start, size)
    _, count, strings = struct.unpack_from('>HHH', data)
    if count > 8192 or 6+12*count > strings or strings > size:
        return {}
    names = {}
    for platform, _, language, key, length, rel in struct.iter_unpack('>6H', data[6:6+12*count]):
        if platform not in (0, 3) or key not in (1, 4, 6, 16) or length > 1024:
            continue
        at = strings+rel
        if at+length <= size and (key not in names or language == 0x409):
            text = data[at:at+length].decode('utf-16-be', 'ignore').strip()
            if text and '\0' not in text:
                names[key] = text
    return names


def catalog(system):
    if not hasattr(system, '_font_faces'):
        faces = []
        for url, path in system.readonly.items():
            if not url.startswith(ROOT):
                continue
            try:
                names = _names(path)
            except (ValueError, OSError, struct.error):
                continue
            family = names.get(16, names.get(1))
            if family:
                faces.append((family, {s.casefold() for s in names.values()}, url))
            if len(faces) >= 512:
                break
        system._font_faces = faces
    return system._font_faces


def match(system, name, fallback=False):
    faces = catalog(system)
    if not faces:
        return 0
    key = (name or '').casefold()
    face = next((row for row in faces if key in row[1]), None)
    if not face and fallback:
        # CJK substitutions must still resolve to a font the user provided.
        if key.startswith(('pingfang', 'heiti', 'songti', 'hiragino')):
            face = next((row for row in faces if row[0].startswith(('Microsoft YaHei', 'SimSun', 'Yu Gothic'))), None)
        face = face or faces[0]
    return system.vm.obj('CTFont', dict(family=face[0], url=face[2])) if face else 0
